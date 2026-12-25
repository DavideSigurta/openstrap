"""Sleep Consistency: Sleep Regularity Index (SRI, Phillips 2017) + Social Jetlag + circular SD.

Implements `docs/ALGORITHMS.md` (`sleep_consistency`, `v1.0.0`).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Mapping, Sequence
import math
import numpy as np


@dataclass(frozen=True)
class DailySleepGrid:
    day: date
    epochs: Sequence[int | None]


@dataclass(frozen=True)
class SleepTimingPoint:
    wake_day: date          # Biometric Day (wake date in local time)
    sleep_start_min: float  # Minutes from local midnight [0, 1440)
    sleep_end_min: float    # Minutes from local midnight [0, 1440)
    spt_min: float


@dataclass(frozen=True)
class SleepConsistencyResult:
    sri: float | None
    social_jetlag_min: float | None
    onset_circular_sd_min: float | None
    wake_circular_sd_min: float | None


def circular_mean_minutes(minutes: Sequence[float]) -> float:
    """Circular mean modulo 1440 minutes, returned in [0, 1440)."""
    angles = [2.0 * math.pi * (m % 1440.0) / 1440.0 for m in minutes]
    s = sum(math.sin(a) for a in angles) / len(angles)
    c = sum(math.cos(a) for a in angles) / len(angles)
    mean_angle = math.atan2(s, c) % (2.0 * math.pi)
    return mean_angle * 1440.0 / (2.0 * math.pi)


def circular_sd_minutes(minutes: Sequence[float]) -> float:
    """Population circular standard deviation (`ddof=0`) in minutes modulo 1440."""
    if len(minutes) < 2:
        return 0.0
    angles = [2.0 * math.pi * (m % 1440.0) / 1440.0 for m in minutes]
    s = sum(math.sin(a) for a in angles) / len(angles)
    c = sum(math.cos(a) for a in angles) / len(angles)
    r = min(1.0, max(1e-12, math.hypot(s, c)))
    sd_rad = math.sqrt(-2.0 * math.log(r))
    return sd_rad * 1440.0 / (2.0 * math.pi)


def circular_distance_minutes(a_min: float, b_min: float) -> float:
    """Minimum circular distance between two times-of-day (in minutes, [0, 720])."""
    diff = abs((a_min % 1440.0) - (b_min % 1440.0))
    return min(diff, 1440.0 - diff)


DatedGridInput = (
    Sequence[Sequence[int | None]]
    | Sequence[DailySleepGrid]
    | Sequence[tuple[date, Sequence[int | None]]]
    | Mapping[date, Sequence[int | None]]
)


def _normalize_dated_grids(
    daily_grids: DatedGridInput,
    target_day: date | None = None,
    window_days: int = 14,
) -> list[tuple[date | None, Sequence[int | None]]]:
    """Normalize dated or sequential daily grids into ordered `(day, epochs)` pairs."""
    if isinstance(daily_grids, Mapping):
        items = sorted(daily_grids.items(), key=lambda kv: kv[0])
        if target_day is not None:
            items = [(d, g) for d, g in items if 0 <= (target_day - d).days < window_days]
        return [(d, g) for d, g in items]

    seq = list(daily_grids)
    if not seq:
        return []

    first = seq[0]
    if isinstance(first, DailySleepGrid):
        by_day: dict[date, Sequence[int | None]] = {
            item.day: item.epochs for item in seq if isinstance(item, DailySleepGrid)
        }
        items = sorted(by_day.items(), key=lambda kv: kv[0])
        if target_day is not None:
            items = [(d, g) for d, g in items if 0 <= (target_day - d).days < window_days]
        return [(d, g) for d, g in items]

    if isinstance(first, tuple) and len(first) == 2 and isinstance(first[0], date):
        by_day_t: dict[date, Sequence[int | None]] = {
            d: g for d, g in seq  # type: ignore[misc]
        }
        items = sorted(by_day_t.items(), key=lambda kv: kv[0])
        if target_day is not None:
            items = [(d, g) for d, g in items if 0 <= (target_day - d).days < window_days]
        return [(d, g) for d, g in items]

    # Legacy unnamed sequence: treat as consecutive calendar days
    return [(None, g) for g in seq]  # type: ignore[misc]


def compute_sri(
    daily_grids: DatedGridInput,
    min_consecutive_pairs: int = 4,
    min_pair_coverage_frac: float = 0.80,
    target_day: date | None = None,
) -> float | None:
    """Compute Phillips et al. (2017) Sleep Regularity Index (0–100).

    Each day in `daily_grids` is an equal-length sequence of epochs (`1` = asleep,
    `0` = awake, `None` = unknown/BLE gap). Unknown epochs are excluded from both
    numerator and denominator. When dated grids are provided, ONLY exact consecutive
    calendar day pairs (`(d2 - d1).days == 1`) are compared.
    """
    normalized = _normalize_dated_grids(daily_grids, target_day=target_day)
    if len(normalized) < min_consecutive_pairs + 1:
        return None

    valid_pairs = 0
    matches = 0
    comparisons = 0

    for (day1, d1), (day2, d2) in zip(normalized, normalized[1:]):
        if day1 is not None and day2 is not None and (day2 - day1).days != 1:
            continue
        if len(d1) != len(d2) or len(d1) == 0:
            continue
        pair_comp = 0
        pair_match = 0
        for s1, s2 in zip(d1, d2):
            if s1 is None or s2 is None:
                continue
            pair_comp += 1
            if s1 == s2:
                pair_match += 1
        if pair_comp / len(d1) >= min_pair_coverage_frac:
            valid_pairs += 1
            comparisons += pair_comp
            matches += pair_match

    if valid_pairs < min_consecutive_pairs or comparisons == 0:
        return None

    sri = -100.0 + 200.0 * (matches / comparisons)
    return float(np.clip(sri, 0.0, 100.0))


def compute_sleep_consistency(
    timings: Sequence[SleepTimingPoint],
    daily_grids: DatedGridInput | None = None,
    target_day: date | None = None,
) -> SleepConsistencyResult:
    """Compute SRI (primary), Social Jetlag (Sat–Sun vs Mon–Fri wake days), and circular SDs."""
    sri = compute_sri(daily_grids, target_day=target_day) if daily_grids is not None else None

    if len(timings) < 2:
        return SleepConsistencyResult(sri, None, None, None)

    ordered = sorted(timings, key=lambda p: p.wake_day)
    anchor_day = target_day if target_day is not None else ordered[-1].wake_day

    recent_7 = [p for p in ordered if 0 <= (anchor_day - p.wake_day).days < 7]
    onset_sd = circular_sd_minutes([p.sleep_start_min for p in recent_7]) if len(recent_7) >= 4 else None
    wake_sd = circular_sd_minutes([p.sleep_end_min for p in recent_7]) if len(recent_7) >= 4 else None

    # Social Jetlag over last 14 calendar days: Sat/Sun wake days (= Fri/Sat nights) vs Mon-Fri
    recent_14 = [p for p in ordered if 0 <= (anchor_day - p.wake_day).days < 14]
    weekend_ms: list[float] = []
    weekday_ms: list[float] = []
    for p in recent_14:
        mid_sleep = (p.sleep_start_min + p.spt_min / 2.0) % 1440.0
        if p.wake_day.weekday() in (5, 6):  # Saturday, Sunday
            weekend_ms.append(mid_sleep)
        else:
            weekday_ms.append(mid_sleep)

    sjl: float | None = None
    if len(weekday_ms) >= 2 and len(weekend_ms) >= 1:
        ms_wknd = circular_mean_minutes(weekend_ms)
        ms_wkdy = circular_mean_minutes(weekday_ms)
        sjl = circular_distance_minutes(ms_wknd, ms_wkdy)

    return SleepConsistencyResult(
        sri=sri,
        social_jetlag_min=sjl,
        onset_circular_sd_min=onset_sd,
        wake_circular_sd_min=wake_sd,
    )
