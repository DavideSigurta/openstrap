"""HRV (ln(RMSSD)) calculation over 5-minute windows with strict RR contiguity and Kubios cleaning.

Implements `docs/ALGORITHMS.md` (`hrv_rmssd`, `v1.0.0`):
- Independent of 4-class sleep staging (eliminates circular dependency).
- Strict contiguity segmentation: breaks on HR-present/RR-absent seconds,
  `|sum(RR) - Δt| > 300 ms`, and unrecoverable out-of-range beats.
- Runs pure-NumPy Lipponen & Tarvainen (2019) Kubios artifact detection & correction
  per continuous segment (>=60 beats) on 1000 Hz cumulative peak indices BEFORE hard
  `[300, 2000] ms` clamping (zero runtime dependency on neurokit2/pandas/matplotlib).
- Aggregates squared successive differences across segments within each 5-min window
  (never across segment boundaries), then takes the nocturnal median of `ln(RMSSD)`.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterator, Mapping, Sequence
import math
import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from .qc import compute_rr_coverage_pct
from .streams import CompactRRStream, DenseHRStream


@dataclass(frozen=True)
class RRSample:
    ts: int
    seq: int
    rr_ms: int


@dataclass(frozen=True)
class HRVResult:
    ln_rmssd: float | None
    rmssd_ms: float | None
    valid_windows: int
    total_windows: int
    artifact_pct: float | None
    rr_coverage_pct: float | None
    qc_status: str  # "ok" | "low_coverage" | "high_artifacts" | "insufficient_windows"


@dataclass(frozen=True)
class WindowHRV:
    window_start_ts: int
    ln_rmssd: float | None
    rr_coverage_pct: float | None
    beats: int
    artifacts: int


def segment_contiguous_rr(
    rr_samples: Sequence[RRSample],
    hr_valid_seconds: set[int] | None = None,
    max_timing_discrepancy_ms: int = 300,
) -> list[list[RRSample]]:
    """Split ordered RR samples into strictly contiguous beat segments.

    Breaks a segment whenever:
    1. Wall-clock gap between consecutive RR samples exceeds `rr_ms + max_timing_discrepancy_ms`
       (or `|sum_rr - delta_t| > max_timing_discrepancy_ms` across integer-second boundaries).
    2. An intermediate whole second strictly between `prev.ts` and `curr.ts` has valid HR
       but zero RR intervals (confirmed RR dropout).
    """
    if not rr_samples:
        return []

    ordered = sorted(rr_samples, key=lambda r: (r.ts, r.seq))
    rr_seconds = {r.ts for r in ordered}

    segments: list[list[RRSample]] = []
    current: list[RRSample] = [ordered[0]]
    # Track cumulative RR duration since the start of the current segment
    seg_start_ts = ordered[0].ts
    cum_rr_ms = 0

    for prev, curr in zip(ordered, ordered[1:]):
        broke = False

        dt_sec = curr.ts - prev.ts

        # (a) Intermediate second with valid HR but missing RR → confirmed beat dropout,
        # unless `curr.rr_ms` physically covers the skipped whole second(s) (with 100 ms
        # timestamp quantization margin); cumulative timing check (b) still enforces alignment.
        if hr_valid_seconds is not None and dt_sec > 1:
            has_hr_without_rr = any(
                missing_sec in hr_valid_seconds and missing_sec not in rr_seconds
                for missing_sec in range(prev.ts + 1, curr.ts)
            )
            if has_hr_without_rr and curr.rr_ms < (dt_sec - 1) * 1000 - 100:
                broke = True

        # (b) Timing consistency check: |ΣRR - Δt| > 300ms (accounting for 1s integer quantization)
        if not broke:
            if dt_sec < 0:
                broke = True
            elif dt_sec > 3:
                broke = True
            else:
                # Single-step sanity: if wall clock jumped by >=2s but rr_ms is much shorter
                if dt_sec >= 2 and abs(curr.rr_ms - dt_sec * 1000) > (1000 + max_timing_discrepancy_ms):
                    broke = True
                else:
                    next_cum = cum_rr_ms + curr.rr_ms
                    elapsed_ms = (curr.ts - seg_start_ts) * 1000
                    # Allow up to 1000ms integer timestamp quantization + 300ms discrepancy
                    if elapsed_ms > 0 and abs(next_cum - elapsed_ms) > (1000 + max_timing_discrepancy_ms):
                        broke = True

        if broke:
            segments.append(current)
            current = [curr]
            seg_start_ts = curr.ts
            cum_rr_ms = 0
        else:
            current.append(curr)
            cum_rr_ms += curr.rr_ms

    if current:
        segments.append(current)
    return segments


def _sorted_linear_quantile_pair(seg: np.ndarray) -> tuple[float, float]:
    """Exact match to `np.quantile(seg, (0.25, 0.75), method='linear')` without dispatch overhead."""
    s = np.sort(seg)
    m = int(s.shape[0])
    if m == 1:
        v = float(s[0])
        return v, v
    p1 = 0.25 * (m - 1)
    lo1 = int(p1)
    hi1 = lo1 + 1 if p1 > lo1 else lo1
    f1 = p1 - lo1
    q1 = float(s[lo1]) + f1 * (float(s[hi1]) - float(s[lo1]))

    p3 = 0.75 * (m - 1)
    lo3 = int(p3)
    hi3 = lo3 + 1 if p3 > lo3 else lo3
    f3 = p3 - lo3
    q3 = float(s[lo3]) + f3 * (float(s[hi3]) - float(s[lo3]))
    return q1, q3


def _sorted_median_1d(seg: np.ndarray) -> float:
    s = np.sort(seg)
    m = int(s.shape[0])
    mid = m // 2
    if m % 2 == 1:
        return float(s[mid])
    return 0.5 * (float(s[mid - 1]) + float(s[mid]))


def _rolling_median_centered(x: np.ndarray, window: int) -> np.ndarray:
    """Exact pure-NumPy match to `pd.Series(x).rolling(window, center=True, min_periods=1).median()`."""
    n = int(x.shape[0])
    if n == 0:
        return np.empty(0, dtype=np.float64)
    out = np.empty(n, dtype=np.float64)
    half = window // 2
    if n >= window:
        for i in range(half):
            out[i] = _sorted_median_1d(x[0 : min(n, i + half + 1)])
        windows = sliding_window_view(x, window)
        out[half : n - half] = np.median(windows, axis=1)
        for i in range(n - half, n):
            out[i] = _sorted_median_1d(x[max(0, i - half) : n])
    else:
        for i in range(n):
            out[i] = _sorted_median_1d(x[max(0, i - half) : min(n, i + half + 1)])
    return out


def _kubios_compute_threshold(signal: np.ndarray, alpha: float, window_width: int) -> np.ndarray:
    """Exact pure-NumPy match to Lipponen & Tarvainen (2019) / neurokit2 rolling QD threshold."""
    abs_sig = np.abs(signal)
    n = int(abs_sig.shape[0])
    if n == 0:
        return np.empty(0, dtype=np.float64)
    q1 = np.empty(n, dtype=np.float64)
    q3 = np.empty(n, dtype=np.float64)
    half = window_width // 2

    if n >= window_width:
        for i in range(half):
            q1[i], q3[i] = _sorted_linear_quantile_pair(abs_sig[0 : min(n, i + half + 1)])

        windows = sliding_window_view(abs_sig, window_width)
        sorted_w = np.sort(windows, axis=1)
        pos1 = 0.25 * (window_width - 1)
        lo1, hi1 = int(math.floor(pos1)), int(math.ceil(pos1))
        frac1 = pos1 - lo1
        q1[half : n - half] = sorted_w[:, lo1] + frac1 * (sorted_w[:, hi1] - sorted_w[:, lo1])

        pos3 = 0.75 * (window_width - 1)
        lo3, hi3 = int(math.floor(pos3)), int(math.ceil(pos3))
        frac3 = pos3 - lo3
        q3[half : n - half] = sorted_w[:, lo3] + frac3 * (sorted_w[:, hi3] - sorted_w[:, lo3])

        for i in range(n - half, n):
            q1[i], q3[i] = _sorted_linear_quantile_pair(abs_sig[max(0, i - half) : n])
    else:
        for i in range(n):
            q1[i], q3[i] = _sorted_linear_quantile_pair(
                abs_sig[max(0, i - half) : min(n, i + half + 1)]
            )

    return alpha * ((q3 - q1) / 2.0)


def _kubios_find_artifacts(
    peaks: np.ndarray,
    c1: float = 0.13,
    c2: float = 0.17,
    alpha: float = 5.2,
    window_width: int = 91,
    medfilt_order: int = 11,
    sampling_rate: int = 1000,
) -> tuple[dict[str, list[int]], dict[str, Any]]:
    """Lipponen & Tarvainen (2019) beat artifact classifier in pure NumPy."""
    rr = np.ediff1d(peaks, to_begin=0).astype(np.float64) / float(sampling_rate)
    if rr.size > 1:
        rr[0] = float(np.mean(rr[1:]))
    elif rr.size == 1:
        rr[0] = 1.0

    drrs = np.ediff1d(rr, to_begin=0).astype(np.float64)
    if drrs.size > 1:
        drrs[0] = float(np.mean(drrs[1:]))
    elif drrs.size == 1:
        drrs[0] = 0.0

    th1 = _kubios_compute_threshold(drrs, alpha, window_width)
    np.divide(drrs, th1, out=drrs, where=th1 != 0)
    drrs[th1 == 0] = np.nan

    n = int(drrs.size)
    if n >= 3:
        padding = 2
        drrs_pad = np.pad(drrs, padding, mode="reflect")
        left1 = drrs_pad[padding - 1 : padding - 1 + n]
        right1 = drrs_pad[padding + 1 : padding + 1 + n]
        right2 = drrs_pad[padding + 2 : padding + 2 + n]
        s12 = np.where(
            drrs > 0.0,
            np.maximum(left1, right1),
            np.where(drrs < 0.0, np.minimum(left1, right1), 0.0),
        )
        s22 = np.where(
            drrs >= 0.0,
            np.minimum(right1, right2),
            np.where(drrs < 0.0, np.maximum(right1, right2), 0.0),
        )
    else:
        s12 = np.zeros(n, dtype=np.float64)
        s22 = np.zeros(n, dtype=np.float64)

    medrr = _rolling_median_centered(rr, medfilt_order)
    mrrs = rr - medrr
    mrrs[mrrs < 0.0] *= 2.0
    th2 = _kubios_compute_threshold(mrrs, alpha, window_width)
    np.divide(mrrs, th2, out=mrrs, where=th2 != 0)
    mrrs[th2 == 0] = np.nan

    extra_idcs: list[int] = []
    missed_idcs: list[int] = []
    ectopic_idcs: list[int] = []
    longshort_idcs: list[int] = []

    i = 0
    limit = n - 2
    while i < limit:
        di = float(drrs[i])
        if abs(di) <= 1.0:
            i += 1
            continue
        s12i = float(s12[i])
        eq1 = (di > 1.0) and (s12i < (-c1 * di - c2))
        eq2 = (di < -1.0) and (s12i > (-c1 * di + c2))
        if eq1 or eq2:
            ectopic_idcs.append(i)
            i += 1
            continue

        mi = float(mrrs[i])
        if not ((abs(di) > 1.0) or (abs(mi) > 3.0)):
            i += 1
            continue

        longshort_candidates = [i]
        if abs(float(drrs[i + 1])) < abs(float(drrs[i + 2])):
            longshort_candidates.append(i + 1)

        for j in longshort_candidates:
            dj = float(drrs[j])
            mj = float(mrrs[j])
            s22j = float(s22[j])

            eq3 = (dj > 1.0) and (s22j < -1.0)
            eq4 = abs(mj) > 3.0
            eq5 = (dj < -1.0) and (s22j > 1.0)
            if not (eq3 or eq4 or eq5):
                i += 1
                continue

            rrj = float(rr[j])
            medj = float(medrr[j])
            th2j = float(th2[j])
            eq6 = abs(rrj / 2.0 - medj) < th2j
            eq7 = abs(rrj + float(rr[j + 1]) - medj) < th2j

            if eq5 and eq7:
                extra_idcs.append(j)
                i += 1
                continue
            if eq3 and eq6:
                missed_idcs.append(j)
                i += 1
                continue
            longshort_idcs.append(j)
            i += 1

    artifacts = {
        "ectopic": ectopic_idcs,
        "missed": missed_idcs,
        "extra": extra_idcs,
        "longshort": longshort_idcs,
    }
    subspaces = {
        "rr": rr,
        "drrs": drrs,
        "mrrs": mrrs,
        "s12": s12,
        "s22": s22,
        "c1": c1,
        "c2": c2,
    }
    return artifacts, subspaces


def _kubios_update_indices(source_idcs: Sequence[int], update_idcs: list[int], delta: int) -> list[int]:
    if not update_idcs:
        return update_idcs
    cur = list(update_idcs)
    for s in source_idcs:
        cur = [u + delta if u > s else u for u in cur]
    return sorted(set(cur))


def _kubios_correct_artifacts(artifacts: dict[str, list[int]], peaks: np.ndarray) -> np.ndarray:
    extra_idcs = list(artifacts["extra"])
    missed_idcs = list(artifacts["missed"])
    ectopic_idcs = list(artifacts["ectopic"])
    longshort_idcs = list(artifacts["longshort"])

    corrected = peaks.copy()

    if extra_idcs:
        corrected = np.delete(corrected, extra_idcs)
        missed_idcs = _kubios_update_indices(extra_idcs, missed_idcs, -1)
        ectopic_idcs = _kubios_update_indices(extra_idcs, ectopic_idcs, -1)
        longshort_idcs = _kubios_update_indices(extra_idcs, longshort_idcs, -1)

    if missed_idcs:
        m_arr = np.asarray(missed_idcs, dtype=np.int64)
        valid = (m_arr > 1) & (m_arr < corrected.size)
        m_arr = m_arr[valid]
        if m_arr.size > 0:
            prev_p = corrected[m_arr - 1]
            next_p = corrected[m_arr]
            added = prev_p + (next_p - prev_p) / 2.0
            corrected = np.insert(corrected, m_arr, added)
        ectopic_idcs = _kubios_update_indices(missed_idcs, ectopic_idcs, 1)
        longshort_idcs = _kubios_update_indices(missed_idcs, longshort_idcs, 1)

    for mis_idcs in (ectopic_idcs, longshort_idcs):
        if not mis_idcs:
            continue
        arr_idx = np.asarray(mis_idcs, dtype=np.int64)
        valid = (arr_idx > 1) & (arr_idx < corrected.size - 1)
        arr_idx = arr_idx[valid]
        if arr_idx.size > 0:
            prev_p = corrected[arr_idx - 1]
            next_p = corrected[arr_idx + 1]
            interp = prev_p + (next_p - prev_p) / 2.0
            corrected = np.delete(corrected, arr_idx)
            corrected = np.concatenate((corrected, interp)).astype(np.int64)
            corrected.sort(kind="mergesort")

    return corrected


def fixpeaks_kubios(
    peaks: Sequence[int] | np.ndarray,
    sampling_rate: int = 1000,
    iterative: bool = True,
    c1: float = 0.13,
    c2: float = 0.17,
    alpha: float = 5.2,
    window_width: int = 91,
    medfilt_order: int = 11,
) -> tuple[dict[str, Any], np.ndarray]:
    """Pure-NumPy Lipponen & Tarvainen (2019) Kubios peak correction.

    Matches `neurokit2.signal_fixpeaks(..., method="kubios")` without importing
    `neurokit2`, `pandas`, `matplotlib`, or `scikit-learn`.
    """
    peaks_arr = np.asarray(peaks, dtype=np.int64)
    if peaks_arr.size < 4:
        return (
            {
                "ectopic": [],
                "missed": [],
                "extra": [],
                "longshort": [],
                "method": "kubios",
            },
            peaks_arr.copy(),
        )

    artifacts, subspaces = _kubios_find_artifacts(
        peaks_arr,
        c1=c1,
        c2=c2,
        alpha=alpha,
        window_width=window_width,
        medfilt_order=medfilt_order,
        sampling_rate=sampling_rate,
    )
    peaks_clean = _kubios_correct_artifacts(artifacts, peaks_arr)

    if iterative:
        n_artifacts_current = sum(len(v) for v in artifacts.values())
        while peaks_clean.size >= 4:
            new_artifacts, new_subspaces = _kubios_find_artifacts(
                peaks_clean,
                c1=c1,
                c2=c2,
                alpha=alpha,
                window_width=window_width,
                medfilt_order=medfilt_order,
                sampling_rate=sampling_rate,
            )
            n_artifacts_previous = n_artifacts_current
            n_artifacts_current = sum(len(v) for v in new_artifacts.values())
            if n_artifacts_current >= n_artifacts_previous:
                break
            artifacts = new_artifacts
            subspaces = new_subspaces
            peaks_clean = _kubios_correct_artifacts(artifacts, peaks_clean)

    info: dict[str, Any] = dict(artifacts)
    info["method"] = "kubios"
    info.update(subspaces)
    return info, peaks_clean


def clean_rr_segment_kubios(
    rr_ms: Sequence[int],
    min_kubios_beats: int = 60,
    min_rr_ms: int = 300,
    max_rr_ms: int = 2000,
) -> tuple[list[list[float]], int]:
    """Clean one contiguous RR segment using pure-NumPy Kubios BEFORE hard physiological clamping.

    Returns `(subsegments_of_clean_rr_ms, artifact_count)`.
    Any residual out-of-range beat splits the segment so successive differences are
    never computed across a discarded beat.
    """
    if len(rr_ms) == 0:
        return ([], 0)
    if len(rr_ms) == 1:
        val = rr_ms[0]
        is_valid = math.isfinite(val) and (min_rr_ms <= val <= max_rr_ms)
        return ([], 0 if is_valid else 1)

    arr = np.array(rr_ms, dtype=np.float64)
    artifact_count = 0

    if len(arr) >= min_kubios_beats:
        try:
            peaks_ms = np.concatenate(([0], np.cumsum(arr))).astype(np.int64)
            info, fixed_peaks = fixpeaks_kubios(
                peaks_ms,
                sampling_rate=1000,
                iterative=True,
            )
            info_count = sum(
                len(info.get(k, []))
                for k in ("ectopic", "missed", "extra", "longshort")
                if isinstance(info.get(k), (list, tuple, np.ndarray))
            )
            fixed_arr_peaks = np.asarray(fixed_peaks, dtype=np.int64)
            # With iterative=True, Kubios resets `info` on the final clean pass;
            # also count peak edits/insertions/removals directly.
            edited_peaks = int(len(np.setdiff1d(peaks_ms, fixed_arr_peaks)))
            len_delta = abs(int(len(fixed_arr_peaks)) - int(len(peaks_ms)))
            artifact_count += max(info_count, edited_peaks, len_delta)
            if len(fixed_arr_peaks) >= 2:
                arr = np.diff(fixed_arr_peaks.astype(np.float64))
        except Exception:
            # Fall back cleanly to physiological range filtering if Kubios cannot converge
            pass

    # Hard physiological clamp: split segment on any residual out-of-range beat
    subsegments: list[list[float]] = []
    buf: list[float] = []
    for val in arr:
        if min_rr_ms <= val <= max_rr_ms and math.isfinite(val):
            buf.append(float(val))
        else:
            artifact_count += 1
            if len(buf) >= 2:
                subsegments.append(buf)
            buf = []
    if len(buf) >= 2:
        subsegments.append(buf)

    return subsegments, artifact_count


def rmssd_from_segments(subsegments: Sequence[Sequence[float]]) -> tuple[float | None, int]:
    """Compute pooled RMSSD (float64 ms) across clean subsegments without crossing boundaries."""
    sq_diffs: list[float] = []
    for seg in subsegments:
        if len(seg) < 2:
            continue
        a = np.asarray(seg, dtype=np.float64)
        diffs = np.diff(a)
        sq_diffs.extend((diffs * diffs).tolist())

    pair_count = len(sq_diffs)
    if pair_count == 0:
        return None, 0
    return float(math.sqrt(sum(sq_diffs) / pair_count)), pair_count


def iter_hrv_windows(
    rr_samples: Sequence[RRSample] | CompactRRStream,
    hr_by_sec: Mapping[int, float] | DenseHRStream,
    sleep_start: int,
    sleep_end: int,
    *,
    window_sec: int = 300,
    min_pairs_per_window: int = 60,
    min_window_coverage_pct: float = 50.0,
) -> Iterator[WindowHRV]:
    """Yield per-window HRV metrics across `[sleep_start, sleep_end)`."""
    if sleep_end <= sleep_start:
        return

    is_compact_rr = isinstance(rr_samples, CompactRRStream)
    is_dense_hr = isinstance(hr_by_sec, DenseHRStream)

    if is_compact_rr:
        night_rr_list: list[RRSample] = []
    else:
        night_rr_list = [r for r in rr_samples if sleep_start <= r.ts <= sleep_end]

    hr_valid_seconds_all: set[int] | None = None
    if not is_dense_hr:
        hr_valid_seconds_all = {
            t for t, v in hr_by_sec.items() if sleep_start <= t <= sleep_end and 30.0 <= float(v) <= 220.0
        }

    for w_start in range(sleep_start, sleep_end - window_sec + 1, window_sec):
        w_end = w_start + window_sec

        if is_compact_rr:
            w_ts, w_seq, w_ms = rr_samples.slice_arrays(w_start, w_end)
            w_rr_len = int(w_ts.shape[0])
        else:
            w_rr = [r for r in night_rr_list if w_start <= r.ts < w_end]
            w_rr_len = len(w_rr)

        if is_dense_hr:
            w_hr_arr = hr_by_sec.slice_array(w_start, w_end)
            w_valid_mask = (~np.isnan(w_hr_arr)) & (w_hr_arr >= 30.0) & (w_hr_arr <= 220.0)
            if not bool(np.any(w_valid_mask)):
                yield WindowHRV(w_start, None, None, 0, 0)
                continue
            expected_beats = float(np.sum(w_hr_arr[w_valid_mask], dtype=np.float64)) / 60.0
            if expected_beats <= 0.0:
                yield WindowHRV(w_start, None, None, 0, 0)
                continue
            w_cov = min(100.0, 100.0 * (w_rr_len / expected_beats))
            if w_cov < min_window_coverage_pct:
                yield WindowHRV(w_start, None, None, 0, 0)
                continue
            w_hr_valid_secs = {w_start + int(i) for i in np.flatnonzero(w_valid_mask)}
        else:
            w_hr = [
                hr_by_sec[t]
                for t in range(w_start, w_end)
                if t in hr_by_sec and 30.0 <= hr_by_sec[t] <= 220.0
            ]
            w_cov = compute_rr_coverage_pct(w_rr_len, w_hr)
            if w_cov is None or w_cov < min_window_coverage_pct:
                yield WindowHRV(w_start, None, None, 0, 0)
                continue
            w_hr_valid_secs = hr_valid_seconds_all

        if is_compact_rr:
            if w_rr_len == 0:
                yield WindowHRV(w_start, None, w_cov, 0, 0)
                continue
            w_rr = [
                RRSample(ts=int(t), seq=int(s), rr_ms=int(m))
                for t, s, m in zip(w_ts.tolist(), w_seq.tolist(), w_ms.tolist())
            ]

        contiguous = segment_contiguous_rr(w_rr, hr_valid_seconds=w_hr_valid_secs)
        clean_subs: list[list[float]] = []
        window_beats = 0
        window_artifacts = 0
        for seg in contiguous:
            window_beats += len(seg)
            subs, art = clean_rr_segment_kubios([r.rr_ms for r in seg])
            window_artifacts += art
            clean_subs.extend(subs)

        rmssd, pairs = rmssd_from_segments(clean_subs)
        if rmssd is not None and rmssd > 0 and pairs >= min_pairs_per_window:
            yield WindowHRV(w_start, math.log(rmssd), w_cov, window_beats, window_artifacts)
        else:
            yield WindowHRV(w_start, None, w_cov, window_beats, window_artifacts)


def iter_window_ln_rmssd(
    rr_samples: Sequence[RRSample] | CompactRRStream,
    hr_by_sec: Mapping[int, float] | DenseHRStream,
    start_ts: int,
    end_ts: int,
    *,
    window_sec: int = 300,
    min_pairs_per_window: int = 60,
    min_window_coverage_pct: float = 50.0,
) -> Iterator[tuple[int, float | None, float | None]]:
    """Yield `(window_start_ts, ln_rmssd, rr_coverage_pct)` for each 5-min window."""
    for w in iter_hrv_windows(
        rr_samples,
        hr_by_sec,
        start_ts,
        end_ts,
        window_sec=window_sec,
        min_pairs_per_window=min_pairs_per_window,
        min_window_coverage_pct=min_window_coverage_pct,
    ):
        yield (w.window_start_ts, w.ln_rmssd, w.rr_coverage_pct)


def compute_nocturnal_hrv(
    rr_samples: Sequence[RRSample] | CompactRRStream,
    hr_by_sec: Mapping[int, float] | DenseHRStream,
    sleep_start: int,
    sleep_end: int,
    window_sec: int = 300,
    min_pairs_per_window: int = 60,
    min_window_coverage_pct: float = 50.0,
    min_valid_windows: int = 6,
    max_artifact_pct: float = 25.0,
) -> HRVResult:
    """Compute nocturnal `ln(RMSSD)` as the median across valid 5-minute windows."""
    if sleep_end <= sleep_start:
        return HRVResult(None, None, 0, 0, None, None, "insufficient_windows")

    is_dense_hr = isinstance(hr_by_sec, DenseHRStream)
    if is_dense_hr:
        hr_night_arr = hr_by_sec.slice_array(sleep_start, sleep_end + 1)
        valid_mask = (~np.isnan(hr_night_arr)) & (hr_night_arr >= 30.0) & (hr_night_arr <= 220.0)
        night_hr_sum = float(np.sum(hr_night_arr[valid_mask], dtype=np.float64)) if bool(np.any(valid_mask)) else 0.0
        night_hr_cnt = int(np.sum(valid_mask))
    else:
        night_hr_vals = [
            float(v) for t, v in hr_by_sec.items() if sleep_start <= t <= sleep_end and 30.0 <= float(v) <= 220.0
        ]
        night_hr_sum = sum(night_hr_vals)
        night_hr_cnt = len(night_hr_vals)

    if isinstance(rr_samples, CompactRRStream):
        night_rr_count = rr_samples.count_inclusive(sleep_start, sleep_end)
    else:
        night_rr_count = len([r for r in rr_samples if sleep_start <= r.ts <= sleep_end])

    if night_hr_cnt > 0 and night_hr_sum > 0.0:
        night_rr_cov: float | None = min(100.0, 100.0 * (night_rr_count / (night_hr_sum / 60.0)))
    else:
        night_rr_cov = None

    window_ln_rmssds: list[float] = []
    total_windows = 0
    total_beats = 0
    total_artifacts = 0

    for w in iter_hrv_windows(
        rr_samples,
        hr_by_sec,
        sleep_start,
        sleep_end,
        window_sec=window_sec,
        min_pairs_per_window=min_pairs_per_window,
        min_window_coverage_pct=min_window_coverage_pct,
    ):
        total_windows += 1
        total_beats += w.beats
        total_artifacts += w.artifacts
        if w.ln_rmssd is not None:
            window_ln_rmssds.append(w.ln_rmssd)

    artifact_pct = (100.0 * total_artifacts / total_beats) if total_beats > 0 else None

    if artifact_pct is not None and artifact_pct > max_artifact_pct:
        return HRVResult(None, None, len(window_ln_rmssds), total_windows, artifact_pct, night_rr_cov, "high_artifacts")

    if len(window_ln_rmssds) < min_valid_windows:
        return HRVResult(None, None, len(window_ln_rmssds), total_windows, artifact_pct, night_rr_cov, "insufficient_windows")

    med_ln = float(np.median(window_ln_rmssds))
    return HRVResult(
        ln_rmssd=med_ln,
        rmssd_ms=float(math.exp(med_ln)),
        valid_windows=len(window_ln_rmssds),
        total_windows=total_windows,
        artifact_pct=artifact_pct,
        rr_coverage_pct=night_rr_cov,
        qc_status="ok",
    )
