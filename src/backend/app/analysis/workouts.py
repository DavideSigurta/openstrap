"""Workout metrics: Hybrid Load (cardio + sRPE), %HRmax zones, robust 30s peak HR, and HRR 1/2-min.

Implements `docs/ALGORITHMS.md` (`hybrid_load` and `hrr_zones`, `v1.0.0`).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence
import numpy as np

from .strain import compute_edwards_trimp, edwards_zone
from .streams import DenseHRStream


@dataclass(frozen=True)
class WorkoutMetricsResult:
    avg_hr: float | None
    peak_hr: int | None
    robust_peak_hr: float | None
    trimp: float
    strain: float
    srpe_load_au: float | None
    hybrid_load: float
    zone_time_pct: dict[str, float]
    time_above_85_hrmax_s: int
    hrr_1min: float | None
    hrr_2min: float | None
    recovery_protocol: str
    hrmax_used: float
    calories_kcal: float | None = None
    calories_active_kcal: float | None = None
    calories_method: str | None = None


def compute_robust_peak_hr(
    hr_by_sec: Mapping[int, float] | DenseHRStream,
    start_ts: int,
    end_ts: int,
    window_sec: int = 30,
    min_samples: int = 20,
) -> float | None:
    """Maximum 30-second rolling median HR inside a workout (artifact-robust for upward HRmax)."""
    if end_ts - start_ts < window_sec:
        return None
    best: float | None = None
    if isinstance(hr_by_sec, DenseHRStream):
        arr = hr_by_sec.slice_array(start_ts, end_ts)
        n = int(arr.shape[0])
        for offset in range(0, n - window_sec + 1, 5):
            win = arr[offset : offset + window_sec]
            valid = win[(~np.isnan(win)) & (win >= 30.0) & (win <= 230.0)]
            if valid.size >= min_samples:
                med = float(np.median(valid))
                if best is None or med > best:
                    best = med
        return best

    for w_start in range(start_ts, end_ts - window_sec + 1, 5):
        vals = [
            hr_by_sec[t]
            for t in range(w_start, w_start + window_sec)
            if t in hr_by_sec and 30.0 <= hr_by_sec[t] <= 230.0
        ]
        if len(vals) >= min_samples:
            med = float(np.median(vals))
            if best is None or med > best:
                best = med
    return best


def compute_hrr_1_2(
    hr_by_sec: Mapping[int, float] | DenseHRStream,
    start_ts: int,
    end_ts: int,
    hrmax: float,
    anchor_window_sec: int = 120,
    min_peak_hrmax_frac: float = 0.65,
) -> tuple[float | None, float | None]:
    """Compute HRR1 (+60s) and HRR2 (+120s) anchored to peak 10s rolling median in final 2 min."""
    search_start = max(start_ts, end_ts - anchor_window_sec)
    best_hr: float | None = None
    best_ts: int | None = None

    if isinstance(hr_by_sec, DenseHRStream):
        anchor_lo = search_start - 9
        anchor_arr = hr_by_sec.slice_array(anchor_lo, end_ts + 1)
        for t in range(search_start, end_ts + 1):
            lo = (t - 9) - anchor_lo
            win = anchor_arr[lo : lo + 10]
            valid = win[(~np.isnan(win)) & (win >= 30.0) & (win <= 230.0)]
            if valid.size >= 6:
                med = float(np.median(valid))
                if best_hr is None or med >= best_hr:
                    best_hr = med
                    best_ts = t
    else:
        for t in range(search_start, end_ts + 1):
            vals = [
                hr_by_sec[k]
                for k in range(t - 9, t + 1)
                if k in hr_by_sec and 30.0 <= hr_by_sec[k] <= 230.0
            ]
            if len(vals) >= 6:
                med = float(np.median(vals))
                # Use >= so on a peak HR plateau we anchor to the LAST second before recovery drop
                if best_hr is None or med >= best_hr:
                    best_hr = med
                    best_ts = t

    if best_hr is None or best_ts is None or best_hr < min_peak_hrmax_frac * hrmax:
        return None, None

    def _window_median(center_ts: int) -> float | None:
        if isinstance(hr_by_sec, DenseHRStream):
            win = hr_by_sec.slice_array(center_ts - 5, center_ts + 6)
            valid = win[(~np.isnan(win)) & (win >= 30.0) & (win <= 230.0)]
            if valid.size < 8:
                return None
            return float(np.median(valid))
        vals = [
            hr_by_sec[k]
            for k in range(center_ts - 5, center_ts + 6)
            if k in hr_by_sec and 30.0 <= hr_by_sec[k] <= 230.0
        ]
        if len(vals) < 8:  # >= 70% of 11s window
            return None
        return float(np.median(vals))

    hr_60 = _window_median(best_ts + 60)
    hr_120 = _window_median(best_ts + 120)

    hrr1 = (best_hr - hr_60) if hr_60 is not None else None
    hrr2 = (best_hr - hr_120) if hr_120 is not None else None
    return hrr1, hrr2


def compute_workout_metrics(
    hr_by_sec: Mapping[int, float] | DenseHRStream,
    start_ts: int,
    end_ts: int,
    hrmax: float,
    srpe: int | None = None,
    recovery_protocol: str = "unknown",
    active_duration_s: int | None = None,
    srpe_scale_c: float = 1.0 / 3.0,
    t_ref: float = 600.0,
) -> WorkoutMetricsResult:
    """Compute per-workout cardio zones, TRIMP, Foster sRPE load, hybrid load, and HRR1/2."""
    if isinstance(hr_by_sec, DenseHRStream):
        raw_arr = hr_by_sec.slice_array(start_ts, end_ts + 1)
        valid_mask = (~np.isnan(raw_arr)) & (raw_arr >= 30.0) & (raw_arr <= 230.0)
        wk_arr = raw_arr[valid_mask].astype(np.float64, copy=False)
        strain_res = compute_edwards_trimp(wk_arr, hrmax=hrmax, t_ref=t_ref)
        total_n = int(wk_arr.size)
        avg_hr = float(np.mean(wk_arr)) if total_n > 0 else None
        peak_hr = int(round(float(np.max(wk_arr)))) if total_n > 0 else None
        above_85 = int(np.sum(wk_arr >= 0.85 * hrmax)) if total_n > 0 else 0
        zone_counts = {z: int(round(strain_res.zone_minutes[z] * 60.0)) for z in range(6)}
    else:
        wk_hrs = [
            hr_by_sec[t]
            for t in range(start_ts, end_ts + 1)
            if t in hr_by_sec and 30.0 <= hr_by_sec[t] <= 230.0
        ]
        strain_res = compute_edwards_trimp(wk_hrs, hrmax=hrmax, t_ref=t_ref)
        total_n = len(wk_hrs)
        avg_hr = float(np.mean(wk_hrs)) if total_n > 0 else None
        peak_hr = int(round(max(wk_hrs))) if total_n > 0 else None
        zone_counts = {z: 0 for z in range(6)}
        above_85 = 0
        thresh_85 = 0.85 * hrmax
        for hr in wk_hrs:
            zone_counts[edwards_zone(hr, hrmax)] += 1
            if hr >= thresh_85:
                above_85 += 1

    robust_peak = compute_robust_peak_hr(hr_by_sec, start_ts, end_ts)

    if total_n > 0:
        zone_pct = {str(z): round(100.0 * zone_counts[z] / total_n, 2) for z in range(6)}
        # Adjust rounding residual on largest bucket so sum == 100.00 exactly
        diff = round(100.0 - sum(zone_pct.values()), 2)
        if diff != 0:
            largest = max(zone_pct, key=lambda k: zone_pct[k])
            zone_pct[largest] = round(zone_pct[largest] + diff, 2)
    else:
        zone_pct = {str(z): 0.0 for z in range(6)}

    wall_duration_s = max(0, end_ts - start_ts)
    if active_duration_s is not None and active_duration_s > 0:
        effective_duration_s = min(active_duration_s, wall_duration_s)
    else:
        effective_duration_s = wall_duration_s
    duration_min = effective_duration_s / 60.0
    srpe_load = (float(srpe) * duration_min) if srpe is not None else None
    if srpe_load is not None:
        hybrid_load = max(strain_res.trimp, srpe_scale_c * srpe_load)
    else:
        hybrid_load = strain_res.trimp

    hrr1, hrr2 = compute_hrr_1_2(hr_by_sec, start_ts, end_ts, hrmax=hrmax)

    return WorkoutMetricsResult(
        avg_hr=avg_hr,
        peak_hr=peak_hr,
        robust_peak_hr=robust_peak,
        trimp=strain_res.trimp,
        strain=strain_res.strain or 0.0,
        srpe_load_au=srpe_load,
        hybrid_load=float(hybrid_load),
        zone_time_pct=zone_pct,
        time_above_85_hrmax_s=above_85,
        hrr_1min=hrr1,
        hrr_2min=hrr2,
        recovery_protocol=recovery_protocol,
        hrmax_used=hrmax,
    )


def compute_daily_hybrid_load(
    day_trimp_total: float,
    workouts: Sequence[tuple[float, float | None]],  # (workout_trimp, workout_srpe_load_au)
    srpe_scale_c: float = 1.0 / 3.0,
) -> tuple[float, float]:
    """Per-workout substitution: `TRIMP_outside + sum(max(TRIMP_k, c * sRPE_Load_k))`.

    Returns `(daily_hybrid_load, total_srpe_load_au)`.
    """
    workouts_trimp_sum = sum(w_trimp for w_trimp, _ in workouts)
    trimp_outside = max(0.0, day_trimp_total - workouts_trimp_sum)
    total_srpe = sum(s for _, s in workouts if s is not None)
    substituted_sum = sum(
        max(w_trimp, srpe_scale_c * w_srpe) if w_srpe is not None else w_trimp
        for w_trimp, w_srpe in workouts
    )
    return float(trimp_outside + substituted_sum), float(total_srpe)


def compute_daily_hybrid_load_from_streams(
    hr_by_sec: Mapping[int, float] | DenseHRStream,
    strain_start: int,
    day_strain_end: int,
    hrmax: float,
    day_workouts: Sequence[tuple[int, int, float | None]],  # (start_ts, end_ts, srpe_load_au)
    all_workouts_for_outside: Sequence[tuple[int, int]] | None = None,
    srpe_scale_c: float = 1.0 / 3.0,
    t_ref: float = 600.0,
) -> tuple[float, float, float]:
    """Compute `(hybrid_load, total_srpe_load_au, trimp_outside)` directly from HR streams.

    - `trimp_outside` is computed on HR samples in `[strain_start, day_strain_end)`
      not falling inside any `[w_start, w_end]` interval.
    - Overlapping or partially out-of-window workouts never double-count cardio TRIMP,
      and when no workout has `sRPE`, `hybrid_load == trimp_day` identically.
    """
    exclude_spans = (
        list(all_workouts_for_outside)
        if all_workouts_for_outside is not None
        else [(s, e) for s, e, _ in day_workouts]
    )
    overlapping_spans = [
        (s, e) for s, e in exclude_spans if e >= strain_start and s < day_strain_end
    ]

    if isinstance(hr_by_sec, DenseHRStream):
        span_len = max(0, day_strain_end - strain_start)
        arr = hr_by_sec.slice_array(strain_start, day_strain_end)
        if not overlapping_spans:
            trimp_outside = compute_edwards_trimp(arr, hrmax=hrmax, t_ref=t_ref).trimp
            trimp_workouts_union = 0.0
        else:
            in_mask = np.zeros(span_len, dtype=bool)
            for w_s, w_e in overlapping_spans:
                lo = max(0, w_s - strain_start)
                hi = min(span_len, w_e - strain_start + 1)
                if hi > lo:
                    in_mask[lo:hi] = True
            trimp_outside = compute_edwards_trimp(arr[~in_mask], hrmax=hrmax, t_ref=t_ref).trimp
            trimp_workouts_union = compute_edwards_trimp(arr[in_mask], hrmax=hrmax, t_ref=t_ref).trimp

        total_srpe = sum(srpe for _, _, srpe in day_workouts if srpe is not None)
        extra_srpe_load = 0.0
        for w_s, w_e, w_srpe in day_workouts:
            if w_srpe is None:
                continue
            in_lo = max(strain_start, w_s)
            in_hi = min(day_strain_end, w_e + 1)
            w_arr = hr_by_sec.slice_array(in_lo, in_hi)
            w_trimp_in_window = compute_edwards_trimp(w_arr, hrmax=hrmax, t_ref=t_ref).trimp
            extra_srpe_load += max(0.0, srpe_scale_c * w_srpe - w_trimp_in_window)

        hybrid_load = float(trimp_outside + trimp_workouts_union + extra_srpe_load)
        return hybrid_load, float(total_srpe), float(trimp_outside)

    outside_hrs: list[float] = []
    inside_hrs: list[float] = []
    for t in range(strain_start, day_strain_end):
        if t not in hr_by_sec:
            continue
        hr_val = hr_by_sec[t]
        if any(w_s <= t <= w_e for w_s, w_e in overlapping_spans):
            inside_hrs.append(hr_val)
        else:
            outside_hrs.append(hr_val)

    trimp_outside = compute_edwards_trimp(outside_hrs, hrmax=hrmax, t_ref=t_ref).trimp
    trimp_workouts_union = compute_edwards_trimp(inside_hrs, hrmax=hrmax, t_ref=t_ref).trimp

    total_srpe = sum(srpe for _, _, srpe in day_workouts if srpe is not None)
    extra_srpe_load = 0.0
    for w_s, w_e, w_srpe in day_workouts:
        if w_srpe is None:
            continue
        in_lo = max(strain_start, w_s)
        in_hi = min(day_strain_end, w_e + 1)
        w_in_hrs = [
            hr_by_sec[t]
            for t in range(in_lo, in_hi)
            if t in hr_by_sec
        ]
        w_trimp_in_window = compute_edwards_trimp(w_in_hrs, hrmax=hrmax, t_ref=t_ref).trimp
        extra_srpe_load += max(0.0, srpe_scale_c * w_srpe - w_trimp_in_window)

    hybrid_load = float(trimp_outside + trimp_workouts_union + extra_srpe_load)
    return hybrid_load, float(total_srpe), float(trimp_outside)
