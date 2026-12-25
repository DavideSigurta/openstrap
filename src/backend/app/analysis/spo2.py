"""Nocturnal SpO2 burst summarization (observational, `v1.1.0-rc1`).

Implements `docs/ALGORITHMS.md` (`spo2`, Wave B Block B1):
- Splits samples in the main sleep SPT into bursts separated by gaps > 60 s.
- Keeps only physiological values `85 <= raw_spo2_u86 <= 100`.
- A burst is valid when it has >= 5 physiological readings; its estimate is the
  median of those readings.
- Requires >= 5 valid bursts; nightly SpO2 is the median of burst medians, plus
  the 10th percentile of burst medians.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence
import numpy as np


@dataclass(frozen=True)
class SpO2NightResult:
    spo2_pct: float | None
    p10_pct: float | None
    valid_bursts: int
    total_bursts: int
    status: str = "observational_unvalidated"


def compute_nocturnal_spo2(
    ts_arr: Sequence[int] | np.ndarray,
    u86_arr: Sequence[int] | np.ndarray,
    sleep_start: int,
    sleep_end: int,
    *,
    burst_gap_sec: int = 60,
    min_burst_samples: int = 5,
    min_valid_bursts: int = 5,
) -> SpO2NightResult:
    """Compute nocturnal SpO2 median across valid spot-check bursts."""
    if sleep_end <= sleep_start:
        return SpO2NightResult(None, None, 0, 0)

    ts = np.asarray(ts_arr, dtype=np.int64)
    vals = np.asarray(u86_arr, dtype=np.float64)
    n = min(int(ts.shape[0]), int(vals.shape[0]))
    if n == 0:
        return SpO2NightResult(None, None, 0, 0)
    ts = ts[:n]
    vals = vals[:n]

    in_window = (ts >= sleep_start) & (ts <= sleep_end)
    ts = ts[in_window]
    vals = vals[in_window]
    if ts.shape[0] == 0:
        return SpO2NightResult(None, None, 0, 0)

    order = np.argsort(ts, kind="stable")
    ts = ts[order]
    vals = vals[order]

    # Segment bursts: a gap strictly greater than `burst_gap_sec` starts a new burst.
    split_indices = np.flatnonzero(np.diff(ts) > burst_gap_sec) + 1
    starts = np.concatenate(([0], split_indices))
    ends = np.concatenate((split_indices, [ts.shape[0]]))
    total_bursts = int(starts.shape[0])

    burst_medians: list[float] = []
    for b_start, b_end in zip(starts.tolist(), ends.tolist()):
        b_vals = vals[b_start:b_end]
        phys = b_vals[np.isfinite(b_vals) & (b_vals >= 85.0) & (b_vals <= 100.0)]
        if phys.shape[0] < min_burst_samples:
            continue
        burst_medians.append(float(np.median(phys)))

    valid_bursts = len(burst_medians)
    if valid_bursts < min_valid_bursts:
        return SpO2NightResult(None, None, valid_bursts, total_bursts)

    arr = np.asarray(burst_medians, dtype=np.float64)
    return SpO2NightResult(
        spo2_pct=float(np.median(arr)),
        p10_pct=float(np.percentile(arr, 10.0)),
        valid_bursts=valid_bursts,
        total_bursts=total_bursts,
    )
