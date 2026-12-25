"""Zero-leakage personal baselines (EWMA + rolling MAD + ±3σ Winsorization).

Implements `docs/ALGORITHMS.md` (`baselines`, `v1.0.0`):
- Operates on `ln(RMSSD)` for HRV (Plews et al., 2013), `rhr`, and `efficiency_spt`.
- Bias-free initialization: simple mean for first `n <= 14` valid nights, then EWMA
  with half-life `H = 14` valid nights (`alpha = 1 - 2**(-1/14)`).
- Rolling MAD over last 28..60 valid nights up to `t-1` (strictly zero data leakage).
- Winsorizes incoming updates at `±3σ` before updating EWMA.
- Marks `stale = True` when calendar gap since last valid night exceeds 10 days.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Sequence
import math
import numpy as np


SIGMA_FLOORS: dict[str, float] = {
    "ln_rmssd": 0.08,
    "rhr": 1.5,
    "efficiency_spt": 3.0,
    "resp_rate": 0.5,
    "skin_temp": 8.0,
}


@dataclass(frozen=True)
class DailyMetricPoint:
    day: date
    value: float | None


@dataclass(frozen=True)
class BaselineSnapshot:
    day: date
    metric_id: str
    ewma_mean: float | None
    mad_sigma: float | None
    valid_nights: int
    days_since_last: int | None
    confidence: str  # "calibrating" | "low" | "trusted"
    stale: bool
    z_score: float | None


def _robust_mad_sigma(values: Sequence[float], floor: float) -> float:
    if len(values) < 2:
        return floor
    arr = np.asarray(values, dtype=np.float64)
    med = float(np.median(arr))
    mad = float(np.median(np.abs(arr - med)))
    return max(floor, 1.4826 * mad)


class BaselineTracker:
    """Stateful zero-leakage EWMA + rolling MAD tracker (single source of truth)."""

    def __init__(
        self,
        metric_id: str,
        half_life_nights: float = 14.0,
        mad_window_max: int = 60,
        winsor_sigma: float = 3.0,
        stale_after_days: int = 10,
    ) -> None:
        self.metric_id = metric_id
        self.floor = SIGMA_FLOORS.get(metric_id, 1.0)
        self.alpha = 1.0 - math.pow(2.0, -1.0 / half_life_nights)
        self.mad_window_max = int(mad_window_max)
        self.winsor_sigma = float(winsor_sigma)
        self.stale_after_days = int(stale_after_days)
        self.valid_history: list[float] = []
        self.ewma_mean: float | None = None
        self.last_valid_day: date | None = None

    def prior_ewma_mean(self) -> float | None:
        """Return prior EWMA baseline once calibrated (`>= 4` valid nights), else `None`."""
        if len(self.valid_history) < 4:
            return None
        return self.ewma_mean

    def score(self, day: date, value: float | None) -> BaselineSnapshot:
        """Score `day` strictly against prior state (`< day`), without mutating state."""
        n_prior = len(self.valid_history)
        days_since = (day - self.last_valid_day).days if self.last_valid_day is not None else None
        is_stale = (days_since is not None) and (days_since > self.stale_after_days)

        if n_prior < 4:
            confidence = "calibrating"
            prior_mean = None
            prior_sigma = None
            z_score = None
        else:
            confidence = "low" if n_prior < 14 else "trusted"
            prior_mean = self.ewma_mean
            mad_slice = self.valid_history[-self.mad_window_max :]
            prior_sigma = _robust_mad_sigma(mad_slice, floor=self.floor)
            if value is not None and math.isfinite(value) and prior_mean is not None:
                z_score = (float(value) - prior_mean) / prior_sigma
            else:
                z_score = None

        return BaselineSnapshot(
            day=day,
            metric_id=self.metric_id,
            ewma_mean=prior_mean,
            mad_sigma=prior_sigma,
            valid_nights=n_prior,
            days_since_last=days_since,
            confidence=confidence,
            stale=is_stale,
            z_score=z_score,
        )

    def update(self, day: date, value: float | None) -> None:
        """Incorporate `day`'s value AFTER scoring (zero data leakage)."""
        if value is None or not math.isfinite(value):
            return
        n_prior = len(self.valid_history)
        val_for_update = float(value)
        if n_prior >= 4 and self.ewma_mean is not None:
            cur_sigma = _robust_mad_sigma(
                self.valid_history[-self.mad_window_max :], floor=self.floor
            )
            lo = self.ewma_mean - self.winsor_sigma * cur_sigma
            hi = self.ewma_mean + self.winsor_sigma * cur_sigma
            val_for_update = float(np.clip(val_for_update, lo, hi))

        self.valid_history.append(val_for_update)
        n_now = len(self.valid_history)
        if n_now <= 14:
            # Bias-free initialization: simple mean during the first 14 valid nights
            self.ewma_mean = float(np.mean(self.valid_history))
        else:
            assert self.ewma_mean is not None
            self.ewma_mean = self.alpha * val_for_update + (1.0 - self.alpha) * self.ewma_mean
        self.last_valid_day = day


def compute_baseline_series(
    metric_id: str,
    points: Sequence[DailyMetricPoint],
    half_life_nights: float = 14.0,
    mad_window_max: int = 60,
    winsor_sigma: float = 3.0,
    stale_after_days: int = 10,
) -> list[BaselineSnapshot]:
    """Compute zero-leakage daily baseline snapshots for a chronologically ordered series.

    Day `t` is always scored against the baseline state from `t-1` (before incorporating `x_t`).
    """
    ordered = sorted(points, key=lambda p: p.day)
    tracker = BaselineTracker(
        metric_id=metric_id,
        half_life_nights=half_life_nights,
        mad_window_max=mad_window_max,
        winsor_sigma=winsor_sigma,
        stale_after_days=stale_after_days,
    )
    snapshots: list[BaselineSnapshot] = []
    for pt in ordered:
        snapshots.append(tracker.score(pt.day, pt.value))
        tracker.update(pt.day, pt.value)
    return snapshots
