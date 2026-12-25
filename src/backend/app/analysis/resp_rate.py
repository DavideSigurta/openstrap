"""Nocturnal respiratory rate via RSA / Lomb-Scargle periodogram (`v1.1.0-rc1`).

Implements `docs/ALGORITHMS.md` (`resp_rate`, Wave B Block B1):
- Sliding 90 s windows with 30 s step over the main sleep SPT.
- Each window requires >= 63 s of valid HR and a Kubios-cleaned contiguous RR
  segment of >= 45 beats (>= 45 s effective span).
- Removes a degree-2 polynomial trend from RR samples against cumulative beat time.
- Pure NumPy Lomb-Scargle periodogram on `f in [0.15, 0.45] Hz` (151 points,
  0.002 Hz step); keeps windows whose spectral SNR `peak / median >= 3.0`.
- Nightly estimate is the median of valid window rates, requiring >= 10 valid
  windows (otherwise `None`).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence
import bisect
import numpy as np

from .hrv import RRSample, clean_rr_segment_kubios, segment_contiguous_rr
from .streams import CompactRRStream, DenseHRStream


RESP_FREQS_HZ = np.linspace(0.15, 0.45, 151, dtype=np.float64)


@dataclass(frozen=True)
class RespRateResult:
    resp_rate_bpm: float | None
    iqr_bpm: float | None
    valid_windows: int


def _detrend_degree2(times_s: np.ndarray, values: np.ndarray) -> np.ndarray:
    """Remove a degree-2 polynomial trend from `values` against `times_s`."""
    t_mean = float(np.mean(times_s))
    t_centered = times_s - t_mean
    design = np.column_stack((np.ones_like(t_centered), t_centered, t_centered * t_centered))
    coef, *_ = np.linalg.lstsq(design, values, rcond=None)
    trend = design @ coef
    return values - trend


def lomb_scargle_periodogram(
    times_s: np.ndarray,
    values: np.ndarray,
    freqs_hz: np.ndarray = RESP_FREQS_HZ,
) -> np.ndarray:
    """Pure NumPy Lomb-Scargle periodogram for irregularly sampled `values(times_s)`."""
    t = np.asarray(times_s, dtype=np.float64)
    y = np.asarray(values, dtype=np.float64)
    freqs = np.asarray(freqs_hz, dtype=np.float64)
    if t.size < 3:
        return np.zeros_like(freqs)

    y = y - float(np.mean(y))
    omega = 2.0 * np.pi * freqs[:, None]
    wt = omega * t[None, :]
    two_wt = 2.0 * wt
    phi = 0.5 * np.arctan2(
        np.sum(np.sin(two_wt), axis=1),
        np.sum(np.cos(two_wt), axis=1),
    )
    shifted = wt - phi[:, None]
    cos_part = np.cos(shifted)
    sin_part = np.sin(shifted)
    cc = np.sum(cos_part * cos_part, axis=1)
    ss = np.sum(sin_part * sin_part, axis=1)
    yc = cos_part @ y
    ys = sin_part @ y

    p = np.zeros_like(freqs)
    ok_c = cc > 1e-12
    ok_s = ss > 1e-12
    p[ok_c] += 0.5 * (yc[ok_c] * yc[ok_c]) / cc[ok_c]
    p[ok_s] += 0.5 * (ys[ok_s] * ys[ok_s]) / ss[ok_s]
    return p


def _prepare_hr_valid_mask(
    hr_valid_seconds: Mapping[int, float] | DenseHRStream | set[int] | frozenset[int] | None,
    sleep_start: int,
    sleep_end: int,
) -> np.ndarray:
    span = max(0, int(sleep_end) - int(sleep_start))
    if span == 0:
        return np.zeros(0, dtype=bool)
    if isinstance(hr_valid_seconds, DenseHRStream):
        arr = hr_valid_seconds.slice_array(sleep_start, sleep_end).astype(np.float64, copy=False)
        return (~np.isnan(arr)) & (arr >= 30.0) & (arr <= 220.0)
    if isinstance(hr_valid_seconds, (set, frozenset)):
        mask = np.zeros(span, dtype=bool)
        for ts in hr_valid_seconds:
            if sleep_start <= ts < sleep_end:
                mask[int(ts) - sleep_start] = True
        return mask
    mask = np.zeros(span, dtype=bool)
    if hr_valid_seconds is None:
        return mask
    for ts, val in hr_valid_seconds.items():
        if sleep_start <= ts < sleep_end:
            v = float(val)
            if np.isfinite(v) and 30.0 <= v <= 220.0:
                mask[int(ts) - sleep_start] = True
    return mask


def compute_nocturnal_resp_rate(
    rr_samples: Sequence[RRSample] | CompactRRStream,
    hr_valid_seconds: Mapping[int, float] | DenseHRStream | set[int] | frozenset[int] | None,
    sleep_start: int,
    sleep_end: int,
    *,
    window_sec: int = 90,
    step_sec: int = 30,
    min_hr_valid_sec: int = 63,
    min_kubios_beats: int = 45,
    min_span_sec: float = 45.0,
    min_valid_windows: int = 10,
    snr_threshold: float = 3.0,
) -> RespRateResult:
    """Compute nocturnal respiratory rate (bpm) over the main sleep interval."""
    if sleep_end <= sleep_start or sleep_end - sleep_start < window_sec:
        return RespRateResult(None, None, 0)

    hr_valid_mask = _prepare_hr_valid_mask(hr_valid_seconds, sleep_start, sleep_end)
    span_len = int(hr_valid_mask.shape[0])
    hr_prefix = np.zeros(span_len + 1, dtype=np.int32)
    np.cumsum(hr_valid_mask, dtype=np.int32, out=hr_prefix[1:])

    # Pre-slice RR streams to the sleep window once (no full-night scans per window).
    if isinstance(rr_samples, CompactRRStream):
        n_ts, n_seq, n_ms = rr_samples.slice_arrays(sleep_start, sleep_end)
        rr_ts_list = [int(x) for x in n_ts.tolist()]
        rr_seq_list = [int(x) for x in n_seq.tolist()]
        rr_ms_list = [int(x) for x in n_ms.tolist()]
    else:
        night_rr = sorted(
            (r for r in rr_samples if sleep_start <= r.ts < sleep_end),
            key=lambda r: (r.ts, r.seq),
        )
        rr_ts_list = [int(r.ts) for r in night_rr]
        rr_seq_list = [int(r.seq) for r in night_rr]
        rr_ms_list = [int(r.rr_ms) for r in night_rr]

    if not rr_ts_list:
        return RespRateResult(None, None, 0)

    window_bpms: list[float] = []
    for w_start in range(sleep_start, sleep_end - window_sec + 1, step_sec):
        w_end = w_start + window_sec
        lo_idx = w_start - sleep_start
        hi_idx = w_end - sleep_start
        valid_hr_count = int(hr_prefix[hi_idx] - hr_prefix[lo_idx])
        if valid_hr_count < min_hr_valid_sec:
            continue

        i0 = bisect.bisect_left(rr_ts_list, w_start)
        i1 = bisect.bisect_left(rr_ts_list, w_end)
        if i1 - i0 < min_kubios_beats:
            continue

        window_rr = [
            RRSample(rr_ts_list[i], rr_seq_list[i], rr_ms_list[i])
            for i in range(i0, i1)
        ]
        valid_hr_set = {
            w_start + int(off)
            for off in np.flatnonzero(hr_valid_mask[lo_idx:hi_idx]).tolist()
        }
        contiguous = segment_contiguous_rr(window_rr, hr_valid_seconds=valid_hr_set)

        best_clean: list[float] | None = None
        for seg in contiguous:
            subsegments, _ = clean_rr_segment_kubios(
                [r.rr_ms for r in seg],
                min_kubios_beats=min_kubios_beats,
            )
            for sub in subsegments:
                if len(sub) < min_kubios_beats:
                    continue
                if float(np.sum(sub, dtype=np.float64)) / 1000.0 < min_span_sec:
                    continue
                if best_clean is None or len(sub) > len(best_clean):
                    best_clean = sub
        if best_clean is None:
            continue

        rr_arr = np.asarray(best_clean, dtype=np.float64)
        times = np.cumsum(rr_arr) / 1000.0
        if float(times[-1] - times[0]) <= 0.0:
            continue
        detrended = _detrend_degree2(times, rr_arr)
        power = lomb_scargle_periodogram(times, detrended)
        median_power = float(np.median(power))
        if not np.isfinite(median_power) or median_power <= 0.0:
            continue
        peak_idx = int(np.argmax(power))
        peak_power = float(power[peak_idx])
        snr = peak_power / median_power
        if snr < snr_threshold:
            continue
        window_bpms.append(60.0 * float(RESP_FREQS_HZ[peak_idx]))

    valid_windows = len(window_bpms)
    if valid_windows < min_valid_windows:
        return RespRateResult(None, None, valid_windows)

    bpms = np.asarray(window_bpms, dtype=np.float64)
    median_bpm = float(np.median(bpms))
    iqr_bpm = float(np.percentile(bpms, 75) - np.percentile(bpms, 25))
    return RespRateResult(median_bpm, iqr_bpm, valid_windows)
