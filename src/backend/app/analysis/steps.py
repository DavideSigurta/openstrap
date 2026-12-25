"""Hybrid step counting (Wave B Block B2 — iPhone CoreMotion + WHOOP 1 Hz auxiliary).

Implements the approved `hybrid_steps` specification in `docs/ALGORITHMS.md`:
- Calendar-day window (`00:00 -> 24:00` local timezone).
- 15-minute aligned CoreMotion buckets (`ios_pedometer_buckets`), including explicit
  zero-step completed buckets so the backend unambiguously distinguishes
  "phone genuinely stationary" (`steps == 0` row present) from "not yet synced"
  (row absent).
- Absolute priority to iPhone CoreMotion: any bucket with `steps_coremotion > 0`
  contributes zero WHOOP auxiliary steps (zero double-counting by construction).
- Conservative WHOOP auxiliary estimation ONLY on present `steps_coremotion == 0`
  awake worn buckets, excluding non-locomotor workouts (`strength`, `cycling`,
  `mobility`), requiring both `HR >= 0.50 * HRmax` (Flex-HR) and wrist motion
  `median(|dg/dt|) >= 0.20 g` for >= 3 consecutive minutes.
- Returns `hybrid_steps = None` on days with zero synced CoreMotion buckets.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence

import numpy as np

from .streams import DenseGravStream, DenseHRStream

NON_LOCOMOTOR_WORKOUTS: frozenset[str] = frozenset({"strength", "cycling", "mobility"})
STEADY_LOCOMOTOR_WORKOUTS: frozenset[str] = frozenset({"walking", "running"})

FLEX_HR_FRACTION: float = 0.50
MOTION_MEDIAN_DG_THRESHOLD_G: float = 0.20
MIN_CONSECUTIVE_LOCOMOTOR_MIN: int = 3
CADENCE_STEADY_SPM: float = 105.0
CADENCE_INTERMITTENT_SPM: float = 90.0


@dataclass(frozen=True)
class PedometerBucket:
    """One CoreMotion pedometer bucket from `ios_pedometer_buckets`."""

    start_ts: int
    end_ts: int
    steps: int
    distance_m: float | None = None
    source: str = "iphone_coremotion"


@dataclass(frozen=True)
class WorkoutSpanCategory:
    """Minimal workout span + category needed for locomotor gating."""

    category: str
    start_ts: int
    end_ts: int


@dataclass(frozen=True)
class DailyStepsResult:
    """Daily hybrid step summary and transparent source breakdown."""

    hybrid_steps: int | None
    steps_coremotion: int
    steps_whoop_aux: int
    distance_m_coremotion: float | None
    pedometer_buckets_count: int
    steps_source_mode: str  # "none" | "coremotion_only" | "hybrid"


def _minute_overlaps_any(m_start: int, m_end: int, spans: Sequence[tuple[int, int]]) -> bool:
    for s0, s1 in spans:
        if m_start < s1 and m_end > s0:
            return True
    return False


def _minute_workout_category(
    m_start: int,
    m_end: int,
    workouts: Sequence[WorkoutSpanCategory],
) -> str | None:
    for wk in workouts:
        if m_start < wk.end_ts and m_end > wk.start_ts:
            return wk.category.lower()
    return None


def _hr_slice_for_minute(
    hr_source: DenseHRStream | Mapping[int, float],
    m_start: int,
    m_end: int,
) -> np.ndarray:
    if isinstance(hr_source, DenseHRStream):
        arr = hr_source.slice_array(m_start, m_end)
        valid = arr[np.isfinite(arr) & (arr > 0.0)]
        return valid
    vals = [
        float(hr_source[t])
        for t in range(m_start, m_end)
        if t in hr_source and hr_source[t] is not None and hr_source[t] > 0.0
    ]
    return np.asarray(vals, dtype=np.float64)


def _grav_dg_for_minute(
    grav_source: DenseGravStream | Mapping[int, tuple[float, float, float]],
    m_start: int,
    m_end: int,
) -> np.ndarray:
    """Return 1-second vector differences `||g(t) - g(t-1)||` within `[m_start, m_end)`."""
    if isinstance(grav_source, DenseGravStream):
        arr = grav_source.slice_array(m_start, m_end)
        if arr.shape[0] < 2:
            return np.empty(0, dtype=np.float64)
        valid = np.all(np.isfinite(arr), axis=1)
        pair_ok = valid[1:] & valid[:-1]
        if not np.any(pair_ok):
            return np.empty(0, dtype=np.float64)
        diffs = arr[1:][pair_ok] - arr[:-1][pair_ok]
        return np.linalg.norm(diffs, axis=1).astype(np.float64)

    diffs_list: list[float] = []
    prev_vec: tuple[float, float, float] | None = None
    prev_t: int | None = None
    for t in range(m_start, m_end):
        vec = grav_source.get(t)
        if vec is not None:
            if prev_vec is not None and prev_t == t - 1:
                dx = vec[0] - prev_vec[0]
                dy = vec[1] - prev_vec[1]
                dz = vec[2] - prev_vec[2]
                diffs_list.append(float(np.sqrt(dx * dx + dy * dy + dz * dz)))
            prev_vec = vec
            prev_t = t
        else:
            prev_vec = None
            prev_t = None
    return np.asarray(diffs_list, dtype=np.float64)


def _estimate_bucket_whoop_aux(
    bucket_start: int,
    bucket_end: int,
    hr_source: DenseHRStream | Mapping[int, float],
    grav_source: DenseGravStream | Mapping[int, tuple[float, float, float]],
    sleep_intervals: Sequence[tuple[int, int]],
    workouts: Sequence[WorkoutSpanCategory],
    hrmax: float,
) -> int:
    """Conservatively estimate WHOOP auxiliary steps for one zero-step CoreMotion bucket."""
    if bucket_end <= bucket_start or hrmax <= 0.0:
        return 0
    hr_thresh = FLEX_HR_FRACTION * hrmax
    n_minutes = max(0, (bucket_end - bucket_start) // 60)
    if n_minutes < MIN_CONSECUTIVE_LOCOMOTOR_MIN:
        return 0

    qualifying: list[tuple[bool, float]] = []
    for i in range(n_minutes):
        m_start = bucket_start + i * 60
        m_end = min(bucket_end, m_start + 60)
        if _minute_overlaps_any(m_start, m_end, sleep_intervals):
            qualifying.append((False, 0.0))
            continue
        cat = _minute_workout_category(m_start, m_end, workouts)
        if cat in NON_LOCOMOTOR_WORKOUTS:
            qualifying.append((False, 0.0))
            continue

        hr_vals = _hr_slice_for_minute(hr_source, m_start, m_end)
        if hr_vals.size < 30:
            qualifying.append((False, 0.0))
            continue
        hr_med = float(np.median(hr_vals))
        if hr_med < hr_thresh:
            qualifying.append((False, 0.0))
            continue

        dg_vals = _grav_dg_for_minute(grav_source, m_start, m_end)
        if dg_vals.size < 25:
            qualifying.append((False, 0.0))
            continue
        dg_med = float(np.median(dg_vals))
        if dg_med < MOTION_MEDIAN_DG_THRESHOLD_G:
            qualifying.append((False, 0.0))
            continue

        cadence = (
            CADENCE_STEADY_SPM
            if cat in STEADY_LOCOMOTOR_WORKOUTS
            else CADENCE_INTERMITTENT_SPM
        )
        qualifying.append((True, cadence))

    # Require >= MIN_CONSECUTIVE_LOCOMOTOR_MIN consecutive qualifying minutes.
    total_aux = 0.0
    run_start: int | None = None
    for idx, (ok, _) in enumerate(qualifying + [(False, 0.0)]):
        if ok:
            if run_start is None:
                run_start = idx
        else:
            if run_start is not None:
                run_len = idx - run_start
                if run_len >= MIN_CONSECUTIVE_LOCOMOTOR_MIN:
                    total_aux += sum(qualifying[j][1] for j in range(run_start, idx))
                run_start = None
    return int(round(total_aux))


def compute_daily_hybrid_steps(
    *,
    day_start_ts: int,
    day_end_ts: int,
    pedometer_buckets: Sequence[PedometerBucket],
    hr_source: DenseHRStream | Mapping[int, float],
    grav_source: DenseGravStream | Mapping[int, tuple[float, float, float]],
    sleep_intervals: Sequence[tuple[int, int]],
    workouts: Sequence[WorkoutSpanCategory],
    hrmax: float,
) -> DailyStepsResult:
    """Compute calendar-day hybrid steps from synced CoreMotion buckets + WHOOP fallback.

    Buckets are assigned to the calendar day containing their `start_ts`
    (`day_start_ts <= bucket.start_ts < day_end_ts`).
    """
    day_buckets = sorted(
        (b for b in pedometer_buckets if day_start_ts <= b.start_ts < day_end_ts),
        key=lambda b: b.start_ts,
    )
    if not day_buckets:
        return DailyStepsResult(
            hybrid_steps=None,
            steps_coremotion=0,
            steps_whoop_aux=0,
            distance_m_coremotion=None,
            pedometer_buckets_count=0,
            steps_source_mode="none",
        )

    steps_cm = 0
    steps_aux = 0
    dist_total = 0.0
    has_dist = False

    # Deduplicate by start_ts (keep max steps if multiple sources ever coexist).
    by_start: dict[int, PedometerBucket] = {}
    for b in day_buckets:
        prev = by_start.get(b.start_ts)
        if prev is None or b.steps > prev.steps:
            by_start[b.start_ts] = b

    for b in by_start.values():
        b_steps = max(0, int(b.steps))
        if b.distance_m is not None and np.isfinite(b.distance_m) and b.distance_m >= 0.0:
            dist_total += float(b.distance_m)
            has_dist = True

        if b_steps > 0:
            # Rule 1: Absolute priority to CoreMotion — zero double-counting.
            steps_cm += b_steps
        else:
            # Rule 2: Explicit zero-step bucket -> eligible for conservative WHOOP fallback.
            b_end = min(day_end_ts, max(b.start_ts, b.end_ts))
            steps_aux += _estimate_bucket_whoop_aux(
                bucket_start=b.start_ts,
                bucket_end=b_end,
                hr_source=hr_source,
                grav_source=grav_source,
                sleep_intervals=sleep_intervals,
                workouts=workouts,
                hrmax=hrmax,
            )

    mode = "hybrid" if steps_aux > 0 else "coremotion_only"
    return DailyStepsResult(
        hybrid_steps=steps_cm + steps_aux,
        steps_coremotion=steps_cm,
        steps_whoop_aux=steps_aux,
        distance_m_coremotion=round(dist_total, 1) if has_dist else None,
        pedometer_buckets_count=len(by_start),
        steps_source_mode=mode,
    )
