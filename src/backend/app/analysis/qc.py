"""Quality control helpers: worn detection, BLE gap detection, and RR coverage."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence
import math
import numpy as np

from .streams import DenseGravStream, DenseHRStream


@dataclass(frozen=True)
class EpochQC:
    epoch_start: int
    has_data: bool
    worn: bool
    hr_valid_count: int
    grav_count: int


def compute_rr_coverage_pct(
    rr_count: int,
    hr_bpm_values: Sequence[float | int],
) -> float | None:
    """Compute `rr_coverage_pct = min(100, 100 * N_rr / sum(HR_t / 60))`.

    `hr_bpm_values` are 1 Hz heart-rate samples (bpm) over the same window.
    Returns None when there are no valid HR samples to estimate expected beats.
    """
    valid_hr = [float(v) for v in hr_bpm_values if 30 <= float(v) <= 220]
    if not valid_hr:
        return None
    expected_beats = sum(valid_hr) / 60.0
    if expected_beats <= 0:
        return None
    return min(100.0, 100.0 * (rr_count / expected_beats))


def evaluate_worn_epochs(
    start_ts: int,
    end_ts: int,
    hr_by_sec: Mapping[int, float] | DenseHRStream,
    grav_by_sec: Mapping[int, tuple[float, float, float]] | DenseGravStream,
    epoch_sec: int = 30,
    min_unworn_run_epochs: int = 10,  # 10 * 30s = 5 minutes
) -> list[EpochQC]:
    """Classify each 30s epoch into `has_data` (vs BLE gap `unknown`) and `worn`.

    An epoch is a candidate `unworn` epoch when:
    - Gravity data exists and is nearly stationary (`std(|g|) < 0.005g` and `mean(|Δg|) < 0.003g`), AND
    - HR is absent or outside physiological range `[30, 220] bpm`.
    Only runs lasting >= `min_unworn_run_epochs` (default 5 min) are marked `worn = False`,
    so brief motionless moments with a short PPG dropout are not misclassified as off-wrist.
    """
    if end_ts <= start_ts:
        return []

    raw_epochs: list[tuple[int, bool, bool, int, int]] = []

    if isinstance(hr_by_sec, DenseHRStream) and isinstance(grav_by_sec, DenseGravStream):
        total_sec = end_ts - start_ts
        n_ep = (total_sec + epoch_sec - 1) // epoch_sec
        padded_len = n_ep * epoch_sec

        hr_slice = hr_by_sec.slice_array(start_ts, end_ts)
        grav_slice = grav_by_sec.slice_array(start_ts, end_ts)

        if padded_len > total_sec:
            hr_pad = np.full(padded_len, np.nan, dtype=np.float32)
            hr_pad[:total_sec] = hr_slice
            grav_pad = np.full((padded_len, 3), np.nan, dtype=np.float32)
            grav_pad[:total_sec] = grav_slice
        else:
            hr_pad = hr_slice
            grav_pad = grav_slice

        hr_ep = hr_pad.reshape(n_ep, epoch_sec)
        grav_ep = grav_pad.reshape(n_ep, epoch_sec, 3)

        hr_valid_mask = (~np.isnan(hr_ep)) & (hr_ep >= 30.0) & (hr_ep <= 220.0)
        grav_valid_mask = ~np.isnan(grav_ep[:, :, 0])

        hr_counts = np.sum(hr_valid_mask, axis=1)
        grav_counts = np.sum(grav_valid_mask, axis=1)

        hr_counts_list = hr_counts.tolist()
        grav_counts_list = grav_counts.tolist()

        for idx in range(n_ep):
            ep_start = start_ts + idx * epoch_sec
            hr_cnt = hr_counts_list[idx]
            grav_cnt = grav_counts_list[idx]
            has_data = (hr_cnt > 0) or (grav_cnt > 0)
            if not has_data:
                raw_epochs.append((ep_start, False, True, 0, 0))
                continue

            candidate_unworn = False
            if hr_cnt == 0 and grav_cnt >= 3:
                g_vals = grav_ep[idx][grav_valid_mask[idx]].astype(np.float64)
                mags = np.sqrt(np.sum(g_vals * g_vals, axis=1))
                diffs = np.linalg.norm(np.diff(g_vals, axis=0), axis=1)
                if float(np.std(mags)) < 0.005 and float(np.mean(diffs)) < 0.003:
                    candidate_unworn = True

            raw_epochs.append((ep_start, True, not candidate_unworn, hr_cnt, grav_cnt))
    else:
        for ep_start in range(start_ts, end_ts, epoch_sec):
            ep_end = min(ep_start + epoch_sec, end_ts)
            hr_vals = [
                hr_by_sec[t]
                for t in range(ep_start, ep_end)
                if t in hr_by_sec and 30.0 <= hr_by_sec[t] <= 220.0
            ]
            grav_vals = [grav_by_sec[t] for t in range(ep_start, ep_end) if t in grav_by_sec]
            has_data = bool(hr_vals) or bool(grav_vals)

            if not has_data:
                # BLE gap: unknown (not proven unworn)
                raw_epochs.append((ep_start, False, True, 0, 0))
                continue

            candidate_unworn = False
            if not hr_vals and len(grav_vals) >= 3:
                g_arr = np.array(grav_vals, dtype=np.float64)
                mags = np.sqrt(np.sum(g_arr * g_arr, axis=1))
                diffs = np.linalg.norm(np.diff(g_arr, axis=0), axis=1)
                if float(np.std(mags)) < 0.005 and float(np.mean(diffs)) < 0.003:
                    candidate_unworn = True
            elif not hr_vals and not grav_vals:
                candidate_unworn = False

            raw_epochs.append((ep_start, True, not candidate_unworn, len(hr_vals), len(grav_vals)))

    # Apply minimum consecutive unworn run length (default 5 min).
    # A single isolated BLE micro-gap (`has_data=False`, 30s) between unworn epochs
    # does not reset the run counter, without counting the gap itself as unworn.
    worn_flags = [True] * len(raw_epochs)
    run_indices: list[int] = []
    gap_streak = 0

    def _flush_run() -> None:
        if len(run_indices) >= min_unworn_run_epochs:
            for j in run_indices:
                worn_flags[j] = False
        run_indices.clear()

    for idx, (_, has_data, is_worn_cand, _, _) in enumerate(raw_epochs):
        is_unworn_cand = has_data and not is_worn_cand
        if is_unworn_cand:
            run_indices.append(idx)
            gap_streak = 0
        elif not has_data and run_indices:
            gap_streak += 1
            if gap_streak > 1:
                _flush_run()
                gap_streak = 0
        else:
            _flush_run()
            gap_streak = 0
    _flush_run()

    return [
        EpochQC(
            epoch_start=ep_start,
            has_data=has_data,
            worn=worn_flags[idx],
            hr_valid_count=hr_cnt,
            grav_count=grav_cnt,
        )
        for idx, (ep_start, has_data, _, hr_cnt, grav_cnt) in enumerate(raw_epochs)
    ]
