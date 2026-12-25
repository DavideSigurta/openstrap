"""Nocturnal Resting Heart Rate (RHR) calculator (`v1.0.0`).

Primary estimator: 10th percentile of 5-minute rolling means over main sleep SPT
(retaining float precision), with `min_5m_rhr` and `lowest_30m_rhr` stored in metadata.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping
import numpy as np

from .streams import DenseHRStream


@dataclass(frozen=True)
class RHRResult:
    rhr_bpm: float | None
    min_5m_rhr: float | None
    lowest_30m_rhr: float | None
    valid_hr_minutes: float


def _rolling_window_means_hr(
    hr_by_sec: Mapping[int, float] | DenseHRStream,
    start_ts: int,
    end_ts: int,
    window_sec: int,
    step_sec: int,
    min_valid_samples: int,
) -> tuple[list[float], int]:
    """Compute rolling window means over `[start_ts, end_ts]` for valid HR in `[30, 120] bpm`.

    Returns `(window_means, total_valid_samples_inclusive)`.
    """
    span_inclusive = end_ts - start_ts + 1
    if span_inclusive <= 0:
        return [], 0

    if isinstance(hr_by_sec, DenseHRStream):
        arr = hr_by_sec.slice_array(start_ts, end_ts + 1).astype(np.float64, copy=False)
        valid = (~np.isnan(arr)) & (arr >= 30.0) & (arr <= 120.0)
        total_valid = int(np.sum(valid))
        if total_valid == 0 or (end_ts - start_ts) < window_sec:
            return [], total_valid
        vals_zero = np.where(valid, arr, 0.0)
        csum_val = np.empty(span_inclusive + 1, dtype=np.float64)
        csum_val[0] = 0.0
        np.cumsum(vals_zero, out=csum_val[1:])
        csum_cnt = np.empty(span_inclusive + 1, dtype=np.int32)
        csum_cnt[0] = 0
        np.cumsum(valid, dtype=np.int32, out=csum_cnt[1:])
    else:
        vals_arr = np.zeros(span_inclusive, dtype=np.float64)
        cnt_arr = np.zeros(span_inclusive, dtype=np.int32)
        for t in range(start_ts, end_ts + 1):
            if t in hr_by_sec:
                v = float(hr_by_sec[t])
                if 30.0 <= v <= 120.0:
                    idx = t - start_ts
                    vals_arr[idx] = v
                    cnt_arr[idx] = 1
        total_valid = int(np.sum(cnt_arr))
        if total_valid == 0 or (end_ts - start_ts) < window_sec:
            return [], total_valid
        csum_val = np.empty(span_inclusive + 1, dtype=np.float64)
        csum_val[0] = 0.0
        np.cumsum(vals_arr, out=csum_val[1:])
        csum_cnt = np.empty(span_inclusive + 1, dtype=np.int32)
        csum_cnt[0] = 0
        np.cumsum(cnt_arr, out=csum_cnt[1:])

    offsets = np.arange(0, end_ts - start_ts - window_sec + 1, step_sec, dtype=np.int64)
    if offsets.size == 0:
        return [], total_valid
    w_cnts = csum_cnt[offsets + window_sec] - csum_cnt[offsets]
    ok = w_cnts >= min_valid_samples
    if not bool(np.any(ok)):
        return [], total_valid
    w_sums = csum_val[offsets[ok] + window_sec] - csum_val[offsets[ok]]
    means = (w_sums / w_cnts[ok]).tolist()
    return means, total_valid


def compute_session_rhr_p10(
    hr_by_sec: Mapping[int, float] | DenseHRStream,
    start_ts: int,
    end_ts: int,
    window_sec: int = 300,
    min_valid_samples_per_window: int = 210,
) -> float | None:
    """Compute intra-session RHR (`p10` of 5-min rolling mean HR in `[30, 120] bpm`).

    Matches `compute_nocturnal_rhr`'s primary estimator without the 60-min session floor,
    used as the cold-start fallback inside `classify_epochs` when no RHR baseline exists.
    """
    if end_ts <= start_ts:
        return None
    rolling_5m, _ = _rolling_window_means_hr(
        hr_by_sec,
        start_ts,
        end_ts,
        window_sec=window_sec,
        step_sec=30,
        min_valid_samples=min_valid_samples_per_window,
    )
    if not rolling_5m:
        return None
    return float(np.percentile(rolling_5m, 10))


def compute_nocturnal_rhr(
    hr_by_sec: Mapping[int, float] | DenseHRStream,
    sleep_start: int,
    sleep_end: int,
    window_sec: int = 300,
    min_valid_samples_per_window: int = 210,
    min_total_valid_samples: int = 3600,  # 60 minutes
) -> RHRResult:
    if sleep_end <= sleep_start:
        return RHRResult(None, None, None, 0.0)

    rolling_5m, total_valid = _rolling_window_means_hr(
        hr_by_sec,
        sleep_start,
        sleep_end,
        window_sec=window_sec,
        step_sec=30,
        min_valid_samples=min_valid_samples_per_window,
    )
    valid_minutes = total_valid / 60.0
    if total_valid < min_total_valid_samples or not rolling_5m:
        return RHRResult(None, None, None, valid_minutes)

    p10 = float(np.percentile(rolling_5m, 10))
    min_5m = float(min(rolling_5m))

    # Secondary comparator: lowest 30-minute rolling mean
    rolling_30m, _ = _rolling_window_means_hr(
        hr_by_sec,
        sleep_start,
        sleep_end,
        window_sec=1800,
        step_sec=60,
        min_valid_samples=1260,  # >=70% of 1800s
    )
    lowest_30m = float(min(rolling_30m)) if rolling_30m else None
    return RHRResult(
        rhr_bpm=p10,
        min_5m_rhr=min_5m,
        lowest_30m_rhr=lowest_30m,
        valid_hr_minutes=valid_minutes,
    )
