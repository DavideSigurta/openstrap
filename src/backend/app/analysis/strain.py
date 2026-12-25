"""Cardiovascular Strain (0–21), Edwards %HRmax TRIMP, and upward-only HRmax (`v1.0.0`).

Implements `docs/ALGORITHMS.md` (`strain`, `v1.0.0`):
- `HRmax` starts from `hrmax_override` or Tanaka (`208 - 0.7 * age`) and updates UPWARD ONLY
  using `robust_peak_hr` (30s rolling median peak during workout) confirmed in >= 2 sessions.
- Edwards (1993) 5-zone TRIMP using `%HRmax` (50/60/70/80/90%).
- UX 0–21 mapping: `clip(21 * ln(1 + TRIMP/10) / ln(1 + T_ref/10), 0, 21)` with `T_ref = 600`.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Sequence
import math
import numpy as np


@dataclass(frozen=True)
class StrainResult:
    strain: float | None
    trimp: float
    hrmax_used: float
    hrmax_source: str  # "override" | "observed_upward" | "tanaka" | "default"
    zone_minutes: dict[int, float]


def tanaka_hrmax(birth_date: date, on_day: date) -> float:
    age_years = (on_day - birth_date).days / 365.2425
    return float(208.0 - 0.7 * max(10.0, min(100.0, age_years)))


def resolve_hrmax(
    hrmax_override: float | None = None,
    birth_date: date | None = None,
    on_day: date | None = None,
    confirmed_workout_peaks: Sequence[float] = (),
    default_hrmax: float = 190.0,
) -> tuple[float, str]:
    """Resolve effective HRmax using upward-only confirmation across >= 2 distinct workouts.

    A robust 30s-median peak only raises HRmax when at least 2 distinct sessions reach
    that level (i.e., the 2nd highest confirmed workout peak exceeds the base HRmax).
    """
    if hrmax_override is not None and 120.0 <= hrmax_override <= 230.0:
        base_hr = float(hrmax_override)
        source = "override"
    elif birth_date is not None and on_day is not None:
        base_hr = tanaka_hrmax(birth_date, on_day)
        source = "tanaka"
    else:
        base_hr = default_hrmax
        source = "default"

    valid_peaks = sorted([float(p) for p in confirmed_workout_peaks if 120.0 <= float(p) <= 230.0], reverse=True)
    if len(valid_peaks) >= 2:
        # 2nd highest peak is by definition confirmed in >= 2 distinct sessions
        confirmed_peak = valid_peaks[1]
        if confirmed_peak > base_hr:
            return confirmed_peak, "observed_upward"

    return base_hr, source


def edwards_zone(hr_bpm: float, hrmax: float) -> int:
    """Edwards (1993) %HRmax zone: 0 (<50%), 1 (50-60%), 2 (60-70%), 3 (70-80%), 4 (80-90%), 5 (>=90%)."""
    if hrmax <= 0:
        return 0
    pct = hr_bpm / hrmax
    if pct >= 0.90:
        return 5
    if pct >= 0.80:
        return 4
    if pct >= 0.70:
        return 3
    if pct >= 0.60:
        return 2
    if pct >= 0.50:
        return 1
    return 0


def trimp_to_strain(trimp: float, t_ref: float = 600.0) -> float:
    """Map Edwards TRIMP to a 0–21 logarithmic strain scale (`21 * ln(1 + TRIMP/10) / ln(1 + T_ref/10)`)."""
    if trimp <= 0 or t_ref <= 0:
        return 0.0
    val = 21.0 * math.log(1.0 + trimp / 10.0) / math.log(1.0 + t_ref / 10.0)
    return float(np.clip(val, 0.0, 21.0))


def compute_edwards_trimp(
    hr_bpm_1hz: Sequence[float] | np.ndarray,
    hrmax: float,
    hrmax_source: str = "override",
    t_ref: float = 600.0,
) -> StrainResult:
    """Compute Edwards TRIMP and 0–21 Strain from 1 Hz HR samples (assumed worn)."""
    zone_sec: dict[int, int] = {0: 0, 1: 0, 2: 0, 3: 0, 4: 0, 5: 0}
    if isinstance(hr_bpm_1hz, np.ndarray):
        arr = hr_bpm_1hz
        if arr.size > 0:
            valid = (~np.isnan(arr)) & (arr >= 30.0) & (arr <= 230.0)
            if bool(np.any(valid)):
                vals = arr[valid].astype(np.float64, copy=False)
                if hrmax <= 0.0:
                    zone_sec[0] = int(vals.size)
                else:
                    pct = vals / float(hrmax)
                    z5 = pct >= 0.90
                    z4 = (~z5) & (pct >= 0.80)
                    z3 = (~z5) & (~z4) & (pct >= 0.70)
                    z2 = (~z5) & (~z4) & (~z3) & (pct >= 0.60)
                    z1 = (~z5) & (~z4) & (~z3) & (~z2) & (pct >= 0.50)
                    zone_sec[5] = int(np.sum(z5))
                    zone_sec[4] = int(np.sum(z4))
                    zone_sec[3] = int(np.sum(z3))
                    zone_sec[2] = int(np.sum(z2))
                    zone_sec[1] = int(np.sum(z1))
                    zone_sec[0] = int(vals.size) - (
                        zone_sec[1] + zone_sec[2] + zone_sec[3] + zone_sec[4] + zone_sec[5]
                    )
    else:
        for hr in hr_bpm_1hz:
            if 30.0 <= hr <= 230.0:
                z = edwards_zone(hr, hrmax)
                zone_sec[z] += 1

    zone_min = {z: sec / 60.0 for z, sec in zone_sec.items()}
    trimp = sum(z * zone_min[z] for z in range(1, 6))
    strain = trimp_to_strain(trimp, t_ref=t_ref)
    return StrainResult(
        strain=strain,
        trimp=float(trimp),
        hrmax_used=hrmax,
        hrmax_source=hrmax_source,
        zone_minutes=zone_min,
    )
