"""Sleep detection & 4-class staging using van Hees z-angle (2015) + HDCZA (2018).

Implements `docs/ALGORITHMS.md` (`sleep_staging`, `v1.0.0`):
- Uses 1 Hz gravity vector z-angle (`atan(g_z / sqrt(g_x^2 + g_y^2)) * 180/pi`), NOT Cole-Kripke.
- Exact van Hees (2018) 5-second block median z-angle, consecutive 5s `|Δθ_z|` across 30s
  boundaries (skipping gaps > 5s), and 5-minute (`60 × 5s`) rolling median aggregated to 30s epochs.
- Per-day Noon-to-Noon (`12:00 -> 12:00` local) adaptive HDCZA threshold `clip(p10 * 15, 0.1°, 5.0°)`
  with `>= 16h` (`>= 1,920` valid worn 30s epochs) completeness gate, nearest-valid borrowing for
  partial windows, and safe deterministic `0.35°` fallback when zero valid `>= 16h` windows exist.
- Explicitly marks BLE gaps as `unknown` (never wake/motion) and excludes `worn = False`.
- Merges ALL candidate sleep blocks `>= 20 min` separated by `< 60 min`; picks longest `>= 180 min`
  (after wake/unknown border trimming) as main sleep (`is_nap=False`) and remaining `>= 20 min` as
  naps (`is_nap=True`).
- Computes SPT, TST, WASO, `unknown_min`, `coverage_pct`, and `Efficiency_SPT = TST / (SPT - unknown)`.
- Modular `classify_epochs` using zero-leakage personal RHR baseline once calibrated or intra-night
  5-min rolling `p10` RHR during cold-start (no forced intra-night staging percentiles).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
import math
from typing import Callable, Mapping, Sequence
from zoneinfo import ZoneInfo

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from .hrv import RRSample
from .qc import EpochQC, evaluate_worn_epochs
from .rhr import compute_session_rhr_p10
from .sleep_features import (
    _dense_hr_array,
    decode_stages_viterbi,
    extract_sleep_features,
)
from .streams import CompactRRStream, DenseGravStream, DenseHRStream

HDCZA_MIN_THRESHOLD_DEG = 0.1
HDCZA_MAX_THRESHOLD_DEG = 5.0
HDCZA_FALLBACK_THRESHOLD_DEG = 0.35
HDCZA_MIN_VALID_HOURS = 16.0
DEFAULT_MAIN_SLEEP_MIN_SEC = 10800
_EPOCH_ORDINAL = date(1970, 1, 1).toordinal()


@dataclass(frozen=True)
class SleepEpoch:
    ts: int
    stage: str  # "wake" | "light" | "deep" | "rem" | "unknown"


@dataclass(frozen=True)
class SleepSessionResult:
    start_ts: int
    end_ts: int
    is_nap: bool
    spt_min: float
    tst_min: float
    waso_min: float
    unknown_min: float
    efficiency_spt: float
    deep_min: float
    rem_min: float
    light_min: float
    disturbances: int
    coverage_pct: float
    stages: list[SleepEpoch]


@dataclass(frozen=True)
class SleepCandidateExtraction:
    """Phase-1 accelerometer/QC candidate blocks prior to RHR-guided epoch staging."""

    qc_epochs: list[EpochQC]
    epoch_delta_30s: list[float | None]
    merged_blocks: list[tuple[int, int]]
    block_thresholds: list[float]
    valid_hdcza_thresholds: dict[date, float]
    resolved_hdcza_thresholds: dict[date, float]


def wrist_z_angle_deg(x: float, y: float, z: float) -> float:
    """van Hees et al. (2015) wrist z-angle in degrees [-90, +90]."""
    horiz = math.hypot(x, y)
    if horiz == 0.0 and z == 0.0:
        return 0.0
    return math.degrees(math.atan2(z, horiz))


def _fast_small_median(vals: list[float]) -> float:
    n = len(vals)
    if n == 1:
        return vals[0]
    vals.sort()
    mid = n // 2
    if n % 2 == 1:
        return vals[mid]
    return 0.5 * (vals[mid - 1] + vals[mid])


def _rolling_nanmedian_5m(delta_5s: np.ndarray, win: int = 60, batch_size: int = 4096) -> np.ndarray:
    """Bounded-memory centered 5-minute (`60 × 5s`) rolling median ignoring NaNs."""
    n = int(delta_5s.shape[0])
    out = np.full(n, np.nan, dtype=np.float64)
    if n == 0:
        return out
    pad_left = (win - 1) // 2  # 29 for win=60
    pad_right = win - 1 - pad_left  # 30 for win=60
    padded = np.pad(delta_5s, (pad_left, pad_right), mode="constant", constant_values=np.nan)
    views = sliding_window_view(padded, win)  # zero-copy (n, win)

    for start in range(0, n, batch_size):
        stop = min(n, start + batch_size)
        chunk = views[start:stop]
        n_nan = np.sum(np.isnan(chunk), axis=1)
        all_ok = n_nan == 0
        partial = (n_nan > 0) & (n_nan < win)
        out_slice = out[start:stop]
        if bool(np.any(all_ok)):
            out_slice[all_ok] = np.median(chunk[all_ok], axis=1)
        if bool(np.any(partial)):
            out_slice[partial] = np.nanmedian(chunk[partial], axis=1)
    return out


def _compute_5s_angles_and_30s_features(
    qc_epochs: Sequence[EpochQC],
    start_ts: int,
    end_ts: int,
    grav_by_sec: Mapping[int, tuple[float, float, float]] | DenseGravStream,
    epoch_sec: int = 30,
) -> tuple[list[float | None], list[float | None]]:
    """Compute van Hees (2018) 5s block medians, 5s `|Δθ_z|`, 5-min rolling median, and 30s aggregates.

    Returns `(median_5m_by_epoch, epoch_delta_30s)` of length `len(qc_epochs)`.
    """
    n_ep = len(qc_epochs)
    if n_ep == 0:
        return [], []

    block_sec = 5
    blocks_per_epoch = max(1, epoch_sec // block_sec)
    n_5s = n_ep * blocks_per_epoch
    angle_5s = np.full(n_5s, np.nan, dtype=np.float64)

    if isinstance(grav_by_sec, DenseGravStream):
        total_sec = n_5s * block_sec
        grav_slice = grav_by_sec.slice_array(start_ts, start_ts + total_sec)
        # Mask any seconds beyond end_ts
        actual_sec = max(0, min(total_sec, end_ts - start_ts))
        if actual_sec < total_sec:
            grav_slice = grav_slice.copy()
            grav_slice[actual_sec:, :] = np.nan

        valid_g = ~np.isnan(grav_slice[:, 0])
        angles_1hz = np.full(total_sec, np.nan, dtype=np.float64)
        if bool(np.any(valid_g)):
            g_valid = grav_slice[valid_g].astype(np.float64)
            horiz = np.hypot(g_valid[:, 0], g_valid[:, 1])
            ang = np.degrees(np.arctan2(g_valid[:, 2], horiz))
            zero_vec = (horiz == 0.0) & (g_valid[:, 2] == 0.0)
            if bool(np.any(zero_vec)):
                ang[zero_vec] = 0.0
            angles_1hz[valid_g] = ang

        # Mask off-wrist or no-data 30s epochs before computing 5s medians
        worn_ep_mask = np.array([qc.has_data and qc.worn for qc in qc_epochs], dtype=bool)
        if not bool(np.all(worn_ep_mask)):
            angles_ep = angles_1hz.reshape(n_ep, epoch_sec)
            angles_ep[~worn_ep_mask, :] = np.nan

        angles_5s_mat = angles_1hz.reshape(n_5s, block_sec)
        has_5s = np.any(~np.isnan(angles_5s_mat), axis=1)
        if bool(np.any(has_5s)):
            angle_5s[has_5s] = np.nanmedian(angles_5s_mat[has_5s], axis=1)
    else:
        for ep_idx, qc in enumerate(qc_epochs):
            if not qc.has_data or not qc.worn:
                continue
            base_b = ep_idx * blocks_per_epoch
            for k in range(blocks_per_epoch):
                b_start = qc.epoch_start + k * block_sec
                b_end = min(b_start + block_sec, end_ts)
                angs = [
                    wrist_z_angle_deg(*grav_by_sec[t])
                    for t in range(b_start, b_end)
                    if t in grav_by_sec
                ]
                if angs:
                    angle_5s[base_b + k] = _fast_small_median(angs)

    # Consecutive 5s |Δθ_z| crossing 30s boundaries; missing 5s blocks (gaps > 5s) yield NaN
    delta_5s = np.full(n_5s, np.nan, dtype=np.float64)
    if n_5s >= 2:
        delta_5s[1:] = np.abs(angle_5s[1:] - angle_5s[:-1])

    # 5-minute (60 x 5s) centered rolling median
    rolling_med_5s = _rolling_nanmedian_5m(delta_5s, win=60)

    # Aggregate 5s features to 30s epochs
    angle_5s_ep = angle_5s.reshape(n_ep, blocks_per_epoch)
    roll_ep = rolling_med_5s.reshape(n_ep, blocks_per_epoch)
    delta_ep = delta_5s.reshape(n_ep, blocks_per_epoch)

    has_grav_ep = np.any(~np.isnan(angle_5s_ep), axis=1)
    has_roll_ep = np.any(~np.isnan(roll_ep), axis=1)
    has_delta_ep = np.any(~np.isnan(delta_ep), axis=1)

    med_5m_arr = np.full(n_ep, np.nan, dtype=np.float64)
    valid_med_mask = has_grav_ep & has_roll_ep
    if bool(np.any(valid_med_mask)):
        med_5m_arr[valid_med_mask] = np.nanmedian(roll_ep[valid_med_mask], axis=1)

    delta_30s_arr = np.full(n_ep, np.nan, dtype=np.float64)
    valid_delta_mask = has_grav_ep & has_delta_ep
    if bool(np.any(valid_delta_mask)):
        delta_30s_arr[valid_delta_mask] = np.nanmean(delta_ep[valid_delta_mask], axis=1)

    median_5m_by_epoch: list[float | None] = []
    epoch_delta_30s: list[float | None] = []
    med_list = med_5m_arr.tolist()
    delta_list = delta_30s_arr.tolist()

    for idx, qc in enumerate(qc_epochs):
        if not qc.has_data or not qc.worn:
            median_5m_by_epoch.append(None)
            epoch_delta_30s.append(None)
            continue
        m_val = med_list[idx]
        d_val = delta_list[idx]
        median_5m_by_epoch.append(None if math.isnan(m_val) else m_val)
        epoch_delta_30s.append(None if math.isnan(d_val) else d_val)

    return median_5m_by_epoch, epoch_delta_30s


def _noon_to_noon_window_day(
    ts: int,
    tz_offset_min: int | None,
    tz_offset_resolver: Callable[[int], int] | None,
    fallback_tz: ZoneInfo | None,
    tz_hour_cache: dict[int, int],
) -> date:
    """Map epoch second `ts` to its local Noon-to-Noon wake-date `D` (`12:00 D-1 -> 12:00 D`)."""
    if tz_offset_resolver is not None:
        hour_key = ts // 3600
        off = tz_hour_cache.get(hour_key)
        if off is None:
            off = int(tz_offset_resolver(ts))
            tz_hour_cache[hour_key] = off
    elif tz_offset_min is not None:
        off = int(tz_offset_min)
    else:
        assert fallback_tz is not None
        hour_key = ts // 3600
        off = tz_hour_cache.get(hour_key)
        if off is None:
            utcoff = datetime.fromtimestamp(ts, tz=fallback_tz).utcoffset()
            off = int(round((utcoff.total_seconds() if utcoff else 0.0) / 60.0))
            tz_hour_cache[hour_key] = off

    # Local noon (12:00) shifts forward by +12h (43200s) so [12:00 D-1, 12:00 D) maps to D
    day_idx = (ts + off * 60 + 43200) // 86400
    return date.fromordinal(_EPOCH_ORDINAL + day_idx)


def _blocks_should_not_merge(
    epochs: Sequence[EpochQC],
    prev_s: int,
    prev_e: int,
    curr_s: int,
    curr_e: int,
    hr_by_sec: Mapping[int, float] | DenseHRStream,
    epoch_sec: int,
) -> bool:
    """Physiological merge gate: reject merging a calm awake block into sleep."""
    prev_eps = epochs[prev_s:prev_e]
    curr_eps = epochs[curr_s:curr_e]
    if not prev_eps or not curr_eps:
        return False

    prev_start = prev_eps[0].epoch_start
    prev_end = prev_eps[-1].epoch_start + epoch_sec
    prev_arr = _dense_hr_array(hr_by_sec, prev_start, prev_end)
    if prev_arr.size == 0:
        return False

    if (prev_e - prev_s) >= 60:
        prev_hr: list[float] = []
        half = 150
        for ep in prev_eps:
            mid = ep.epoch_start + epoch_sec // 2
            lo = max(0, mid - half - prev_start)
            hi = min(int(prev_arr.shape[0]), mid + half - prev_start)
            if hi > lo:
                seg = prev_arr[lo:hi]
                valid = seg[~np.isnan(seg)]
                if valid.size > 0:
                    prev_hr.append(float(np.mean(valid, dtype=np.float64)))
    else:
        prev_hr = []
        for ep in prev_eps:
            lo = ep.epoch_start - prev_start
            seg = prev_arr[lo : lo + epoch_sec]
            valid = seg[~np.isnan(seg)]
            if valid.size > 0:
                prev_hr.append(float(np.mean(valid, dtype=np.float64)))
    if not prev_hr:
        return False
    nadir_prev = float(np.percentile(prev_hr, 10.0))

    curr_start = curr_eps[0].epoch_start
    gap_arr = _dense_hr_array(hr_by_sec, prev_end, curr_start)
    gap_valid = gap_arr[~np.isnan(gap_arr)]
    if gap_valid.size == 0:
        return False
    gap_mean_hr = float(np.mean(gap_valid, dtype=np.float64))

    curr_end = curr_eps[-1].epoch_start + epoch_sec
    curr_arr = _dense_hr_array(hr_by_sec, curr_start, curr_end)
    curr_hrs: list[float] = []
    for ep in curr_eps:
        if not (ep.has_data and ep.worn):
            continue
        lo = ep.epoch_start - curr_start
        seg = curr_arr[lo : lo + epoch_sec]
        valid = seg[~np.isnan(seg)]
        if valid.size > 0:
            curr_hrs.append(float(np.mean(valid, dtype=np.float64)))
    if not curr_hrs:
        return False
    curr_med_hr = float(np.median(curr_hrs))
    curr_calm_frac = sum(1 for v in curr_hrs if v <= nadir_prev + 4.5) / len(curr_hrs)

    return (
        gap_mean_hr >= nadir_prev + 6.5
        and curr_med_hr >= nadir_prev + 6.5
        and curr_calm_frac < 0.20
    )


def extract_sleep_candidates(
    start_ts: int,
    end_ts: int,
    grav_by_sec: Mapping[int, tuple[float, float, float]] | DenseGravStream,
    hr_by_sec: Mapping[int, float] | DenseHRStream | None = None,
    *,
    qc_epochs: Sequence[EpochQC] | None = None,
    epoch_sec: int = 30,
    merge_gap_sec: int = 3600,       # < 60 min gap merges into one block
    pre_merge_min_sec: int = 1200,   # >= 20 min raw block qualifies for merge
    nap_min_sec: int = 1200,         # >= 20 min effective sleep qualifies as nap
    hdcza_p10_multiplier: float = 15.0,
    hdcza_threshold_deg: float | None = None,
    tz_offset_min: int | None = None,
    tz_offset_resolver: Callable[[int], int] | None = None,
    default_tz_name: str = "Europe/Rome",
    prior_hdcza_thresholds: Mapping[date, float] | None = None,
    rr_stream: CompactRRStream | Sequence[RRSample] | None = None,
) -> SleepCandidateExtraction:
    """Phase-1 sleep candidate extraction: exact van Hees 5s rolling median + Noon-to-Noon HDCZA."""
    if end_ts <= start_ts:
        return SleepCandidateExtraction([], [], [], [], {}, {})

    hr_input = hr_by_sec if hr_by_sec is not None else {}
    epochs = (
        list(qc_epochs)
        if qc_epochs is not None
        else evaluate_worn_epochs(start_ts, end_ts, hr_input, grav_by_sec, epoch_sec=epoch_sec)
    )
    if not epochs:
        return SleepCandidateExtraction([], [], [], [], {}, {})

    # 1. Exact van Hees (2018) 5s block medians -> consecutive 5s |Δθ_z| -> 5-min rolling median -> 30s
    median_5m_by_epoch, epoch_delta_30s = _compute_5s_angles_and_30s_features(
        epochs, start_ts, end_ts, grav_by_sec, epoch_sec=epoch_sec
    )

    if not any(v is not None for v in median_5m_by_epoch):
        return SleepCandidateExtraction(epochs, epoch_delta_30s, [], [], {}, {})

    # 2. Per-day Noon-to-Noon (12:00 D-1 -> 12:00 D local) HDCZA threshold with >= 16h gate
    fallback_tz = (
        ZoneInfo(default_tz_name)
        if (tz_offset_resolver is None and tz_offset_min is None)
        else None
    )
    tz_hour_cache: dict[int, int] = {}
    epoch_w_days: list[date] = [
        _noon_to_noon_window_day(
            qc.epoch_start, tz_offset_min, tz_offset_resolver, fallback_tz, tz_hour_cache
        )
        for qc in epochs
    ]

    min_window_epochs = int(round((HDCZA_MIN_VALID_HOURS * 3600.0) / float(epoch_sec)))
    computed_valid_thresholds: dict[date, float] = {}
    resolved_thresholds: dict[date, float] = {}

    if hdcza_threshold_deg is not None:
        fixed_thresh = float(hdcza_threshold_deg)
        for w_day in set(epoch_w_days):
            resolved_thresholds[w_day] = fixed_thresh
    else:
        vals_by_window: dict[date, list[float]] = {}
        for w_day, med_val in zip(epoch_w_days, median_5m_by_epoch):
            if med_val is not None:
                vals_by_window.setdefault(w_day, []).append(med_val)

        for w_day, vals in vals_by_window.items():
            if len(vals) >= min_window_epochs:
                computed_valid_thresholds[w_day] = float(
                    np.clip(
                        np.percentile(vals, 10) * hdcza_p10_multiplier,
                        HDCZA_MIN_THRESHOLD_DEG,
                        HDCZA_MAX_THRESHOLD_DEG,
                    )
                )

        valid_pool: dict[date, float] = dict(prior_hdcza_thresholds or {})
        valid_pool.update(computed_valid_thresholds)

        for w_day in set(epoch_w_days):
            if w_day in valid_pool:
                resolved_thresholds[w_day] = valid_pool[w_day]
            elif valid_pool:
                nearest_day = min(
                    valid_pool.keys(),
                    key=lambda d: (abs((w_day - d).days), 0 if d < w_day else 1, d),
                )
                resolved_thresholds[w_day] = valid_pool[nearest_day]
            else:
                # Safe deterministic fallback when ZERO valid >= 16h windows exist
                resolved_thresholds[w_day] = HDCZA_FALLBACK_THRESHOLD_DEG

    # 3. Stillness flags per 30s epoch (`median_5m < hdcza_thresh`)
    still_flags: list[bool | None] = []
    for med_val, w_day in zip(median_5m_by_epoch, epoch_w_days):
        if med_val is None:
            still_flags.append(None)  # unknown or unworn
        else:
            still_flags.append(med_val < resolved_thresholds[w_day])

    # 4. Extract contiguous sustained-inactivity blocks (>= min(pre_merge_min_sec, nap_min_sec))
    # Off-wrist (`worn=False`) terminates a block; brief BLE gaps (`has_data=False`) do not.
    min_raw_block_sec = min(pre_merge_min_sec, nap_min_sec)
    raw_blocks: list[tuple[int, int]] = []
    blk_start: int | None = None
    last_still_idx: int | None = None
    for i, flag in enumerate(still_flags):
        is_unworn = not epochs[i].worn
        if flag is True and not is_unworn:
            if blk_start is None:
                blk_start = i
            last_still_idx = i
        elif flag is False or is_unworn:
            if blk_start is not None and last_still_idx is not None:
                b_end = last_still_idx + 1
                if (b_end - blk_start) * epoch_sec >= min_raw_block_sec:
                    raw_blocks.append((blk_start, b_end))
                blk_start = None
                last_still_idx = None
    if blk_start is not None and last_still_idx is not None:
        b_end = last_still_idx + 1
        if (b_end - blk_start) * epoch_sec >= min_raw_block_sec:
            raw_blocks.append((blk_start, b_end))

    if not raw_blocks:
        return SleepCandidateExtraction(
            qc_epochs=epochs,
            epoch_delta_30s=epoch_delta_30s,
            merged_blocks=[],
            block_thresholds=[],
            valid_hdcza_thresholds=computed_valid_thresholds,
            resolved_hdcza_thresholds=resolved_thresholds,
        )

    # 5. Merge ALL candidate blocks >= pre_merge_min_sec (default 20 min) separated by < 60 min gap
    merged: list[tuple[int, int]] = []
    for b_s, b_e in raw_blocks:
        if (b_e - b_s) * epoch_sec < pre_merge_min_sec:
            continue
        if merged:
            prev_s, prev_e = merged[-1]
            gap_sec = (b_s - prev_e) * epoch_sec
            if gap_sec < merge_gap_sec:
                reject_merge = False
                if hr_by_sec is not None and gap_sec >= 900:
                    reject_merge = _blocks_should_not_merge(
                        epochs, prev_s, prev_e, b_s, b_e, hr_by_sec, epoch_sec
                    )
                if reject_merge:
                    if (b_e - b_s) * epoch_sec < 3600:
                        continue
                else:
                    merged[-1] = (prev_s, b_e)
                    continue
        merged.append((b_s, b_e))

    block_thresholds = [
        resolved_thresholds[epoch_w_days[b_e - 1]] for _, b_e in merged
    ]
    return SleepCandidateExtraction(
        qc_epochs=epochs,
        epoch_delta_30s=epoch_delta_30s,
        merged_blocks=merged,
        block_thresholds=block_thresholds,
        valid_hdcza_thresholds=computed_valid_thresholds,
        resolved_hdcza_thresholds=resolved_thresholds,
    )


def stage_sleep_block(
    ep_slice: Sequence[EpochQC],
    ch_slice: Sequence[float | None],
    hr_by_sec: Mapping[int, float] | DenseHRStream,
    *,
    rhr_ref: float | None = None,
    epoch_sec: int = 30,
    still_threshold: float = HDCZA_FALLBACK_THRESHOLD_DEG,
    nap_min_sec: int = 1200,
    main_sleep_min_sec: int = DEFAULT_MAIN_SLEEP_MIN_SEC,
    rr_stream: CompactRRStream | Sequence[RRSample] | None = None,
) -> SleepSessionResult | None:
    """Classify one merged candidate block, trim wake/unknown borders, and build a SleepSessionResult."""
    if not ep_slice:
        return None

    block_start_ts = int(ep_slice[0].epoch_start)
    block_end_ts = int(ep_slice[-1].epoch_start) + epoch_sec
    if rhr_ref is not None and math.isfinite(float(rhr_ref)):
        block_hrs: list[float] = []
        for qc in ep_slice:
            if not qc.worn:
                continue
            ep_s = int(qc.epoch_start)
            ep_e = min(ep_s + epoch_sec, block_end_ts)
            if isinstance(hr_by_sec, DenseHRStream):
                arr = hr_by_sec.slice_array(ep_s, ep_e).astype(np.float64, copy=False)
                valid = arr[(~np.isnan(arr)) & (arr >= 30.0) & (arr <= 180.0)]
                if valid.size > 0:
                    block_hrs.extend(valid.tolist())
            else:
                for t in range(ep_s, ep_e):
                    val = hr_by_sec.get(t)
                    if val is not None:
                        fv = float(val)
                        if 30.0 <= fv <= 180.0:
                            block_hrs.append(fv)
        if len(block_hrs) >= 60:
            hr_arr = np.asarray(block_hrs, dtype=np.float64)
            is_short_block = (block_end_ts - block_start_ts) < main_sleep_min_sec
            if is_short_block:
                if float(np.percentile(hr_arr, 25.0)) >= (float(rhr_ref) + 11.0):
                    return None
            else:
                # Reject immobile-awake long blocks (e.g., sitting still at 75-85 bpm vs RHR 52)
                # at block level instead of hard-stamping intra-night REM HR peaks as wake.
                if float(np.percentile(hr_arr, 10.0)) >= (float(rhr_ref) + 15.0):
                    return None

    sleep_stage_set = {"light", "deep", "rem"}
    ep_min = epoch_sec / 60.0
    stages = classify_epochs(
        ep_slice,
        ch_slice,
        hr_by_sec=hr_by_sec,
        rhr_ref=rhr_ref,
        epoch_sec=epoch_sec,
        still_threshold=still_threshold,
        rr_stream=rr_stream,
    )

    # Consolidated edge trimming: anchor to first/last sleep run of length >= 4 (2 min)
    sleep_indices = [idx for idx, s in enumerate(stages) if s.stage in sleep_stage_set]
    if not sleep_indices:
        return None

    start_idx = sleep_indices[0]
    end_idx = sleep_indices[-1]
    run_start: int | None = None
    first_long_start: int | None = None
    last_long_end: int | None = None
    for idx, st in enumerate(stages):
        if st.stage in sleep_stage_set:
            if run_start is None:
                run_start = idx
        elif run_start is not None:
            if idx - run_start >= 4:
                if first_long_start is None:
                    first_long_start = run_start
                last_long_end = idx
            run_start = None
    if run_start is not None and len(stages) - run_start >= 4:
        if first_long_start is None:
            first_long_start = run_start
        last_long_end = len(stages)
    if first_long_start is not None and last_long_end is not None:
        start_idx = first_long_start
        end_idx = last_long_end - 1

    trimmed_stages = _absorb_short_wake_bouts(
        stages[start_idx : end_idx + 1],
        max_epochs=2,
    )
    deep_min = sum(ep_min for s in trimmed_stages if s.stage == "deep")
    rem_min = sum(ep_min for s in trimmed_stages if s.stage == "rem")
    light_min = sum(ep_min for s in trimmed_stages if s.stage == "light")
    waso_min = sum(ep_min for s in trimmed_stages if s.stage == "wake")
    unknown_min = sum(ep_min for s in trimmed_stages if s.stage == "unknown")
    tst_min = deep_min + rem_min + light_min
    spt_min = len(trimmed_stages) * ep_min

    if tst_min <= 0.0 or (tst_min * 60.0) < nap_min_sec or (spt_min * 60.0) < nap_min_sec:
        return None

    observed_min = max(0.0, spt_min - unknown_min)
    eff_spt = (100.0 * tst_min / observed_min) if observed_min > 0 else 0.0
    coverage_pct = (100.0 * observed_min / spt_min) if spt_min > 0 else 0.0

    # Count wake disturbances (transitions into wake inside trimmed SPT)
    disturbances = 0
    for prev_s, curr_s in zip(trimmed_stages, trimmed_stages[1:]):
        if curr_s.stage == "wake" and prev_s.stage in sleep_stage_set:
            disturbances += 1

    return SleepSessionResult(
        start_ts=trimmed_stages[0].ts,
        end_ts=trimmed_stages[-1].ts + epoch_sec,
        is_nap=True,
        spt_min=spt_min,
        tst_min=tst_min,
        waso_min=waso_min,
        unknown_min=unknown_min,
        efficiency_spt=eff_spt,
        deep_min=deep_min,
        rem_min=rem_min,
        light_min=light_min,
        disturbances=disturbances,
        coverage_pct=coverage_pct,
        stages=trimmed_stages,
    )


def detect_sleep_sessions(
    start_ts: int,
    end_ts: int,
    grav_by_sec: Mapping[int, tuple[float, float, float]] | DenseGravStream,
    hr_by_sec: Mapping[int, float] | DenseHRStream,
    rhr_baseline: float | None = None,
    epoch_sec: int = 30,
    merge_gap_sec: int = 3600,       # < 60 min gap merges into one block
    main_sleep_min_sec: int = 10800, # >= 180 min qualifies as main sleep
    pre_merge_min_sec: int = 1200,   # >= 20 min raw block qualifies for merge
    nap_min_sec: int = 1200,         # >= 20 min effective sleep qualifies as nap
    hdcza_p10_multiplier: float = 15.0,
    hdcza_threshold_deg: float | None = None,
    tz_offset_min: int | None = None,
    tz_offset_resolver: Callable[[int], int] | None = None,
    default_tz_name: str = "Europe/Rome",
    prior_hdcza_thresholds: Mapping[date, float] | None = None,
    rhr_baseline_resolver: Callable[[int], float | None] | None = None,
    rr_stream: CompactRRStream | Sequence[RRSample] | None = None,
) -> list[SleepSessionResult]:
    """Detect main sleep and naps from 1 Hz gravity z-angle (HDCZA) + HR refinement."""
    extracted = extract_sleep_candidates(
        start_ts=start_ts,
        end_ts=end_ts,
        grav_by_sec=grav_by_sec,
        hr_by_sec=hr_by_sec,
        epoch_sec=epoch_sec,
        merge_gap_sec=merge_gap_sec,
        pre_merge_min_sec=pre_merge_min_sec,
        nap_min_sec=nap_min_sec,
        hdcza_p10_multiplier=hdcza_p10_multiplier,
        hdcza_threshold_deg=hdcza_threshold_deg,
        tz_offset_min=tz_offset_min,
        tz_offset_resolver=tz_offset_resolver,
        default_tz_name=default_tz_name,
        prior_hdcza_thresholds=prior_hdcza_thresholds,
        rr_stream=rr_stream,
    )
    if not extracted.merged_blocks:
        return []

    preliminary: list[SleepSessionResult] = []
    candidates: list[tuple[int, int, int, int, float, float | None]] = []
    for (b_s, b_e), thresh in zip(extracted.merged_blocks, extracted.block_thresholds):
        ep_slice = extracted.qc_epochs[b_s:b_e]
        block_start_ts = int(ep_slice[0].epoch_start)
        block_end_ts = ep_slice[-1].epoch_start + epoch_sec
        rhr_ref = (
            rhr_baseline_resolver(block_end_ts - 1)
            if rhr_baseline_resolver is not None
            else rhr_baseline
        )
        candidates.append((b_s, b_e, block_start_ts, block_end_ts, thresh, rhr_ref))

    main_sleep_rhr_fallback: float | None = None
    main_candidates = [
        c for c in candidates
        if c[5] is None and (c[3] - c[2]) >= main_sleep_min_sec
    ]
    if main_candidates:
        longest = max(main_candidates, key=lambda c: c[3] - c[2])
        main_sleep_rhr_fallback = compute_session_rhr_p10(
            hr_by_sec, longest[2], longest[3]
        )

    for b_s, b_e, block_start_ts, block_end_ts, thresh, rhr_ref in candidates:
        ep_slice = extracted.qc_epochs[b_s:b_e]
        ch_slice = extracted.epoch_delta_30s[b_s:b_e]
        effective_rhr_ref = rhr_ref
        if (
            effective_rhr_ref is None
            and (block_end_ts - block_start_ts) < main_sleep_min_sec
        ):
            effective_rhr_ref = main_sleep_rhr_fallback
        sess = stage_sleep_block(
            ep_slice,
            ch_slice,
            hr_by_sec=hr_by_sec,
            rhr_ref=effective_rhr_ref,
            epoch_sec=epoch_sec,
            still_threshold=thresh,
            nap_min_sec=nap_min_sec,
            main_sleep_min_sec=main_sleep_min_sec,
            rr_stream=rr_stream,
        )
        if sess is not None:
            preliminary.append(sess)

    if not preliminary:
        return []

    # Identify main sleep ONLY AFTER trimming (longest block >= 180 min) vs naps
    main_idx: int | None = None
    best_dur = 0
    for idx, sess in enumerate(preliminary):
        dur = sess.end_ts - sess.start_ts
        if dur >= main_sleep_min_sec and dur > best_dur:
            best_dur = dur
            main_idx = idx

    results: list[SleepSessionResult] = []
    for idx, sess in enumerate(preliminary):
        is_nap = idx != main_idx
        if is_nap == sess.is_nap:
            results.append(sess)
        else:
            results.append(
                SleepSessionResult(
                    start_ts=sess.start_ts,
                    end_ts=sess.end_ts,
                    is_nap=is_nap,
                    spt_min=sess.spt_min,
                    tst_min=sess.tst_min,
                    waso_min=sess.waso_min,
                    unknown_min=sess.unknown_min,
                    efficiency_spt=sess.efficiency_spt,
                    deep_min=sess.deep_min,
                    rem_min=sess.rem_min,
                    light_min=sess.light_min,
                    disturbances=sess.disturbances,
                    coverage_pct=sess.coverage_pct,
                    stages=sess.stages,
                )
            )

    return results


def classify_epochs(
    qc_epochs: Sequence[EpochQC],
    angle_changes: Sequence[float | None],
    hr_by_sec: Mapping[int, float] | DenseHRStream,
    rhr_ref: float | None = None,
    epoch_sec: int = 30,
    still_threshold: float = 2.0,
    rr_stream: CompactRRStream | Sequence[RRSample] | None = None,
) -> list[SleepEpoch]:
    """Modular 4-class epoch classifier powered by Viterbi sleep features."""
    if not qc_epochs:
        return []

    features = extract_sleep_features(
        qc_epochs,
        angle_changes,
        hr_by_sec,
        rr_stream=rr_stream,
        still_threshold=still_threshold,
        rhr_fallback=rhr_ref,
        epoch_sec=epoch_sec,
    )
    stage_names = decode_stages_viterbi(features, still_threshold)
    return [
        SleepEpoch(ts=qc.epoch_start, stage=stage)
        for qc, stage in zip(qc_epochs, stage_names)
    ]


def _absorb_short_wake_bouts(
    stages: Sequence[SleepEpoch],
    max_epochs: int = 2,
) -> list[SleepEpoch]:
    """Absorb isolated intra-sleep wake micro-arousals (`<= max_epochs`, 30-60s) into `light`.

    Preserves sleep onset/offset borders (`SPT`) and all sustained awakenings (`> max_epochs`).
    """
    if max_epochs <= 0 or len(stages) < 3:
        return list(stages)
    sleep_set = {"light", "deep", "rem"}
    out = list(stages)
    n = len(out)
    i = 0
    while i < n:
        if out[i].stage != "wake":
            i += 1
            continue
        j = i
        while j < n and out[j].stage == "wake":
            j += 1
        if (j - i) <= max_epochs and i > 0 and j < n and out[i - 1].stage in sleep_set and out[j].stage in sleep_set:
            for k in range(i, j):
                out[k] = SleepEpoch(ts=out[k].ts, stage="light")
        i = j
    return out
