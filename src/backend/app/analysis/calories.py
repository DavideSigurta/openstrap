"""24h and workout energy expenditure (`v1.1.0-rc1`).

Implements `docs/ALGORITHMS.md` (`calories`, Wave B Block B1):
- Mifflin-St Jeor BMR (`+5` M, `-161` F, `-78` other).
- Continuous Flex-HR ramp from `(0.50 * HRmax, 1.15 * BMR_min)` to
  `(HRmax, max(ee_max, 1.15 * BMR_min))` where `ee_max` is Keytel (2005).
- Workout totals include BMR over the workout duration; resistance/mobility use
  Compendium 2024 MET values (strength optionally modulated by sRPE).
- Daily aggregation replaces workout-span seconds with the workout total so
  workout calories are never double-counted, and imputes pure BMR during missing
  or unworn seconds.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence
import math
import numpy as np

from .streams import DenseHRStream


COMPENDIUM_2024_MET: dict[str, float] = {
    "padel": 6.5,
    "cycling": 6.8,
    "running": 8.3,
    "hiit": 7.5,
    "walking": 3.8,
    "strength": 3.8,
    "mobility": 2.3,
    "other": 4.0,
    # Legacy alias retained for older workout payloads.
    "cardio": 6.5,
}

STRENGTH_DEFAULT_MET = 3.8
MOBILITY_MET = 2.3


@dataclass(frozen=True)
class WorkoutCaloriesResult:
    calories_kcal: float | None
    active_kcal: float | None
    method: str


@dataclass(frozen=True)
class DailyCaloriesResult:
    calories_kcal: float | None
    bmr_kcal: float | None
    active_kcal: float | None
    workouts_kcal: float | None
    coverage_pct: float | None


def _normalize_sex(sex: str | None) -> str:
    if sex is None:
        return "other"
    s = str(sex).strip().lower()
    if s in ("m", "male", "man"):
        return "male"
    if s in ("f", "female", "woman"):
        return "female"
    return "other"


def compute_bmr_mifflin_st_jeor(
    weight_kg: float | None,
    height_cm: float | None,
    age_years: float | None,
    sex: str | None,
) -> float | None:
    """Return Mifflin-St Jeor BMR in kcal/day, or `None` if profile inputs are invalid."""
    if weight_kg is None or height_cm is None or age_years is None:
        return None
    try:
        w = float(weight_kg)
        h = float(height_cm)
        a = float(age_years)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(w) and math.isfinite(h) and math.isfinite(a)):
        return None
    if w <= 0.0 or h <= 0.0 or a < 0.0:
        return None

    sex_norm = _normalize_sex(sex)
    if sex_norm == "male":
        s = 5.0
    elif sex_norm == "female":
        s = -161.0
    else:
        s = -78.0
    return float(10.0 * w + 6.25 * h - 5.0 * a + s)


def keytel_kcal_per_min(
    hr: float,
    weight_kg: float,
    age_years: float,
    sex: str | None,
) -> float:
    """Keytel et al. (2005) energetic expenditure in kcal/min (sex-specific)."""
    hr_f = float(hr)
    w = float(weight_kg)
    a = float(age_years)
    male = (-55.0969 + 0.6309 * hr_f + 0.1988 * w + 0.2017 * a) / 4.184
    female = (-20.4022 + 0.4472 * hr_f - 0.1263 * w + 0.0740 * a) / 4.184
    sex_norm = _normalize_sex(sex)
    if sex_norm == "male":
        return float(male)
    if sex_norm == "female":
        return float(female)
    return float(0.5 * (male + female))


def ee_kcal_per_min_continuous(
    hr: float,
    bmr_min: float,
    hrmax: float,
    ee_max: float,
) -> float:
    """Continuous ramp from `(0.50*HRmax, 1.15*BMR_min)` to `(HRmax, max(ee_max, 1.15*BMR_min))`."""
    bmr_min_f = float(bmr_min)
    ee_sed = 1.15 * bmr_min_f
    hrmax_f = float(hrmax)
    hr_flex = 0.50 * hrmax_f
    upper = max(float(ee_max), ee_sed)
    if not math.isfinite(hr_flex) or hrmax_f <= hr_flex:
        return float(ee_sed)
    if float(hr) <= hr_flex:
        return float(ee_sed)
    if float(hr) >= hrmax_f:
        return float(upper)
    frac = (float(hr) - hr_flex) / (hrmax_f - hr_flex)
    frac = min(1.0, max(0.0, frac))
    return float(ee_sed + frac * (upper - ee_sed))


def _hr_slice(
    hr_stream: Mapping[int, float] | DenseHRStream | None,
    start_ts: int,
    end_ts: int,
) -> np.ndarray:
    length = max(0, int(end_ts) - int(start_ts))
    if length == 0:
        return np.empty(0, dtype=np.float64)
    if hr_stream is None:
        return np.full(length, np.nan, dtype=np.float64)
    if isinstance(hr_stream, DenseHRStream):
        return hr_stream.slice_array(start_ts, end_ts).astype(np.float64, copy=True)
    arr = np.full(length, np.nan, dtype=np.float64)
    lo = int(start_ts)
    hi = int(end_ts)
    for ts, val in hr_stream.items():
        if lo <= ts < hi:
            try:
                arr[int(ts) - lo] = float(val)
            except (TypeError, ValueError):
                pass
    return arr


def compute_workout_calories(
    category: str,
    start_ts: int,
    end_ts: int,
    hr_stream: Mapping[int, float] | DenseHRStream | None,
    weight_kg: float | None,
    height_cm: float | None,
    age_years: float | None,
    sex: str | None,
    hrmax: float | None,
    srpe: float | None = None,
) -> WorkoutCaloriesResult:
    """Compute total and active workout calories (total includes BMR over duration)."""
    bmr_day = compute_bmr_mifflin_st_jeor(weight_kg, height_cm, age_years, sex)
    if bmr_day is None:
        return WorkoutCaloriesResult(None, None, "missing_profile")

    duration_sec = max(0, int(end_ts) - int(start_ts))
    if duration_sec <= 0:
        return WorkoutCaloriesResult(0.0, 0.0, "zero_duration")

    w = float(weight_kg)
    a = float(age_years)
    bmr_min = bmr_day / 1440.0
    duration_min = duration_sec / 60.0
    duration_hours = duration_sec / 3600.0

    cat = str(category).strip().lower() if category is not None else "other"
    if cat not in COMPENDIUM_2024_MET:
        cat = "other"

    def _met_result(met: float, method: str) -> WorkoutCaloriesResult:
        total = float(met * w * duration_hours)
        bmr_component = bmr_min * duration_min
        return WorkoutCaloriesResult(total, float(total - bmr_component), method)

    if cat == "mobility":
        return _met_result(MOBILITY_MET, "compendium_2024_met")

    if cat == "strength":
        if srpe is None:
            met = STRENGTH_DEFAULT_MET
            return _met_result(met, "compendium_2024_met")
        srpe_f = float(srpe)
        srpe_clamped = min(10.0, max(1.0, srpe_f))
        met = 3.0 + 0.25 * (srpe_clamped - 1.0)
        return _met_result(met, "srpe_met")

    fallback_met = COMPENDIUM_2024_MET[cat]
    if hrmax is None or not math.isfinite(float(hrmax)) or float(hrmax) <= 0.0:
        return _met_result(fallback_met, "compendium_2024_met_fallback")

    hrmax_f = float(hrmax)
    hr_arr = _hr_slice(hr_stream, start_ts, end_ts)
    valid_mask = np.isfinite(hr_arr) & (hr_arr >= 30.0) & (hr_arr <= 230.0)
    valid_count = int(np.sum(valid_mask))
    coverage = valid_count / float(duration_sec)
    if coverage < 0.50 or valid_count == 0:
        return _met_result(fallback_met, "compendium_2024_met_fallback")

    ee_max = keytel_kcal_per_min(hrmax_f, w, a, sex)
    valid_hrs = hr_arr[valid_mask]
    # Vectorized continuous ramp over valid seconds.
    ee_sed = 1.15 * bmr_min
    hr_flex = 0.50 * hrmax_f
    upper = max(ee_max, ee_sed)
    frac = np.clip((valid_hrs - hr_flex) / (hrmax_f - hr_flex), 0.0, 1.0)
    ee_rates = np.where(valid_hrs <= hr_flex, ee_sed, ee_sed + frac * (upper - ee_sed))
    mean_kcal_per_min = float(np.sum(ee_rates, dtype=np.float64) / valid_count)
    total = mean_kcal_per_min * duration_min
    bmr_component = bmr_min * duration_min
    return WorkoutCaloriesResult(float(total), float(total - bmr_component), "hr_ramp_continuous")


def _normalize_workout_entries(
    entries: Sequence[Any],
) -> list[tuple[int, int, WorkoutCaloriesResult | None]]:
    out: list[tuple[int, int, WorkoutCaloriesResult | None]] = []
    if entries is None:
        return out
    for entry in entries:
        if isinstance(entry, Mapping):
            s = entry.get("start_ts", entry.get("start"))
            e = entry.get("end_ts", entry.get("end"))
            res = entry.get("result", entry.get("workout_result"))
            if s is not None and e is not None:
                out.append((int(s), int(e), res))
            continue
        if isinstance(entry, (tuple, list)):
            if len(entry) == 3:
                a, b, c = entry
                if isinstance(a, WorkoutCaloriesResult):
                    out.append((int(b), int(c), a))
                else:
                    out.append((int(a), int(b), c))
            elif len(entry) == 2:
                span, res = entry
                if isinstance(span, (tuple, list)) and len(span) == 2:
                    out.append((int(span[0]), int(span[1]), res))
            continue
        if hasattr(entry, "start_ts") and hasattr(entry, "end_ts"):
            res = getattr(entry, "result", None)
            if res is None and isinstance(entry, WorkoutCaloriesResult):
                res = entry
            out.append((int(getattr(entry, "start_ts")), int(getattr(entry, "end_ts")), res))
    return out


def compute_daily_calories(
    day_start_ts: int,
    day_end_ts: int,
    hr_stream: Mapping[int, float] | DenseHRStream | None,
    sleep_intervals: Sequence[tuple[int, int]] | None,
    workout_results_with_spans: Sequence[Any] | None,
    weight_kg: float | None,
    height_cm: float | None,
    age_years: float | None,
    sex: str | None,
    hrmax: float | None,
) -> DailyCaloriesResult:
    """Aggregate non-overlapping 24h energy expenditure with BMR imputation."""
    bmr_day = compute_bmr_mifflin_st_jeor(weight_kg, height_cm, age_years, sex)
    if bmr_day is None:
        return DailyCaloriesResult(None, None, None, None, None)
    if hrmax is None or not math.isfinite(float(hrmax)) or float(hrmax) <= 0.0:
        return DailyCaloriesResult(None, None, None, None, None)

    day_len = max(0, int(day_end_ts) - int(day_start_ts))
    if day_len == 0:
        return DailyCaloriesResult(0.0, 0.0, 0.0, 0.0, 0.0)

    w = float(weight_kg)
    a = float(age_years)
    bmr_min = bmr_day / 1440.0
    hrmax_f = float(hrmax)
    ee_sed = 1.15 * bmr_min
    ee_max = keytel_kcal_per_min(hrmax_f, w, a, sex)
    upper = max(ee_max, ee_sed)
    hr_flex = 0.50 * hrmax_f

    hr_arr = _hr_slice(hr_stream, day_start_ts, day_end_ts)
    valid_hr = np.isfinite(hr_arr) & (hr_arr >= 30.0) & (hr_arr <= 230.0)

    sleep_mask = np.zeros(day_len, dtype=bool)
    if sleep_intervals:
        for interval in sleep_intervals:
            if interval is None or len(interval) < 2:
                continue
            s, e = int(interval[0]), int(interval[1])
            lo = max(0, s - int(day_start_ts))
            hi = min(day_len, e - int(day_start_ts))
            if hi > lo:
                sleep_mask[lo:hi] = True

    # Per-second kcal: missing/unworn defaults to pure BMR (never 0).
    rates = np.full(day_len, bmr_min / 60.0, dtype=np.float64)
    awake_valid = valid_hr & ~sleep_mask
    if bool(np.any(awake_valid)):
        awake_hrs = hr_arr[awake_valid]
        frac = np.clip((awake_hrs - hr_flex) / (hrmax_f - hr_flex), 0.0, 1.0)
        ee = np.where(awake_hrs <= hr_flex, ee_sed, ee_sed + frac * (upper - ee_sed))
        rates[awake_valid] = ee / 60.0
    sleep_valid = valid_hr & sleep_mask
    if bool(np.any(sleep_valid)):
        rates[sleep_valid] = (0.95 * bmr_min) / 60.0

    workout_entries = _normalize_workout_entries(workout_results_with_spans or [])
    # Ownership mask guarantees each second belongs to at most one workout.
    owner = np.full(day_len, -1, dtype=np.int32)
    span_durations_sec: list[int] = []
    workout_totals: list[float | None] = []
    for idx, (w_start, w_end, res) in enumerate(workout_entries):
        duration = max(0, w_end - w_start)
        calories = res.calories_kcal if isinstance(res, WorkoutCaloriesResult) else None
        span_durations_sec.append(duration)
        workout_totals.append(calories)
        if duration <= 0 or calories is None:
            continue
        lo = max(0, w_start - int(day_start_ts))
        hi = min(day_len, w_end - int(day_start_ts))
        if hi > lo:
            owner[lo:hi] = idx

    total_kcal = float(np.sum(rates[owner < 0], dtype=np.float64))
    workouts_kcal = 0.0
    if workout_entries:
        for idx, (_, _, res) in enumerate(workout_entries):
            calories = workout_totals[idx]
            duration = span_durations_sec[idx]
            if calories is None or duration <= 0:
                continue
            owned_count = int(np.sum(owner == idx))
            if owned_count <= 0:
                continue
            contribution = float(calories) * (owned_count / float(duration))
            total_kcal += contribution
            workouts_kcal += contribution

    bmr_kcal = bmr_min * (day_len / 60.0)
    active_kcal = total_kcal - bmr_kcal
    coverage_pct = 100.0 * float(np.sum(valid_hr)) / float(day_len)
    return DailyCaloriesResult(
        calories_kcal=float(total_kcal),
        bmr_kcal=float(bmr_kcal),
        active_kcal=float(active_kcal),
        workouts_kcal=float(workouts_kcal),
        coverage_pct=float(coverage_pct),
    )
