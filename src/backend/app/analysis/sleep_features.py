"""Per-epoch sleep features and Viterbi 4-class staging (Wave A).

Pure NumPy/stdlib implementation with bounded memory (<1 MiB per night).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence
import math
import numpy as np

from .hrv import RRSample, iter_window_ln_rmssd
from .qc import EpochQC
from .streams import CompactRRStream, DenseHRStream

_HR_MIN = 30.0
_HR_MAX = 180.0
_ROLLING_5M_SEC = 300
_STATE_NAMES = ("wake", "light", "deep", "rem")


@dataclass(frozen=True)
class SleepEpochFeatures:
    hr_mean: np.ndarray
    hr_nadir: float
    d_hr: np.ndarray
    hr_sd_5m: np.ndarray
    d_ln_rmssd: np.ndarray
    rr_cov_5m: np.ndarray
    ang_ch: np.ndarray
    elapsed_h: np.ndarray
    valid_mask: np.ndarray


def _dense_hr_array(
    hr_by_sec: Mapping[int, float] | DenseHRStream,
    start_ts: int,
    end_ts: int,
) -> np.ndarray:
    """Return 1 Hz HR values in `[30, 180]` bpm over `[start_ts, end_ts)` (`NaN` outside)."""
    length = max(0, int(end_ts) - int(start_ts))
    if length == 0:
        return np.empty(0, dtype=np.float64)
    if isinstance(hr_by_sec, DenseHRStream):
        arr = hr_by_sec.slice_array(start_ts, end_ts).astype(np.float64, copy=True)
        invalid = (~np.isfinite(arr)) | (arr < _HR_MIN) | (arr > _HR_MAX)
        arr[invalid] = np.nan
        return arr
    arr = np.full(length, np.nan, dtype=np.float64)
    for t in range(int(start_ts), int(end_ts)):
        if t in hr_by_sec:
            val = float(hr_by_sec[t])
            if _HR_MIN <= val <= _HR_MAX:
                arr[t - start_ts] = val
    return arr


def _epoch_starts(ep_slice: Sequence[EpochQC]) -> list[int]:
    return [int(ep.epoch_start) for ep in ep_slice]


def extract_sleep_features(
    ep_slice: Sequence[EpochQC],
    ch_slice: Sequence[float | None],
    hr_by_sec: Mapping[int, float] | DenseHRStream,
    *,
    rr_stream: CompactRRStream | Sequence[RRSample] | None = None,
    still_threshold: float = 0.35,
    rhr_fallback: float | None = None,
    epoch_sec: int = 30,
) -> SleepEpochFeatures:
    """Extract 30s HR, motion, and 5-min HRV features for a block of epochs."""
    n = len(ep_slice)
    if n == 0:
        empty = np.empty(0, dtype=np.float64)
        nadir = (
            float(rhr_fallback)
            if rhr_fallback is not None and math.isfinite(float(rhr_fallback))
            else 60.0
        )
        return SleepEpochFeatures(
            hr_mean=empty.copy(),
            hr_nadir=nadir,
            d_hr=empty.copy(),
            hr_sd_5m=empty.copy(),
            d_ln_rmssd=empty.copy(),
            rr_cov_5m=empty.copy(),
            ang_ch=empty.copy(),
            elapsed_h=empty.copy(),
            valid_mask=np.empty(0, dtype=bool),
        )

    starts = _epoch_starts(ep_slice)
    base_ts = starts[0]
    end_ts = starts[-1] + epoch_sec
    hr_arr = _dense_hr_array(hr_by_sec, base_ts, end_ts)
    total_len = int(hr_arr.shape[0])

    hr_mean = np.full(n, np.nan, dtype=np.float64)
    hr_5m_mean = np.full(n, np.nan, dtype=np.float64)
    hr_sd_5m = np.full(n, np.nan, dtype=np.float64)
    half = _ROLLING_5M_SEC // 2

    for i, ep_s in enumerate(starts):
        lo = ep_s - base_ts
        hi = min(total_len, lo + epoch_sec)
        if lo < 0 or hi <= lo:
            continue
        seg = hr_arr[lo:hi]
        valid_seg = seg[~np.isnan(seg)]
        if valid_seg.size > 0:
            hr_mean[i] = float(np.mean(valid_seg, dtype=np.float64))

        mid = ep_s + epoch_sec // 2
        w_lo = max(0, mid - half - base_ts)
        w_hi = min(total_len, mid + half - base_ts)
        if w_hi > w_lo:
            w_seg = hr_arr[w_lo:w_hi]
            valid_w = w_seg[~np.isnan(w_seg)]
            if valid_w.size > 0:
                hr_5m_mean[i] = float(np.mean(valid_w, dtype=np.float64))
            if valid_w.size > 1:
                hr_sd_5m[i] = float(np.std(valid_w, dtype=np.float64))

    valid_mask = np.array(
        [bool(qc.has_data and qc.worn) for qc in ep_slice], dtype=bool
    )
    ang_ch = np.full(n, np.nan, dtype=np.float64)
    for i in range(min(n, len(ch_slice))):
        val = ch_slice[i]
        if val is not None:
            ang_ch[i] = float(val)
    elapsed_h = (np.arange(n, dtype=np.float64) * float(epoch_sec)) / 3600.0

    low_motion = np.isnan(ang_ch) | (ang_ch < max(still_threshold * 2.0, 1.5))
    low_mask = valid_mask & low_motion & np.isfinite(hr_5m_mean)
    low_vals = hr_5m_mean[low_mask]
    if low_vals.size >= 10:
        hr_nadir = float(np.percentile(low_vals, 10.0))
    else:
        rest_vals = hr_mean[
            valid_mask & np.isfinite(hr_mean) & (hr_mean <= 120.0)
        ]
        if rest_vals.size > 0:
            hr_nadir = float(np.percentile(rest_vals, 10.0))
        elif rhr_fallback is not None and math.isfinite(float(rhr_fallback)):
            hr_nadir = float(rhr_fallback)
        else:
            hr_nadir = 60.0

    d_hr = np.where(np.isfinite(hr_mean), hr_mean - hr_nadir, np.nan)

    d_ln_rmssd = np.full(n, np.nan, dtype=np.float64)
    rr_cov_5m = np.full(n, np.nan, dtype=np.float64)
    if rr_stream is not None:
        ep_start_arr = np.asarray(starts, dtype=np.int64)
        ep_end_arr = ep_start_arr + epoch_sec
        ln_sum = np.zeros(n, dtype=np.float64)
        ln_cnt = np.zeros(n, dtype=np.int32)
        cov_sum = np.zeros(n, dtype=np.float64)
        cov_cnt = np.zeros(n, dtype=np.int32)
        valid_ln_vals: list[float] = []
        for w_start, w_ln, w_cov in iter_window_ln_rmssd(
            rr_stream,
            hr_by_sec,
            starts[0],
            starts[-1] + epoch_sec,
        ):
            if w_ln is not None and math.isfinite(w_ln):
                valid_ln_vals.append(float(w_ln))
            overlap = (ep_start_arr < w_start + 300) & (ep_end_arr > w_start)
            if not bool(np.any(overlap)):
                continue
            if w_ln is not None and math.isfinite(w_ln):
                ln_sum[overlap] += float(w_ln)
                ln_cnt[overlap] += 1
            if w_cov is not None and math.isfinite(w_cov):
                cov_sum[overlap] += float(w_cov)
                cov_cnt[overlap] += 1
        has_ln = ln_cnt > 0
        ln_mapped = np.full(n, np.nan, dtype=np.float64)
        ln_mapped[has_ln] = ln_sum[has_ln] / ln_cnt[has_ln]
        has_cov = cov_cnt > 0
        rr_cov_5m[has_cov] = cov_sum[has_cov] / cov_cnt[has_cov]
        if len(valid_ln_vals) >= 3:
            med_ln = float(np.median(np.asarray(valid_ln_vals, dtype=np.float64)))
            finite_ln = np.isfinite(ln_mapped)
            d_ln_rmssd[finite_ln] = ln_mapped[finite_ln] - med_ln

    return SleepEpochFeatures(
        hr_mean=hr_mean,
        hr_nadir=hr_nadir,
        d_hr=d_hr,
        hr_sd_5m=hr_sd_5m,
        d_ln_rmssd=d_ln_rmssd,
        rr_cov_5m=rr_cov_5m,
        ang_ch=ang_ch,
        elapsed_h=elapsed_h,
        valid_mask=valid_mask,
    )


def _gauss_ll(x: float, mu: float, sigma: float) -> float:
    z = (x - mu) / sigma
    return -math.log(sigma) - 0.5 * z * z


def _deep_ultradian(h: float) -> float:
    if h <= 3.0:
        return 0.4
    if h >= 6.0:
        return -0.6
    return 0.4 - 1.0 * ((h - 3.0) / 3.0)


def _rem_ultradian(h: float) -> float:
    if h < 0.75:
        return -3.5
    if h < 1.5:
        return -3.5 + 3.5 * ((h - 0.75) / 0.75)
    if h < 3.0:
        return 0.35 * ((h - 1.5) / 1.5)
    return 0.35


def decode_stages_viterbi(
    features: SleepEpochFeatures,
    still_threshold: float,
) -> list[str]:
    """Decode 4-class sleep stages (`wake/light/deep/rem`, plus `unknown`) via Viterbi."""
    n = int(features.hr_mean.shape[0])
    if n == 0:
        return []

    trans = np.array(
        [
            [0.55, 0.443, 0.002, 0.005],
            [0.005, 0.935, 0.035, 0.025],
            [0.003, 0.065, 0.930, 0.002],
            [0.005, 0.063, 0.002, 0.930],
        ],
        dtype=np.float64,
    )
    trans /= trans.sum(axis=1, keepdims=True)
    log_a = np.log(trans)
    log_prior = np.log(np.array([0.15, 0.70, 0.149, 0.001], dtype=np.float64))

    wake_motion_thresh = max(still_threshold * 1.5, 4.5)
    emit = np.zeros((n, 4), dtype=np.float64)
    sustained_motion = np.zeros(n, dtype=bool)
    for i in range(n):
        ang_i = float(features.ang_ch[i])
        if math.isfinite(ang_i) and ang_i >= wake_motion_thresh:
            prev_ok = (
                i > 0
                and math.isfinite(float(features.ang_ch[i - 1]))
                and float(features.ang_ch[i - 1]) >= 2.0
            )
            next_ok = (
                i + 1 < n
                and math.isfinite(float(features.ang_ch[i + 1]))
                and float(features.ang_ch[i + 1]) >= 2.0
            )
            sustained_motion[i] = bool(prev_ok or next_ok)

    for i in range(n):
        if not bool(features.valid_mask[i]):
            continue
        hrm = float(features.hr_mean[i])
        ang = float(features.ang_ch[i])
        if not math.isfinite(hrm):
            if sustained_motion[i]:
                emit[i, 0] += 7.5
                emit[i, 1] -= 4.0
                emit[i, 2] -= 6.0
                emit[i, 3] -= 6.0
            elif math.isfinite(ang) and ang >= wake_motion_thresh:
                emit[i, 2] -= 6.0
                emit[i, 3] -= 6.0
            continue

        d_hr = float(features.d_hr[i])
        sd = float(features.hr_sd_5m[i])
        d_ln = float(features.d_ln_rmssd[i])
        rr_cov = float(features.rr_cov_5m[i])
        h = float(features.elapsed_h[i])
        has_sd = math.isfinite(sd)
        has_dln = math.isfinite(d_ln)
        has_ang = math.isfinite(ang)

        w, l, d, r = 0.0, 0.0, 0.0, 0.0

        # deep
        d += _gauss_ll(d_hr, 0.5, 1.8)
        if has_sd:
            d += _gauss_ll(sd, 1.3, 0.9)
        if has_dln:
            d += _gauss_ll(d_ln, 0.18, 0.35)
        if has_ang:
            if ang >= 1.0:
                d -= 6.0
            if ang >= 2.0:
                d -= 12.0
        d += _deep_ultradian(h)

        # light
        l += _gauss_ll(d_hr, 3.5, 2.8)
        if has_sd:
            l += _gauss_ll(sd, 2.2, 1.3)
        if has_dln:
            l += _gauss_ll(d_ln, 0.0, 0.45)
        if has_ang and ang >= 3.0:
            l -= 3.0
        l += 0.5

        # rem
        r += _gauss_ll(d_hr, 7.0, 3.2)
        if has_sd:
            r += _gauss_ll(sd, 3.8, 1.8)
        if has_dln:
            r += _gauss_ll(d_ln, -0.15, 0.40)
        if has_ang:
            if ang >= 1.5:
                r -= 6.0
            if ang >= 2.0:
                r -= 6.0
            if ang >= 3.0:
                r -= 12.0
        r += _rem_ultradian(h) - 0.2

        # wake (inside SPT: motionless moderate HR is REM/Light, not Wake)
        w += _gauss_ll(d_hr, 18.0, 4.5)
        if has_sd:
            w += _gauss_ll(sd, 8.0, 2.5)
        if has_dln:
            w += _gauss_ll(d_ln, -0.35, 0.50)
        if not has_ang or ang < 1.5:
            w -= 2.5 if d_hr < 12.0 else 1.5

        if has_ang and ang >= wake_motion_thresh:
            d -= 6.0
            r -= 6.0
            if sustained_motion[i] or d_hr >= 12.0:
                w += 7.5
                l -= 4.0
        if d_hr >= 20.0:
            w += 8.0
            l -= 4.0
            d -= 6.0
            r -= 6.0
        elif d_hr >= 14.0 and (
            (has_ang and ang >= 2.0) or (math.isfinite(rr_cov) and rr_cov < 75.0)
        ):
            w += 7.0
            l -= 4.0
            d -= 6.0
            r -= 6.0
        if math.isfinite(rr_cov) and rr_cov < 65.0 and d_hr >= 8.0:
            w += 1.5

        emit[i, 0] = w
        emit[i, 1] = l
        emit[i, 2] = d
        emit[i, 3] = r

    dp = log_prior + emit[0]
    back = np.zeros((n, 4), dtype=np.int64)
    for i in range(1, n):
        scores = dp[:, None] + log_a
        back[i] = np.argmax(scores, axis=0)
        dp = scores[back[i], np.arange(4)] + emit[i]

    states = np.empty(n, dtype=np.int64)
    states[-1] = int(np.argmax(dp))
    for i in range(n - 1, 0, -1):
        states[i - 1] = back[i, states[i]]

    out: list[str] = []
    for i in range(n):
        if not bool(features.valid_mask[i]):
            out.append("unknown")
        else:
            out.append(_STATE_NAMES[int(states[i])])
    return out
