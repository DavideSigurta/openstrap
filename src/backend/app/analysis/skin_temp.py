"""Nocturnal skin temperature robust raw ADC summary (`v1.1.0-rc1`).

Implements `docs/ALGORITHMS.md` (`skin_temp`, Wave B Block B1):
- Excludes the first 30 minutes (1800 s) after main sleep onset.
- Keeps worn epochs with `raw > 0`.
- Requires at least 3600 valid samples (60 minutes), otherwise `None`.
- Returns the night median plus p75 and IQR for relative-baseline scoring.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence
import numpy as np


@dataclass(frozen=True)
class SkinTempNightResult:
    raw_median: float | None
    raw_p75: float | None
    raw_iqr: float | None
    valid_samples: int


def compute_nocturnal_skin_temp(
    ts_arr: Sequence[int] | np.ndarray,
    raw_arr: Sequence[float] | np.ndarray,
    sleep_start: int,
    sleep_end: int,
    worn_mask: Sequence[bool] | np.ndarray | None = None,
    *,
    transient_exclusion_sec: int = 1800,
    min_valid_samples: int = 3600,
) -> SkinTempNightResult:
    """Compute nocturnal raw skin-temperature median/p75/IQR after transient exclusion."""
    if sleep_end <= sleep_start:
        return SkinTempNightResult(None, None, None, 0)

    ts = np.asarray(ts_arr, dtype=np.int64)
    raw = np.asarray(raw_arr, dtype=np.float64)
    if ts.shape[0] == 0 or raw.shape[0] == 0:
        return SkinTempNightResult(None, None, None, 0)

    n = min(int(ts.shape[0]), int(raw.shape[0]))
    ts = ts[:n]
    raw = raw[:n]
    if worn_mask is not None:
        worn = np.asarray(worn_mask, dtype=bool)
        worn_n = min(n, int(worn.shape[0]))
        worn_sel = np.zeros(n, dtype=bool)
        worn_sel[:worn_n] = worn[:worn_n]
    else:
        worn_sel = np.ones(n, dtype=bool)

    in_window = (ts >= sleep_start + transient_exclusion_sec) & (ts <= sleep_end)
    valid = in_window & worn_sel & np.isfinite(raw) & (raw > 0.0)
    values = raw[valid]
    valid_samples = int(values.shape[0])
    if valid_samples < min_valid_samples:
        return SkinTempNightResult(None, None, None, valid_samples)

    p25, median, p75 = np.percentile(values, [25.0, 50.0, 75.0])
    return SkinTempNightResult(
        raw_median=float(median),
        raw_p75=float(p75),
        raw_iqr=float(p75 - p25),
        valid_samples=valid_samples,
    )
