"""Wave A + Wave B pipeline orchestrator (`v1.1.0-rc1`): single-day, multi-day, and streamed computation."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

import numpy as np

from . import FORMULA_VERSION
from .baselines import BaselineSnapshot, BaselineTracker, DailyMetricPoint, compute_baseline_series
from .calories import (
    DailyCaloriesResult,
    WorkoutCaloriesResult,
    compute_daily_calories,
    compute_workout_calories,
)
from .consistency import (
    DailySleepGrid,
    SleepConsistencyResult,
    SleepTimingPoint,
    compute_sleep_consistency,
)
from .hrv import HRVResult, RRSample, compute_nocturnal_hrv
from .qc import EpochQC, evaluate_worn_epochs
from .recovery import RecoveryResult, compute_recovery
from .resp_rate import RespRateResult, compute_nocturnal_resp_rate
from .rhr import RHRResult, compute_nocturnal_rhr, compute_session_rhr_p10
from .skin_temp import SkinTempNightResult, compute_nocturnal_skin_temp
from .sleep import (
    DEFAULT_MAIN_SLEEP_MIN_SEC,
    SleepCandidateExtraction,
    SleepSessionResult,
    detect_sleep_sessions,
    extract_sleep_candidates,
    stage_sleep_block,
)
from .strain import StrainResult, compute_edwards_trimp, resolve_hrmax
from .spo2 import SpO2NightResult, compute_nocturnal_spo2
from .steps import (
    DailyStepsResult,
    PedometerBucket,
    WorkoutSpanCategory,
    compute_daily_hybrid_steps,
)
from .streams import (
    CompactRRStream,
    DenseGravStream,
    DenseHRStream,
    RawChunkLoader,
    SlidingRawBuffer,
    encode_sri_grid_rle,
)
from .workouts import (
    WorkoutMetricsResult,
    compute_daily_hybrid_load_from_streams,
    compute_robust_peak_hr,
    compute_workout_metrics,
)


@dataclass(frozen=True)
class ManualWorkoutInput:
    workout_id: str
    start_ts: int
    end_ts: int
    srpe: int | None = None
    recovery_protocol: str = "unknown"
    active_duration_s: int | None = None
    tz_offset_min: int | None = None
    category: str = "other"


@dataclass(frozen=True)
class UserProfileSnapshot:
    effective_from: int | datetime
    height_cm: float | None = None
    weight_kg: float | None = None
    birth_date: date | None = None
    sex: str | None = None
    hrmax_override: float | None = None
    sleep_target_min: int = 450


@dataclass(frozen=True)
class TimeZoneSpan:
    start_ts: int
    end_ts: int
    tz_offset_min: int


@dataclass(frozen=True)
class AnalysisParams:
    """Tunable Wave A algorithm parameters (defaults match production v1.0.0)."""

    half_life_nights: float = 14.0
    winsor_sigma: float = 3.0
    t_ref: float = 600.0
    srpe_scale_c: float = 1.0 / 3.0
    recovery_weight_hrv: float = 0.55
    recovery_weight_rhr: float = 0.20
    recovery_weight_sleep: float = 0.25
    hdcza_p10_multiplier: float = 15.0
    hdcza_threshold_deg: float | None = None


@dataclass(frozen=True)
class PriorDerivedContext:
    """Lightweight pre-computed historical context (`< eval_start_day`) for O(1-chunk) incremental recompute."""

    hrv_points: list[DailyMetricPoint]
    rhr_points: list[DailyMetricPoint]
    eff_points: list[DailyMetricPoint]
    daily_grids: dict[date, list[int | None]]
    sleep_timings: list[SleepTimingPoint]
    hdcza_thresholds: dict[date, float]
    workout_peaks: dict[str, float | None]
    resp_rate_points: list[DailyMetricPoint] = field(default_factory=list)
    skin_temp_points: list[DailyMetricPoint] = field(default_factory=list)
    resp_rate_bpm: float | None = None
    skin_temp_raw_night: float | None = None


@dataclass(frozen=True)
class DailyComputationOutput:
    biometric_day: date
    formula_version: str
    tz_offset_min: int
    provisional: bool
    calibrating: bool
    confidence: str  # "calibrating" | "low" | "trusted"
    baseline_stale: bool
    worn_pct: float | None
    recovery_score: float | None
    recovery_band: str | None
    hrv_rmssd_ms: float | None
    ln_rmssd: float | None
    rhr_bpm: float | None
    sleep_target_min: float
    sleep_performance_pct: float | None
    day_strain: float
    trimp_day: float
    hybrid_load: float
    srpe_load_au: float
    hrmax_used: float
    total_sleep_min: float | None
    spt_min: float | None
    waso_min: float | None
    sleep_efficiency_pct: float | None
    rem_min: float | None
    deep_min: float | None
    light_min: float | None
    naps_count: int
    nap_sleep_min: float
    sri: float | None
    social_jetlag_min: float | None
    rr_coverage_pct: float | None
    sleep_coverage_pct: float | None
    main_sleep: SleepSessionResult | None
    naps: list[SleepSessionResult]
    sleep_sessions: list[SleepSessionResult]
    rhr: RHRResult | None
    hrv: HRVResult | None
    recovery: RecoveryResult
    strain: StrainResult
    consistency: SleepConsistencyResult | None
    workout_results: dict[str, WorkoutMetricsResult]
    baselines: dict[str, BaselineSnapshot]
    metadata: dict[str, Any]
    resp_rate_bpm: float | None = None
    skin_temp_dev_z: float | None = None
    calories_kcal: float | None = None
    spo2_pct: float | None = None
    hybrid_steps: int | None = None

    @property
    def day(self) -> date:
        return self.biometric_day


@dataclass(frozen=True)
class RecomputeRangeResult:
    start_day: date
    end_day: date
    formula_version: str
    days: list[DailyComputationOutput]
    by_day: dict[date, DailyComputationOutput]
    sleep_sessions_by_day: dict[date, list[SleepSessionResult]]
    workout_results: dict[str, WorkoutMetricsResult]
    baselines_by_day: dict[date, dict[str, BaselineSnapshot]]


def _to_epoch_sec(val: int | datetime) -> int:
    if isinstance(val, datetime):
        dt = val if val.tzinfo is not None else val.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    return int(val)


def _zoneinfo_offset_min(ts: int, tz: ZoneInfo) -> int:
    offset = datetime.fromtimestamp(ts, tz=tz).utcoffset()
    return int(round((offset.total_seconds() if offset else 0.0) / 60.0))


def _resolve_tz_offset_min(
    ts: int,
    tz_spans: Sequence[TimeZoneSpan],
    workouts: Sequence[ManualWorkoutInput],
    fallback_tz: ZoneInfo,
) -> int:
    containing = [s for s in tz_spans if s.start_ts <= ts <= s.end_ts]
    if containing:
        best = max(containing, key=lambda s: s.start_ts)
        return best.tz_offset_min

    wk_containing = [
        w for w in workouts if w.tz_offset_min is not None and w.start_ts <= ts <= w.end_ts
    ]
    if wk_containing:
        best_w = max(wk_containing, key=lambda w: w.start_ts)
        assert best_w.tz_offset_min is not None
        return best_w.tz_offset_min

    # Nearest span or workout within +-24h before falling back to ZoneInfo
    nearby: list[tuple[int, int]] = []
    for s in tz_spans:
        dist = 0 if s.start_ts <= ts <= s.end_ts else min(abs(ts - s.start_ts), abs(ts - s.end_ts))
        if dist <= 86400:
            nearby.append((dist, s.tz_offset_min))
    for w in workouts:
        if w.tz_offset_min is not None:
            dist = 0 if w.start_ts <= ts <= w.end_ts else min(abs(ts - w.start_ts), abs(ts - w.end_ts))
            if dist <= 86400:
                nearby.append((dist, w.tz_offset_min))
    if nearby:
        nearby.sort(key=lambda item: item[0])
        return nearby[0][1]

    return _zoneinfo_offset_min(ts, fallback_tz)


def _resolve_day_tz_offset_min(
    day: date,
    tz_spans: Sequence[TimeZoneSpan],
    workouts: Sequence[ManualWorkoutInput],
    fallback_tz: ZoneInfo,
) -> int:
    midday_approx = int(datetime.combine(day, time(12, 0), tzinfo=fallback_tz).timestamp())
    return _resolve_tz_offset_min(midday_approx, tz_spans, workouts, fallback_tz)


def _local_dt(ts: int, tz_offset_min: int) -> datetime:
    return datetime.fromtimestamp(ts, tz=timezone(timedelta(minutes=tz_offset_min)))


def _local_wall_ts(day: date, hour: int, minute: int, tz_offset_min: int) -> int:
    tz = timezone(timedelta(minutes=tz_offset_min))
    return int(datetime.combine(day, time(hour, minute), tzinfo=tz).timestamp())


def _resolve_profile_for_day(
    day: date,
    day_cutoff_ts: int,
    profiles: Sequence[tuple[int, UserProfileSnapshot]],
) -> UserProfileSnapshot:
    eligible = [p for eff_ts, p in profiles if eff_ts <= day_cutoff_ts]
    if eligible:
        return eligible[-1]
    if profiles:
        # If all profile entries have effective_from after this historical day, use defaults
        return UserProfileSnapshot(effective_from=0)
    return UserProfileSnapshot(effective_from=0)


def _compute_daily_confidence(
    calibrating: bool,
    recovery_score: float | None,
    hrv_res: HRVResult | None,
    baseline_hrv: BaselineSnapshot | None,
    baseline_stale: bool,
    main_sleep: SleepSessionResult | None,
) -> str:
    """Resolve daily confidence using the docs/ALGORITHMS.md vocabulary.

    - "calibrating": < 4 valid baseline nights (`calibrating == True`)
    - "low": 4-13 valid nights, or degraded/stale/missing recovery or HRV, or < 80% sleep coverage
    - "trusted": >= 14 valid nights with reliable HRV/recovery, fresh baseline, and >= 80% coverage
    """
    if calibrating:
        return "calibrating"
    if (
        recovery_score is None
        or hrv_res is None
        or hrv_res.ln_rmssd is None
        or baseline_hrv is None
        or baseline_hrv.confidence != "trusted"
        or baseline_stale
        or (main_sleep is not None and main_sleep.coverage_pct < 80.0)
    ):
        return "low"
    return "trusted"


def _resolve_day_main_and_naps(
    day_sess: Sequence[SleepSessionResult],
    main_sleep_min_sec: int = 10800,
) -> tuple[list[SleepSessionResult], SleepSessionResult | None, list[SleepSessionResult]]:
    """Classify one Biometric Day's trimmed sessions into main sleep (longest >= 180 min) vs naps."""
    if not day_sess:
        return [], None, []

    day_sess_sorted = sorted(day_sess, key=lambda s: s.start_ts)
    main_idx: int | None = None
    best_dur = 0
    for idx, s in enumerate(day_sess_sorted):
        dur = s.end_ts - s.start_ts
        if dur >= main_sleep_min_sec and dur > best_dur:
            best_dur = dur
            main_idx = idx

    final_day_sess: list[SleepSessionResult] = []
    naps_list: list[SleepSessionResult] = []
    main_obj: SleepSessionResult | None = None
    for idx, s in enumerate(day_sess_sorted):
        is_nap = idx != main_idx
        updated = replace(s, is_nap=is_nap)
        final_day_sess.append(updated)
        if is_nap:
            naps_list.append(updated)
        else:
            main_obj = updated
    return final_day_sess, main_obj, naps_list


def _stage_candidates_for_day(
    target_day: date,
    extracted: SleepCandidateExtraction,
    cands_by_day: Mapping[date, list[tuple[tuple[int, int], float]]],
    worn_hr: Mapping[int, float] | DenseHRStream,
    rhr_baseline: float | None,
    tz_resolver: Any,
    epoch_sec: int = 30,
    rr_stream: CompactRRStream | Sequence[RRSample] | None = None,
) -> tuple[list[SleepSessionResult], SleepSessionResult | None, list[SleepSessionResult]]:
    """Stage candidate blocks for `target_day` using zero-leakage `rhr_baseline` (`< target_day`)."""
    day_cands = cands_by_day.get(target_day)
    if not day_cands:
        return [], None, []

    staged_for_day: list[SleepSessionResult] = []
    main_sleep_rhr_fallback: float | None = None
    if rhr_baseline is None:
        main_candidate: tuple[int, int] | None = None
        best_dur = 0
        for (b_s, b_e), _thresh in day_cands:
            ep_slice = extracted.qc_epochs[b_s:b_e]
            c_start = int(ep_slice[0].epoch_start)
            c_end = int(ep_slice[-1].epoch_start) + epoch_sec
            dur = c_end - c_start
            if dur >= DEFAULT_MAIN_SLEEP_MIN_SEC and dur > best_dur:
                best_dur = dur
                main_candidate = (c_start, c_end)
        if main_candidate is not None:
            main_sleep_rhr_fallback = compute_session_rhr_p10(
                worn_hr, main_candidate[0], main_candidate[1]
            )

    for (b_s, b_e), thresh in day_cands:
        ep_slice = extracted.qc_epochs[b_s:b_e]
        ch_slice = extracted.epoch_delta_30s[b_s:b_e]
        block_start_ts = int(ep_slice[0].epoch_start)
        block_end_ts = int(ep_slice[-1].epoch_start) + epoch_sec
        effective_rhr_ref = rhr_baseline
        if (
            effective_rhr_ref is None
            and (block_end_ts - block_start_ts) < DEFAULT_MAIN_SLEEP_MIN_SEC
        ):
            effective_rhr_ref = main_sleep_rhr_fallback
        sess = stage_sleep_block(
            ep_slice,
            ch_slice,
            hr_by_sec=worn_hr,
            rhr_ref=effective_rhr_ref,
            epoch_sec=epoch_sec,
            still_threshold=thresh,
            main_sleep_min_sec=DEFAULT_MAIN_SLEEP_MIN_SEC,
            rr_stream=rr_stream,
        )
        if sess is None:
            continue
        wake_tz = tz_resolver(sess.end_ts - 1)
        wake_day = _local_dt(sess.end_ts - 1, wake_tz).date()
        if wake_day == target_day:
            staged_for_day.append(sess)

    return _resolve_day_main_and_naps(staged_for_day)


def _group_candidates_by_wake_day(
    extracted: SleepCandidateExtraction,
    tz_resolver: Any,
    epoch_sec: int = 30,
) -> dict[date, list[tuple[tuple[int, int], float]]]:
    grouped: dict[date, list[tuple[tuple[int, int], float]]] = {}
    for (b_s, b_e), thresh in zip(extracted.merged_blocks, extracted.block_thresholds):
        block_end_ts = extracted.qc_epochs[b_e - 1].epoch_start + epoch_sec
        w_tz = tz_resolver(block_end_ts - 1)
        w_day = _local_dt(block_end_ts - 1, w_tz).date()
        grouped.setdefault(w_day, []).append(((b_s, b_e), thresh))
    return grouped


def _build_day_sri_grid(
    day: date,
    tz_off: int,
    sessions_for_grid: Sequence[SleepSessionResult],
    qc_epochs: Sequence[EpochQC],
    qc_base_ts: int,
    epoch_sec: int = 30,
) -> list[int | None]:
    """Build 24h local 30s binary sleep/wake/unknown grid (`2880` slots) for SRI."""
    day_00 = _local_wall_ts(day, 0, 0, tz_off)
    day_24 = day_00 + 86400
    sleep_stage_map: dict[int, str] = {}
    for sess in sessions_for_grid:
        if sess.end_ts <= day_00 or sess.start_ts >= day_24:
            continue
        for ep in sess.stages:
            if day_00 <= ep.ts < day_24:
                sleep_stage_map[ep.ts] = ep.stage

    n_qc = len(qc_epochs)
    grid: list[int | None] = []
    for slot_idx in range(2880):  # 24h at 30s resolution
        t_slot = day_00 + slot_idx * epoch_sec
        if t_slot in sleep_stage_map:
            st = sleep_stage_map[t_slot]
            if st in {"light", "deep", "rem"}:
                grid.append(1)
            elif st == "wake":
                grid.append(0)
            else:
                grid.append(None)
        elif n_qc > 0:
            q_idx = (t_slot - qc_base_ts) // epoch_sec
            if 0 <= q_idx < n_qc and qc_epochs[q_idx].epoch_start == t_slot:
                q = qc_epochs[q_idx]
                grid.append(0 if (q.has_data and q.worn) else None)
            else:
                grid.append(None)
        else:
            grid.append(None)
    return grid


def _make_sleep_timing_point(day: date, ms: SleepSessionResult, tz_off: int) -> SleepTimingPoint:
    st_dt = _local_dt(ms.start_ts, tz_off)
    en_dt = _local_dt(ms.end_ts, tz_off)
    start_min = st_dt.hour * 60.0 + st_dt.minute + st_dt.second / 60.0
    end_min = en_dt.hour * 60.0 + en_dt.minute + en_dt.second / 60.0
    return SleepTimingPoint(
        wake_day=day,
        sleep_start_min=start_min,
        sleep_end_min=end_min,
        spt_min=ms.spt_min,
    )


def _age_years_for_day(birth_date: date | None, day: date) -> float | None:
    if birth_date is None:
        return None
    return float((day - birth_date).days / 365.2425)


def _worn_mask_for_timestamps(
    ts_arr: np.ndarray,
    qc_epochs: Sequence[EpochQC],
    qc_base_ts: int,
    epoch_sec: int = 30,
) -> np.ndarray | None:
    ts = np.asarray(ts_arr, dtype=np.int64)
    if ts.size == 0 or not qc_epochs:
        return None
    worn_flags = np.asarray([bool(q.worn) for q in qc_epochs], dtype=bool)
    idx = (ts - int(qc_base_ts)) // epoch_sec
    mask = np.ones(ts.shape[0], dtype=bool)
    in_range = (idx >= 0) & (idx < worn_flags.shape[0])
    mask[in_range] = worn_flags[idx[in_range]]
    return mask


def _last_valid_hr_ts(
    hr_stream: Mapping[int, float] | DenseHRStream,
    lo_ts: int,
    hi_ts: int,
) -> int | None:
    lo = int(lo_ts)
    hi = int(hi_ts)
    if hi <= lo:
        return None
    if isinstance(hr_stream, DenseHRStream):
        arr = hr_stream.slice_array(lo, hi)
        valid = (~np.isnan(arr)) & (arr >= 30.0) & (arr <= 230.0)
        valid_idx = np.flatnonzero(valid)
        if valid_idx.size == 0:
            return None
        return int(lo + int(valid_idx[-1]))
    last: int | None = None
    for ts, val in hr_stream.items():
        if not (lo <= int(ts) < hi):
            continue
        try:
            f_val = float(val)
        except (TypeError, ValueError):
            continue
        if np.isfinite(f_val) and 30.0 <= f_val <= 230.0:
            if last is None or int(ts) > last:
                last = int(ts)
    return last


def _compute_wave_b_night(
    *,
    ms: SleepSessionResult | None,
    rr_stream: CompactRRStream | Sequence[RRSample],
    worn_hr: Mapping[int, float] | DenseHRStream,
    skin_temp_ts: Sequence[int] | np.ndarray,
    skin_temp_raw: Sequence[float] | np.ndarray,
    spo2_u86_ts: Sequence[int] | np.ndarray,
    spo2_u86_val: Sequence[int] | np.ndarray,
    qc_epochs: Sequence[EpochQC] | None = None,
    qc_base_ts: int | None = None,
    include_spo2: bool = True,
) -> tuple[RespRateResult | None, SkinTempNightResult | None, SpO2NightResult | None]:
    if ms is None:
        return None, None, None
    resp_res = compute_nocturnal_resp_rate(rr_stream, worn_hr, ms.start_ts, ms.end_ts)
    skin_ts_arr = np.asarray(skin_temp_ts, dtype=np.int64)
    skin_raw_arr = np.asarray(skin_temp_raw, dtype=np.float64)
    worn_mask = None
    if qc_epochs and qc_base_ts is not None and skin_ts_arr.size > 0:
        worn_mask = _worn_mask_for_timestamps(skin_ts_arr, qc_epochs, qc_base_ts)
    skin_res = compute_nocturnal_skin_temp(
        skin_ts_arr,
        skin_raw_arr,
        ms.start_ts,
        ms.end_ts,
        worn_mask=worn_mask,
    )
    spo2_res = (
        compute_nocturnal_spo2(spo2_u86_ts, spo2_u86_val, ms.start_ts, ms.end_ts)
        if include_spo2
        else None
    )
    return resp_res, skin_res, spo2_res


def _compute_wave_b_calories(
    *,
    day: date,
    tz_off: int,
    provisional: bool,
    hrmax: float,
    profile: UserProfileSnapshot,
    hr_stream: Mapping[int, float] | DenseHRStream,
    day_workouts: Sequence[ManualWorkoutInput],
    wk_results: dict[str, WorkoutMetricsResult],
    ms: SleepSessionResult | None,
) -> DailyCaloriesResult:
    age_years = _age_years_for_day(profile.birth_date, day)
    workout_entries: list[tuple[int, int, WorkoutCaloriesResult]] = []
    for wk in day_workouts:
        cal_res = compute_workout_calories(
            category=wk.category,
            start_ts=wk.start_ts,
            end_ts=wk.end_ts,
            hr_stream=hr_stream,
            weight_kg=profile.weight_kg,
            height_cm=profile.height_cm,
            age_years=age_years,
            sex=profile.sex,
            hrmax=hrmax,
            srpe=wk.srpe,
        )
        existing = wk_results.get(wk.workout_id)
        if existing is not None:
            wk_results[wk.workout_id] = replace(
                existing,
                calories_kcal=cal_res.calories_kcal,
                calories_active_kcal=cal_res.active_kcal,
                calories_method=cal_res.method,
            )
        workout_entries.append((wk.start_ts, wk.end_ts, cal_res))

    day_start_ts = _local_wall_ts(day, 0, 0, tz_off)
    day_end_ts = _local_wall_ts(day + timedelta(days=1), 0, 0, tz_off)
    effective_day_end_ts = day_end_ts
    if provisional:
        last_hr_ts = _last_valid_hr_ts(hr_stream, day_start_ts, day_end_ts)
        if last_hr_ts is not None and last_hr_ts >= day_start_ts:
            effective_day_end_ts = min(day_end_ts, last_hr_ts + 1)
    sleep_intervals = [(ms.start_ts, ms.end_ts)] if ms is not None else []
    return compute_daily_calories(
        day_start_ts,
        effective_day_end_ts,
        hr_stream,
        sleep_intervals,
        workout_entries,
        profile.weight_kg,
        profile.height_cm,
        age_years,
        profile.sex,
        hrmax,
    )


def _wave_b_metadata(
    resp_res: RespRateResult | None,
    skin_res: SkinTempNightResult | None,
    spo2_res: SpO2NightResult | None,
    daily_cal: DailyCaloriesResult,
) -> dict[str, Any]:
    return {
        "resp_rate_iqr_bpm": resp_res.iqr_bpm if resp_res is not None else None,
        "resp_rate_valid_windows": resp_res.valid_windows if resp_res is not None else 0,
        "skin_temp_raw_night": skin_res.raw_median if skin_res is not None else None,
        "skin_temp_p75_raw": skin_res.raw_p75 if skin_res is not None else None,
        "skin_temp_iqr_raw": skin_res.raw_iqr if skin_res is not None else None,
        "spo2_p10_pct": spo2_res.p10_pct if spo2_res is not None else None,
        "spo2_valid_bursts": spo2_res.valid_bursts if spo2_res is not None else 0,
        "spo2_total_bursts": spo2_res.total_bursts if spo2_res is not None else 0,
        "spo2_status": "observational_unvalidated",
        "calories_bmr_kcal": daily_cal.bmr_kcal,
        "calories_active_kcal": daily_cal.active_kcal,
        "calories_workouts_kcal": daily_cal.workouts_kcal,
        "calories_coverage_pct": daily_cal.coverage_pct,
    }


def _compute_wave_b_steps(
    *,
    day: date,
    tz_off: int,
    pedometer_buckets: Sequence[PedometerBucket],
    hr_source: Mapping[int, float] | DenseHRStream,
    grav_source: Mapping[int, tuple[float, float, float]] | DenseGravStream,
    sleep_sessions: Sequence[SleepSessionResult],
    workouts: Sequence[ManualWorkoutInput],
    hrmax: float,
) -> DailyStepsResult:
    day_start_ts = _local_wall_ts(day, 0, 0, tz_off)
    day_end_ts = _local_wall_ts(day + timedelta(days=1), 0, 0, tz_off)
    sleep_intervals = [(s.start_ts, s.end_ts) for s in sleep_sessions]
    wk_spans = [
        WorkoutSpanCategory(category=w.category, start_ts=w.start_ts, end_ts=w.end_ts)
        for w in workouts
        if w.start_ts < day_end_ts and w.end_ts > day_start_ts
    ]
    return compute_daily_hybrid_steps(
        day_start_ts=day_start_ts,
        day_end_ts=day_end_ts,
        pedometer_buckets=pedometer_buckets,
        hr_source=hr_source,
        grav_source=grav_source,
        sleep_intervals=sleep_intervals,
        workouts=wk_spans,
        hrmax=hrmax,
    )


def _steps_metadata(steps_res: DailyStepsResult) -> dict[str, Any]:
    if steps_res.pedometer_buckets_count <= 0:
        return {}
    return {
        "steps_coremotion": steps_res.steps_coremotion,
        "steps_whoop_aux": steps_res.steps_whoop_aux,
        "distance_m_coremotion": steps_res.distance_m_coremotion,
        "pedometer_buckets_count": steps_res.pedometer_buckets_count,
        "steps_source_mode": steps_res.steps_source_mode,
    }


def compute_biometric_day(
    day: date,
    sleep_search_start: int,
    sleep_search_end: int,
    day_strain_end: int,
    hr_by_sec: dict[int, float],
    rr_samples: Sequence[RRSample],
    grav_by_sec: dict[int, tuple[float, float, float]],
    manual_workouts: Sequence[ManualWorkoutInput] = (),
    baseline_hrv: BaselineSnapshot | None = None,
    baseline_rhr: BaselineSnapshot | None = None,
    baseline_eff: BaselineSnapshot | None = None,
    hrmax_override: float | None = None,
    birth_date: date | None = None,
    confirmed_workout_peaks: Sequence[float] = (),
    sleep_target_min: float = 450.0,
    provisional: bool = False,
    formula_version: str = FORMULA_VERSION,
    tz_offset_min: int | None = None,
    params: AnalysisParams | None = None,
    skin_temp_ts: Sequence[int] | np.ndarray = (),
    skin_temp_raw: Sequence[float] | np.ndarray = (),
    spo2_u86_ts: Sequence[int] | np.ndarray = (),
    spo2_u86_val: Sequence[int] | np.ndarray = (),
    user_profile: UserProfileSnapshot | None = None,
    baseline_resp_rate: BaselineSnapshot | None = None,
    baseline_skin_temp: BaselineSnapshot | None = None,
    pedometer_buckets: Sequence[PedometerBucket] = (),
) -> DailyComputationOutput:
    """Compute all Wave A + Wave B metrics for one Biometric Day from immutable raw streams."""
    cfg = params or AnalysisParams()
    resolved_tz = (
        tz_offset_min
        if tz_offset_min is not None
        else _zoneinfo_offset_min(sleep_search_end, ZoneInfo("Europe/Rome"))
    )
    if user_profile is not None:
        profile_for_calories = user_profile
        if profile_for_calories.birth_date is None and birth_date is not None:
            profile_for_calories = replace(profile_for_calories, birth_date=birth_date)
    else:
        profile_for_calories = UserProfileSnapshot(
            effective_from=0,
            birth_date=birth_date,
            sleep_target_min=int(round(sleep_target_min)),
        )
    effective_birth_date = profile_for_calories.birth_date
    rhr_base_val = baseline_rhr.ewma_mean if baseline_rhr else None
    sessions = detect_sleep_sessions(
        start_ts=sleep_search_start,
        end_ts=sleep_search_end,
        grav_by_sec=grav_by_sec,
        hr_by_sec=hr_by_sec,
        rhr_baseline=rhr_base_val,
        hdcza_p10_multiplier=cfg.hdcza_p10_multiplier,
        hdcza_threshold_deg=cfg.hdcza_threshold_deg,
        tz_offset_min=resolved_tz,
        rr_stream=rr_samples,
    )
    main_sleep = next((s for s in sessions if not s.is_nap), None)
    naps = [s for s in sessions if s.is_nap]

    rhr_res: RHRResult | None = None
    hrv_res: HRVResult | None = None
    if main_sleep is not None:
        rhr_res = compute_nocturnal_rhr(hr_by_sec, main_sleep.start_ts, main_sleep.end_ts)
        hrv_res = compute_nocturnal_hrv(rr_samples, hr_by_sec, main_sleep.start_ts, main_sleep.end_ts)

    calibrating = baseline_hrv is None or baseline_hrv.confidence == "calibrating"
    baseline_stale = bool(
        (baseline_hrv.stale if baseline_hrv else False)
        or (baseline_rhr.stale if baseline_rhr else False)
    )

    z_hrv_raw = (
        (hrv_res.ln_rmssd - baseline_hrv.ewma_mean) / baseline_hrv.mad_sigma
        if (
            hrv_res
            and hrv_res.ln_rmssd is not None
            and baseline_hrv
            and baseline_hrv.ewma_mean is not None
            and baseline_hrv.mad_sigma
        )
        else None
    )
    z_rhr_raw = (
        (rhr_res.rhr_bpm - baseline_rhr.ewma_mean) / baseline_rhr.mad_sigma
        if (
            rhr_res
            and rhr_res.rhr_bpm is not None
            and baseline_rhr
            and baseline_rhr.ewma_mean is not None
            and baseline_rhr.mad_sigma
        )
        else None
    )
    z_eff_raw = (
        (main_sleep.efficiency_spt - baseline_eff.ewma_mean) / baseline_eff.mad_sigma
        if (
            main_sleep
            and baseline_eff
            and baseline_eff.ewma_mean is not None
            and baseline_eff.mad_sigma
        )
        else None
    )

    recovery_res = compute_recovery(
        z_hrv_raw=z_hrv_raw,
        z_rhr_raw=z_rhr_raw,
        tst_min=main_sleep.tst_min if main_sleep else None,
        sleep_target_min=sleep_target_min,
        z_eff_raw=z_eff_raw,
        calibrating=calibrating,
        weight_hrv=cfg.recovery_weight_hrv,
        weight_rhr=cfg.recovery_weight_rhr,
        weight_sleep=cfg.recovery_weight_sleep,
    )

    hrmax, hrmax_src = resolve_hrmax(
        hrmax_override=hrmax_override,
        birth_date=effective_birth_date,
        on_day=day,
        confirmed_workout_peaks=confirmed_workout_peaks,
    )

    strain_start = main_sleep.end_ts if main_sleep else sleep_search_start
    day_hr_vals = [
        hr_by_sec[t]
        for t in range(strain_start, day_strain_end)
        if t in hr_by_sec
    ]
    strain_res = compute_edwards_trimp(
        day_hr_vals,
        hrmax=hrmax,
        hrmax_source=hrmax_src,
        t_ref=cfg.t_ref,
    )

    wk_results: dict[str, WorkoutMetricsResult] = {}
    wk_inputs_for_hybrid: list[tuple[int, int, float | None]] = []
    for wk in manual_workouts:
        wres = compute_workout_metrics(
            hr_by_sec=hr_by_sec,
            start_ts=wk.start_ts,
            end_ts=wk.end_ts,
            hrmax=hrmax,
            srpe=wk.srpe,
            recovery_protocol=wk.recovery_protocol,
            active_duration_s=wk.active_duration_s,
            srpe_scale_c=cfg.srpe_scale_c,
            t_ref=cfg.t_ref,
        )
        wk_results[wk.workout_id] = wres
        wk_inputs_for_hybrid.append((wk.start_ts, wk.end_ts, wres.srpe_load_au))

    hybrid_load, total_srpe, trimp_outside = compute_daily_hybrid_load_from_streams(
        hr_by_sec=hr_by_sec,
        strain_start=strain_start,
        day_strain_end=day_strain_end,
        hrmax=hrmax,
        day_workouts=wk_inputs_for_hybrid,
        srpe_scale_c=cfg.srpe_scale_c,
        t_ref=cfg.t_ref,
    )

    qc_list = evaluate_worn_epochs(
        main_sleep.start_ts if main_sleep else strain_start,
        day_strain_end,
        hr_by_sec,
        grav_by_sec,
    )
    observed_qc = [q for q in qc_list if q.has_data]
    worn_pct = (
        100.0 * sum(1 for q in observed_qc if q.worn) / len(observed_qc)
        if observed_qc
        else None
    )

    resp_res, skin_res, spo2_res = _compute_wave_b_night(
        ms=main_sleep,
        rr_stream=rr_samples,
        worn_hr=hr_by_sec,
        skin_temp_ts=skin_temp_ts,
        skin_temp_raw=skin_temp_raw,
        spo2_u86_ts=spo2_u86_ts,
        spo2_u86_val=spo2_u86_val,
        qc_epochs=qc_list,
        qc_base_ts=(main_sleep.start_ts if main_sleep is not None else strain_start),
    )
    daily_cal = _compute_wave_b_calories(
        day=day,
        tz_off=resolved_tz,
        provisional=provisional,
        hrmax=hrmax,
        profile=profile_for_calories,
        hr_stream=hr_by_sec,
        day_workouts=manual_workouts,
        wk_results=wk_results,
        ms=main_sleep,
    )
    steps_res = _compute_wave_b_steps(
        day=day,
        tz_off=resolved_tz,
        pedometer_buckets=pedometer_buckets,
        hr_source=hr_by_sec,
        grav_source=grav_by_sec,
        sleep_sessions=sessions,
        workouts=manual_workouts,
        hrmax=hrmax,
    )
    skin_temp_dev_z = (
        baseline_skin_temp.z_score
        if (
            baseline_skin_temp is not None
            and baseline_skin_temp.confidence != "calibrating"
        )
        else None
    )

    confidence = _compute_daily_confidence(
        calibrating=calibrating,
        recovery_score=recovery_res.score,
        hrv_res=hrv_res,
        baseline_hrv=baseline_hrv,
        baseline_stale=baseline_stale,
        main_sleep=main_sleep,
    )

    total_sleep_min = main_sleep.tst_min if main_sleep else None
    sleep_perf = (
        (100.0 * total_sleep_min / sleep_target_min)
        if (total_sleep_min is not None and sleep_target_min > 0)
        else None
    )
    nap_sleep_min = sum(n.tst_min for n in naps)
    baselines_map: dict[str, BaselineSnapshot] = {}
    if baseline_hrv is not None:
        baselines_map["ln_rmssd"] = baseline_hrv
    if baseline_rhr is not None:
        baselines_map["rhr"] = baseline_rhr
    if baseline_eff is not None:
        baselines_map["efficiency_spt"] = baseline_eff
    if baseline_resp_rate is not None:
        baselines_map["resp_rate"] = baseline_resp_rate
    if baseline_skin_temp is not None:
        baselines_map["skin_temp"] = baseline_skin_temp

    meta: dict[str, Any] = {
        "hrmax_source": hrmax_src,
        "hrmax_used": hrmax,
        "trimp_outside": trimp_outside,
        "min_5m_rhr": rhr_res.min_5m_rhr if rhr_res else None,
        "lowest_30m_rhr": rhr_res.lowest_30m_rhr if rhr_res else None,
        "hrv_qc_status": hrv_res.qc_status if hrv_res else None,
        "hrv_artifact_pct": hrv_res.artifact_pct if hrv_res else None,
        "hrv_valid_windows": hrv_res.valid_windows if hrv_res else 0,
        "nap_count": len(naps),
        "nap_total_min": nap_sleep_min,
    }
    meta.update(_wave_b_metadata(resp_res, skin_res, spo2_res, daily_cal))
    meta.update(_steps_metadata(steps_res))

    return DailyComputationOutput(
        biometric_day=day,
        formula_version=formula_version,
        tz_offset_min=resolved_tz,
        provisional=provisional,
        calibrating=calibrating,
        confidence=confidence,
        baseline_stale=baseline_stale,
        worn_pct=worn_pct,
        recovery_score=recovery_res.score,
        recovery_band=recovery_res.band,
        hrv_rmssd_ms=hrv_res.rmssd_ms if hrv_res else None,
        ln_rmssd=hrv_res.ln_rmssd if hrv_res else None,
        rhr_bpm=rhr_res.rhr_bpm if rhr_res else None,
        sleep_target_min=sleep_target_min,
        sleep_performance_pct=sleep_perf,
        day_strain=strain_res.strain or 0.0,
        trimp_day=strain_res.trimp,
        hybrid_load=hybrid_load,
        srpe_load_au=total_srpe,
        hrmax_used=hrmax,
        total_sleep_min=total_sleep_min,
        spt_min=main_sleep.spt_min if main_sleep else None,
        waso_min=main_sleep.waso_min if main_sleep else None,
        sleep_efficiency_pct=main_sleep.efficiency_spt if main_sleep else None,
        rem_min=main_sleep.rem_min if main_sleep else None,
        deep_min=main_sleep.deep_min if main_sleep else None,
        light_min=main_sleep.light_min if main_sleep else None,
        naps_count=len(naps),
        nap_sleep_min=nap_sleep_min,
        sri=None,
        social_jetlag_min=None,
        rr_coverage_pct=hrv_res.rr_coverage_pct if hrv_res else None,
        sleep_coverage_pct=main_sleep.coverage_pct if main_sleep else None,
        main_sleep=main_sleep,
        naps=naps,
        sleep_sessions=sessions,
        rhr=rhr_res,
        hrv=hrv_res,
        recovery=recovery_res,
        strain=strain_res,
        consistency=None,
        workout_results=wk_results,
        baselines=baselines_map,
        metadata=meta,
        resp_rate_bpm=resp_res.resp_rate_bpm if resp_res is not None else None,
        skin_temp_dev_z=skin_temp_dev_z,
        calories_kcal=daily_cal.calories_kcal,
        spo2_pct=spo2_res.spo2_pct if spo2_res is not None else None,
        hybrid_steps=steps_res.hybrid_steps,
    )


def _assemble_target_day_output(
    *,
    day: date,
    tz_off: int,
    next_tz_off: int,
    ms: SleepSessionResult | None,
    next_ms: SleepSessionResult | None,
    naps: list[SleepSessionResult],
    day_sessions: list[SleepSessionResult],
    rhr_res: RHRResult | None,
    hrv_res: HRVResult | None,
    b_hrv: BaselineSnapshot,
    b_rhr: BaselineSnapshot,
    b_eff: BaselineSnapshot,
    cons_res: SleepConsistencyResult,
    sri_grid_rle: str | None,
    hdcza_threshold_deg: float | None,
    hdcza_valid_window: bool,
    worn_hr: Mapping[int, float] | DenseHRStream,
    qc_epochs: Sequence[EpochQC],
    ordered_workouts: Sequence[ManualWorkoutInput],
    workout_peaks_by_id: Mapping[str, float | None],
    all_workout_spans: Sequence[tuple[int, int]],
    sorted_profiles: Sequence[tuple[int, UserProfileSnapshot]],
    effective_as_of_ts: int | None,
    formula_version: str,
    cfg: AnalysisParams,
    resp_rate_res: RespRateResult | None = None,
    skin_temp_res: SkinTempNightResult | None = None,
    spo2_res: SpO2NightResult | None = None,
    b_resp_rate: BaselineSnapshot | None = None,
    b_skin_temp: BaselineSnapshot | None = None,
    grav_source: Mapping[int, tuple[float, float, float]] | DenseGravStream | None = None,
    pedometer_buckets: Sequence[PedometerBucket] = (),
) -> tuple[DailyComputationOutput, dict[str, WorkoutMetricsResult], dict[str, BaselineSnapshot]]:
    next_day = day + timedelta(days=1)
    strain_start = ms.end_ts if ms is not None else _local_wall_ts(day, 4, 0, tz_off)

    if next_ms is not None:
        strain_end = max(strain_start, next_ms.start_ts)
        provisional = False
    else:
        fallback_end = _local_wall_ts(next_day, 4, 0, next_tz_off)
        if effective_as_of_ts is not None and effective_as_of_ts < fallback_end:
            strain_end = max(strain_start, min(fallback_end, effective_as_of_ts))
            provisional = True
        else:
            strain_end = max(strain_start, fallback_end)
            provisional = False

    day_cutoff_ts = _local_wall_ts(next_day, 0, 0, tz_off) - 1
    profile = _resolve_profile_for_day(day, day_cutoff_ts, sorted_profiles)
    sleep_target_min = float(profile.sleep_target_min)

    # B-04.4: include all confirmed peaks up to and including day D
    confirmed_peaks_up_to_d = [
        peak
        for wk in ordered_workouts
        if wk.start_ts < strain_end
        and (peak := workout_peaks_by_id.get(wk.workout_id)) is not None
    ]
    hrmax, hrmax_src = resolve_hrmax(
        hrmax_override=profile.hrmax_override,
        birth_date=profile.birth_date,
        on_day=day,
        confirmed_workout_peaks=confirmed_peaks_up_to_d,
    )

    wk_window_lo = ms.start_ts if ms is not None else strain_start
    day_workouts = [
        wk
        for wk in ordered_workouts
        if wk_window_lo <= wk.start_ts < strain_end
    ]

    wk_results: dict[str, WorkoutMetricsResult] = {}
    wk_inputs_for_hybrid: list[tuple[int, int, float | None]] = []
    for wk in day_workouts:
        wres = compute_workout_metrics(
            hr_by_sec=worn_hr,
            start_ts=wk.start_ts,
            end_ts=wk.end_ts,
            hrmax=hrmax,
            srpe=wk.srpe,
            recovery_protocol=wk.recovery_protocol,
            active_duration_s=wk.active_duration_s,
            srpe_scale_c=cfg.srpe_scale_c,
            t_ref=cfg.t_ref,
        )
        wk_results[wk.workout_id] = wres
        wk_inputs_for_hybrid.append((wk.start_ts, wk.end_ts, wres.srpe_load_au))

    daily_cal = _compute_wave_b_calories(
        day=day,
        tz_off=tz_off,
        provisional=provisional,
        hrmax=hrmax,
        profile=profile,
        hr_stream=worn_hr,
        day_workouts=day_workouts,
        wk_results=wk_results,
        ms=ms,
    )
    steps_sleep_sessions = [*day_sessions, *([next_ms] if next_ms is not None else [])]
    steps_res = _compute_wave_b_steps(
        day=day,
        tz_off=tz_off,
        pedometer_buckets=pedometer_buckets,
        hr_source=worn_hr,
        grav_source=grav_source if grav_source is not None else {},
        sleep_sessions=steps_sleep_sessions,
        workouts=ordered_workouts,
        hrmax=hrmax,
    )

    if isinstance(worn_hr, DenseHRStream):
        day_hr_input: Sequence[float] | np.ndarray = worn_hr.slice_array(strain_start, strain_end)
    else:
        day_hr_input = [
            worn_hr[t]
            for t in range(strain_start, strain_end)
            if t in worn_hr
        ]
    strain_res = compute_edwards_trimp(
        day_hr_input,
        hrmax=hrmax,
        hrmax_source=hrmax_src,
        t_ref=cfg.t_ref,
    )

    hybrid_load, total_srpe, trimp_outside = compute_daily_hybrid_load_from_streams(
        hr_by_sec=worn_hr,
        strain_start=strain_start,
        day_strain_end=strain_end,
        hrmax=hrmax,
        day_workouts=wk_inputs_for_hybrid,
        all_workouts_for_outside=all_workout_spans,
        srpe_scale_c=cfg.srpe_scale_c,
        t_ref=cfg.t_ref,
    )

    calibrating = b_hrv.confidence == "calibrating"
    baseline_stale = bool(b_hrv.stale or b_rhr.stale)

    z_hrv_raw = b_hrv.z_score if b_hrv.confidence != "calibrating" else None
    z_rhr_raw = b_rhr.z_score if b_rhr.confidence != "calibrating" else None
    z_eff_raw = b_eff.z_score if b_eff.confidence != "calibrating" else None

    recovery_res = compute_recovery(
        z_hrv_raw=z_hrv_raw,
        z_rhr_raw=z_rhr_raw,
        tst_min=ms.tst_min if ms is not None else None,
        sleep_target_min=sleep_target_min,
        z_eff_raw=z_eff_raw,
        calibrating=calibrating,
        weight_hrv=cfg.recovery_weight_hrv,
        weight_rhr=cfg.recovery_weight_rhr,
        weight_sleep=cfg.recovery_weight_sleep,
    )

    confidence = _compute_daily_confidence(
        calibrating=calibrating,
        recovery_score=recovery_res.score,
        hrv_res=hrv_res,
        baseline_hrv=b_hrv,
        baseline_stale=baseline_stale,
        main_sleep=ms,
    )

    obs_start = ms.start_ts if ms is not None else strain_start
    day_obs_qc = [
        q for q in qc_epochs if obs_start <= q.epoch_start < strain_end and q.has_data
    ]
    worn_pct = (
        100.0 * sum(1 for q in day_obs_qc if q.worn) / len(day_obs_qc)
        if day_obs_qc
        else None
    )

    total_sleep_min = ms.tst_min if ms is not None else None
    sleep_perf = (
        (100.0 * total_sleep_min / sleep_target_min)
        if (total_sleep_min is not None and sleep_target_min > 0)
        else None
    )
    nap_sleep_min = sum(n.tst_min for n in naps)
    day_baselines = {
        "ln_rmssd": b_hrv,
        "rhr": b_rhr,
        "efficiency_spt": b_eff,
    }
    if b_resp_rate is not None:
        day_baselines["resp_rate"] = b_resp_rate
    if b_skin_temp is not None:
        day_baselines["skin_temp"] = b_skin_temp

    meta: dict[str, Any] = {
        "hrmax_source": hrmax_src,
        "hrmax_used": hrmax,
        "trimp_outside": trimp_outside,
        "min_5m_rhr": rhr_res.min_5m_rhr if rhr_res else None,
        "lowest_30m_rhr": rhr_res.lowest_30m_rhr if rhr_res else None,
        "hrv_qc_status": hrv_res.qc_status if hrv_res else None,
        "hrv_artifact_pct": hrv_res.artifact_pct if hrv_res else None,
        "hrv_valid_windows": hrv_res.valid_windows if hrv_res else 0,
        "nap_count": len(naps),
        "nap_total_min": nap_sleep_min,
        "onset_circular_sd_min": cons_res.onset_circular_sd_min,
        "wake_circular_sd_min": cons_res.wake_circular_sd_min,
        "strain_start_ts": strain_start,
        "strain_end_ts": strain_end,
        "hdcza_threshold_deg": hdcza_threshold_deg,
        "hdcza_valid_window": hdcza_valid_window,
    }
    meta.update(_wave_b_metadata(resp_rate_res, skin_temp_res, spo2_res, daily_cal))
    meta.update(_steps_metadata(steps_res))
    if sri_grid_rle is not None:
        meta["sri_grid_rle"] = sri_grid_rle

    skin_temp_dev_z = (
        b_skin_temp.z_score
        if (b_skin_temp is not None and b_skin_temp.confidence != "calibrating")
        else None
    )

    out = DailyComputationOutput(
        biometric_day=day,
        formula_version=formula_version,
        tz_offset_min=tz_off,
        provisional=provisional,
        calibrating=calibrating,
        confidence=confidence,
        baseline_stale=baseline_stale,
        worn_pct=worn_pct,
        recovery_score=recovery_res.score,
        recovery_band=recovery_res.band,
        hrv_rmssd_ms=hrv_res.rmssd_ms if hrv_res else None,
        ln_rmssd=hrv_res.ln_rmssd if hrv_res else None,
        rhr_bpm=rhr_res.rhr_bpm if rhr_res else None,
        sleep_target_min=sleep_target_min,
        sleep_performance_pct=sleep_perf,
        day_strain=strain_res.strain or 0.0,
        trimp_day=strain_res.trimp,
        hybrid_load=hybrid_load,
        srpe_load_au=total_srpe,
        hrmax_used=hrmax,
        total_sleep_min=total_sleep_min,
        spt_min=ms.spt_min if ms is not None else None,
        waso_min=ms.waso_min if ms is not None else None,
        sleep_efficiency_pct=ms.efficiency_spt if ms is not None else None,
        rem_min=ms.rem_min if ms is not None else None,
        deep_min=ms.deep_min if ms is not None else None,
        light_min=ms.light_min if ms is not None else None,
        naps_count=len(naps),
        nap_sleep_min=nap_sleep_min,
        sri=cons_res.sri,
        social_jetlag_min=cons_res.social_jetlag_min,
        rr_coverage_pct=hrv_res.rr_coverage_pct if hrv_res else None,
        sleep_coverage_pct=ms.coverage_pct if ms is not None else None,
        main_sleep=ms,
        naps=naps,
        sleep_sessions=day_sessions,
        rhr=rhr_res,
        hrv=hrv_res,
        recovery=recovery_res,
        strain=strain_res,
        consistency=cons_res,
        workout_results=wk_results,
        baselines=day_baselines,
        metadata=meta,
        resp_rate_bpm=resp_rate_res.resp_rate_bpm if resp_rate_res is not None else None,
        skin_temp_dev_z=skin_temp_dev_z,
        calories_kcal=daily_cal.calories_kcal,
        spo2_pct=spo2_res.spo2_pct if spo2_res is not None else None,
        hybrid_steps=steps_res.hybrid_steps,
    )
    return out, wk_results, day_baselines


def recompute_range(
    start_day: date,
    end_day: date,
    hr_by_sec: dict[int, float],
    rr_samples: Sequence[RRSample],
    grav_by_sec: dict[int, tuple[float, float, float]],
    manual_workouts: Sequence[ManualWorkoutInput] = (),
    user_profile_history: Sequence[UserProfileSnapshot] = (),
    tz_spans: Sequence[TimeZoneSpan] = (),
    default_tz_name: str = "Europe/Rome",
    lookback_days: int = 60,
    as_of_ts: int | None = None,
    formula_version: str = FORMULA_VERSION,
    params: AnalysisParams | None = None,
    skin_temp_ts: Sequence[int] | np.ndarray = (),
    skin_temp_raw: Sequence[float] | np.ndarray = (),
    spo2_u86_ts: Sequence[int] | np.ndarray = (),
    spo2_u86_val: Sequence[int] | np.ndarray = (),
    pedometer_buckets: Sequence[PedometerBucket] = (),
) -> RecomputeRangeResult:
    """Recompute Wave A + Wave B metrics across `[start_day, end_day]` on continuous raw streams.

    Supports historical lookback for per-day Noon-to-Noon HDCZA sleep detection,
    60-day zero-leakage baselines (propagating prior `rhr_baseline` into `classify_epochs`),
    14-day SRI/Social Jetlag grids, and upward-only HRmax confirmation across workouts.
    """
    cfg = params or AnalysisParams()
    skin_ts_arr = np.asarray(skin_temp_ts, dtype=np.int64)
    skin_raw_arr = np.asarray(skin_temp_raw, dtype=np.float64)
    spo2_ts_arr = np.asarray(spo2_u86_ts, dtype=np.int64)
    spo2_val_arr = np.asarray(spo2_u86_val, dtype=np.int16)
    if end_day < start_day:
        return RecomputeRangeResult(
            start_day=start_day,
            end_day=end_day,
            formula_version=formula_version,
            days=[],
            by_day={},
            sleep_sessions_by_day={},
            workout_results={},
            baselines_by_day={},
        )

    fallback_tz = ZoneInfo(default_tz_name)
    history_start_day = start_day - timedelta(days=max(0, lookback_days))
    total_days = (end_day - history_start_day).days + 1
    all_days = [history_start_day + timedelta(days=i) for i in range(total_days)]
    sleep_eval_days = all_days + [end_day + timedelta(days=1)]

    all_ts: list[int] = []
    if hr_by_sec:
        all_ts.append(min(hr_by_sec))
        all_ts.append(max(hr_by_sec))
    if grav_by_sec:
        all_ts.append(min(grav_by_sec))
        all_ts.append(max(grav_by_sec))
    if rr_samples:
        all_ts.append(min(r.ts for r in rr_samples))
        all_ts.append(max(r.ts for r in rr_samples))
    if skin_ts_arr.size > 0:
        all_ts.append(int(np.min(skin_ts_arr)))
        all_ts.append(int(np.max(skin_ts_arr)))
    if spo2_ts_arr.size > 0:
        all_ts.append(int(np.min(spo2_ts_arr)))
        all_ts.append(int(np.max(spo2_ts_arr)))

    last_sample_ts = max(all_ts) if all_ts else None
    effective_as_of_ts = as_of_ts if as_of_ts is not None else last_sample_ts

    day_tz_offsets: dict[date, int] = {
        d: _resolve_day_tz_offset_min(d, tz_spans, manual_workouts, fallback_tz)
        for d in sleep_eval_days
    }
    tz_resolver = lambda ts: _resolve_tz_offset_min(ts, tz_spans, manual_workouts, fallback_tz)

    # 1. Continuous QC & Phase-1 Noon-to-Noon HDCZA candidate extraction
    qc_epochs: list[EpochQC] = []
    unworn_slots: set[int] = set()
    qc_base_ts = 0
    extracted = SleepCandidateExtraction([], [], [], [], {}, {})

    if all_ts:
        min_raw_ts = min(all_ts)
        max_raw_ts = max(all_ts)
        history_floor_ts = _local_wall_ts(
            history_start_day - timedelta(days=1), 0, 0, day_tz_offsets[history_start_day]
        )
        horizon_ceil_ts = _local_wall_ts(
            end_day + timedelta(days=2),
            0,
            0,
            day_tz_offsets[end_day + timedelta(days=1)],
        )

        raw_start = max(history_floor_ts, min_raw_ts - 1800)
        qc_start_ts = (raw_start // 30) * 30
        qc_end_ts = ((min(horizon_ceil_ts, max_raw_ts + 1800) + 29) // 30) * 30
        qc_base_ts = qc_start_ts

        qc_epochs = evaluate_worn_epochs(qc_start_ts, qc_end_ts, hr_by_sec, grav_by_sec, epoch_sec=30)
        for q in qc_epochs:
            if not q.worn:
                unworn_slots.add(q.epoch_start)

    if unworn_slots:
        worn_hr_by_sec = {
            t: v
            for t, v in hr_by_sec.items()
            if (qc_base_ts + ((t - qc_base_ts) // 30) * 30) not in unworn_slots
        }
    else:
        worn_hr_by_sec = hr_by_sec

    if all_ts:
        extracted = extract_sleep_candidates(
            start_ts=qc_start_ts,
            end_ts=qc_end_ts,
            grav_by_sec=grav_by_sec,
            hr_by_sec=worn_hr_by_sec,
            qc_epochs=qc_epochs,
            hdcza_p10_multiplier=cfg.hdcza_p10_multiplier,
            hdcza_threshold_deg=cfg.hdcza_threshold_deg,
            tz_offset_resolver=tz_resolver,
            default_tz_name=default_tz_name,
        )

    # 2. Chronological Phase-2 staging with zero-leakage RHR baseline propagation (< day)
    cands_by_day = _group_candidates_by_wake_day(extracted, tz_resolver, epoch_sec=30)

    hrv_tracker = BaselineTracker(
        "ln_rmssd", half_life_nights=cfg.half_life_nights, winsor_sigma=cfg.winsor_sigma
    )
    rhr_tracker = BaselineTracker(
        "rhr", half_life_nights=cfg.half_life_nights, winsor_sigma=cfg.winsor_sigma
    )
    eff_tracker = BaselineTracker(
        "efficiency_spt", half_life_nights=cfg.half_life_nights, winsor_sigma=cfg.winsor_sigma
    )
    resp_rate_tracker = BaselineTracker(
        "resp_rate", half_life_nights=cfg.half_life_nights, winsor_sigma=cfg.winsor_sigma
    )
    skin_temp_tracker = BaselineTracker(
        "skin_temp", half_life_nights=cfg.half_life_nights, winsor_sigma=cfg.winsor_sigma
    )

    sessions_by_day: dict[date, list[SleepSessionResult]] = {}
    main_sleep_by_day: dict[date, SleepSessionResult | None] = {}
    naps_by_day: dict[date, list[SleepSessionResult]] = {}
    rhr_by_day: dict[date, RHRResult | None] = {}
    hrv_by_day: dict[date, HRVResult | None] = {}
    resp_rate_by_day: dict[date, RespRateResult | None] = {}
    skin_temp_by_day: dict[date, SkinTempNightResult | None] = {}
    spo2_by_day: dict[date, SpO2NightResult | None] = {}
    hrv_snaps: dict[date, BaselineSnapshot] = {}
    rhr_snaps: dict[date, BaselineSnapshot] = {}
    eff_snaps: dict[date, BaselineSnapshot] = {}
    resp_rate_snaps: dict[date, BaselineSnapshot] = {}
    skin_temp_snaps: dict[date, BaselineSnapshot] = {}

    for d in sleep_eval_days:
        prior_rhr_base = rhr_tracker.prior_ewma_mean()
        day_sess, main_obj, naps_list = _stage_candidates_for_day(
            target_day=d,
            extracted=extracted,
            cands_by_day=cands_by_day,
            worn_hr=worn_hr_by_sec,
            rhr_baseline=prior_rhr_base,
            tz_resolver=tz_resolver,
            epoch_sec=30,
            rr_stream=rr_samples,
        )
        sessions_by_day[d] = day_sess
        main_sleep_by_day[d] = main_obj
        naps_by_day[d] = naps_list

        if d <= end_day:
            if main_obj is not None:
                rhr_res = compute_nocturnal_rhr(worn_hr_by_sec, main_obj.start_ts, main_obj.end_ts)
                hrv_res = compute_nocturnal_hrv(rr_samples, worn_hr_by_sec, main_obj.start_ts, main_obj.end_ts)
            else:
                rhr_res = None
                hrv_res = None
            rhr_by_day[d] = rhr_res
            hrv_by_day[d] = hrv_res
            resp_res, skin_res, spo2_res = _compute_wave_b_night(
                ms=main_obj,
                rr_stream=rr_samples,
                worn_hr=worn_hr_by_sec,
                skin_temp_ts=skin_ts_arr,
                skin_temp_raw=skin_raw_arr,
                spo2_u86_ts=spo2_ts_arr,
                spo2_u86_val=spo2_val_arr,
                qc_epochs=qc_epochs,
                qc_base_ts=qc_base_ts,
            )
            resp_rate_by_day[d] = resp_res
            skin_temp_by_day[d] = skin_res
            spo2_by_day[d] = spo2_res

            hrv_val = hrv_res.ln_rmssd if hrv_res is not None else None
            rhr_val = rhr_res.rhr_bpm if rhr_res is not None else None
            eff_val = main_obj.efficiency_spt if main_obj is not None else None
            resp_val = resp_res.resp_rate_bpm if resp_res is not None else None
            skin_val = skin_res.raw_median if skin_res is not None else None

            hrv_snaps[d] = hrv_tracker.score(d, hrv_val)
            rhr_snaps[d] = rhr_tracker.score(d, rhr_val)
            eff_snaps[d] = eff_tracker.score(d, eff_val)
            resp_rate_snaps[d] = resp_rate_tracker.score(d, resp_val)
            skin_temp_snaps[d] = skin_temp_tracker.score(d, skin_val)

            hrv_tracker.update(d, hrv_val)
            rhr_tracker.update(d, rhr_val)
            eff_tracker.update(d, eff_val)
            resp_rate_tracker.update(d, resp_val)
            skin_temp_tracker.update(d, skin_val)

    # 3. Build 24h local sleep/wake grids & timing points for SRI + Social Jetlag
    all_sessions_flat: list[SleepSessionResult] = [
        sess for d_sess in sessions_by_day.values() for sess in d_sess
    ]
    daily_grids_map: dict[date, list[int | None]] = {}
    all_timings: list[SleepTimingPoint] = []
    for d in all_days:
        tz_off = day_tz_offsets[d]
        daily_grids_map[d] = _build_day_sri_grid(
            day=d,
            tz_off=tz_off,
            sessions_for_grid=all_sessions_flat,
            qc_epochs=qc_epochs,
            qc_base_ts=qc_base_ts,
            epoch_sec=30,
        )
        ms = main_sleep_by_day.get(d)
        if ms is not None:
            all_timings.append(_make_sleep_timing_point(d, ms, tz_off))

    # 4. Precompute robust 30s peak HR for all workouts (ordered chronologically) for B-04.4
    ordered_workouts = sorted(manual_workouts, key=lambda w: w.start_ts)
    workout_peaks_by_id: dict[str, float | None] = {
        wk.workout_id: compute_robust_peak_hr(worn_hr_by_sec, wk.start_ts, wk.end_ts)
        for wk in ordered_workouts
    }
    all_workout_spans = [(w.start_ts, w.end_ts) for w in ordered_workouts]
    sorted_profiles = sorted(
        [(_to_epoch_sec(p.effective_from), p) for p in user_profile_history],
        key=lambda item: item[0],
    )

    # 5. Assemble daily outputs for target range [start_day, end_day]
    target_days = [
        start_day + timedelta(days=i)
        for i in range((end_day - start_day).days + 1)
    ]
    days_out: list[DailyComputationOutput] = []
    by_day_out: dict[date, DailyComputationOutput] = {}
    out_sleep_sessions_by_day: dict[date, list[SleepSessionResult]] = {}
    out_workout_results: dict[str, WorkoutMetricsResult] = {}
    out_baselines_by_day: dict[date, dict[str, BaselineSnapshot]] = {}

    for d in target_days:
        tz_off = day_tz_offsets[d]
        next_tz_off = day_tz_offsets[d + timedelta(days=1)]
        ms = main_sleep_by_day.get(d)
        next_ms = main_sleep_by_day.get(d + timedelta(days=1))
        cons_res = compute_sleep_consistency(
            timings=[p for p in all_timings if p.wake_day <= d],
            daily_grids=daily_grids_map,
            target_day=d,
        )
        out, wk_res, day_baselines = _assemble_target_day_output(
            day=d,
            tz_off=tz_off,
            next_tz_off=next_tz_off,
            ms=ms,
            next_ms=next_ms,
            naps=naps_by_day.get(d, []),
            day_sessions=sessions_by_day.get(d, []),
            rhr_res=rhr_by_day[d],
            hrv_res=hrv_by_day[d],
            b_hrv=hrv_snaps[d],
            b_rhr=rhr_snaps[d],
            b_eff=eff_snaps[d],
            cons_res=cons_res,
            sri_grid_rle=encode_sri_grid_rle(daily_grids_map[d]),
            hdcza_threshold_deg=extracted.resolved_hdcza_thresholds.get(d),
            hdcza_valid_window=(d in extracted.valid_hdcza_thresholds),
            worn_hr=worn_hr_by_sec,
            qc_epochs=qc_epochs,
            ordered_workouts=ordered_workouts,
            workout_peaks_by_id=workout_peaks_by_id,
            all_workout_spans=all_workout_spans,
            sorted_profiles=sorted_profiles,
            effective_as_of_ts=effective_as_of_ts,
            formula_version=formula_version,
            cfg=cfg,
            resp_rate_res=resp_rate_by_day.get(d),
            skin_temp_res=skin_temp_by_day.get(d),
            spo2_res=spo2_by_day.get(d),
            b_resp_rate=resp_rate_snaps.get(d),
            b_skin_temp=skin_temp_snaps.get(d),
            grav_source=grav_by_sec,
            pedometer_buckets=pedometer_buckets,
        )
        days_out.append(out)
        by_day_out[d] = out
        out_sleep_sessions_by_day[d] = out.sleep_sessions
        out_workout_results.update(wk_res)
        out_baselines_by_day[d] = day_baselines

    return RecomputeRangeResult(
        start_day=start_day,
        end_day=end_day,
        formula_version=formula_version,
        days=days_out,
        by_day=by_day_out,
        sleep_sessions_by_day=out_sleep_sessions_by_day,
        workout_results=out_workout_results,
        baselines_by_day=out_baselines_by_day,
    )


class _StreamedRunState:
    """Bounded O(1)-memory scalar/14d-grid state carried across sliding chunks for one AnalysisParams."""

    def __init__(
        self,
        cfg: AnalysisParams,
        prior: PriorDerivedContext | None,
        eval_start_day: date,
    ) -> None:
        self.cfg = cfg
        self.hrv_tracker = BaselineTracker(
            "ln_rmssd", half_life_nights=cfg.half_life_nights, winsor_sigma=cfg.winsor_sigma
        )
        self.rhr_tracker = BaselineTracker(
            "rhr", half_life_nights=cfg.half_life_nights, winsor_sigma=cfg.winsor_sigma
        )
        self.eff_tracker = BaselineTracker(
            "efficiency_spt", half_life_nights=cfg.half_life_nights, winsor_sigma=cfg.winsor_sigma
        )
        self.resp_rate_tracker = BaselineTracker(
            "resp_rate", half_life_nights=cfg.half_life_nights, winsor_sigma=cfg.winsor_sigma
        )
        self.skin_temp_tracker = BaselineTracker(
            "skin_temp", half_life_nights=cfg.half_life_nights, winsor_sigma=cfg.winsor_sigma
        )
        self.valid_hdcza_thresholds: dict[date, float] = {}
        self.daily_grids: dict[date, list[int | None]] = {}
        self.recent_timings: list[SleepTimingPoint] = []

        if prior is not None:
            for pt in sorted(prior.hrv_points, key=lambda p: p.day):
                if pt.day < eval_start_day:
                    self.hrv_tracker.update(pt.day, pt.value)
            for pt in sorted(prior.rhr_points, key=lambda p: p.day):
                if pt.day < eval_start_day:
                    self.rhr_tracker.update(pt.day, pt.value)
            for pt in sorted(prior.eff_points, key=lambda p: p.day):
                if pt.day < eval_start_day:
                    self.eff_tracker.update(pt.day, pt.value)
            prior_day = eval_start_day - timedelta(days=1)
            if prior.resp_rate_points:
                for pt in sorted(prior.resp_rate_points, key=lambda p: p.day):
                    if pt.day < eval_start_day:
                        self.resp_rate_tracker.update(pt.day, pt.value)
            elif prior.resp_rate_bpm is not None:
                self.resp_rate_tracker.update(prior_day, prior.resp_rate_bpm)
            if prior.skin_temp_points:
                for pt in sorted(prior.skin_temp_points, key=lambda p: p.day):
                    if pt.day < eval_start_day:
                        self.skin_temp_tracker.update(pt.day, pt.value)
            elif prior.skin_temp_raw_night is not None:
                self.skin_temp_tracker.update(prior_day, prior.skin_temp_raw_night)
            self.valid_hdcza_thresholds = {
                d: float(v) for d, v in prior.hdcza_thresholds.items() if d < eval_start_day
            }
            self.daily_grids = {
                d: list(g) for d, g in prior.daily_grids.items() if d < eval_start_day
            }
            self.recent_timings = [
                p for p in sorted(prior.sleep_timings, key=lambda t: t.wake_day) if p.wake_day < eval_start_day
            ]

        self.days_out: list[DailyComputationOutput] = []
        self.by_day_out: dict[date, DailyComputationOutput] = {}
        self.out_sleep_sessions_by_day: dict[date, list[SleepSessionResult]] = {}
        self.out_workout_results: dict[str, WorkoutMetricsResult] = {}
        self.out_baselines_by_day: dict[date, dict[str, BaselineSnapshot]] = {}


def recompute_streamed_multi(
    *,
    start_day: date,
    end_day: date,
    eval_start_day: date,
    raw_loader: RawChunkLoader,
    params_list: Sequence[AnalysisParams],
    manual_workouts: Sequence[ManualWorkoutInput] = (),
    user_profile_history: Sequence[UserProfileSnapshot] = (),
    tz_spans: Sequence[TimeZoneSpan] = (),
    default_tz_name: str = "Europe/Rome",
    as_of_ts: int | None = None,
    formula_version: str = FORMULA_VERSION,
    prior_context: PriorDerivedContext | None = None,
    pedometer_buckets: Sequence[PedometerBucket] = (),
) -> list[RecomputeRangeResult]:
    """Bounded-memory sliding-window Wave A + Wave B recompute supporting 1+ AnalysisParams.

    Keeps at most ~3 UTC days of compact NumPy raw arrays in RAM at any instant (`~12-16 MiB`)
    while carrying forward only lightweight scalar/14d-grid state across days.
    """
    if end_day < start_day:
        return [
            RecomputeRangeResult(
                start_day=start_day,
                end_day=end_day,
                formula_version=formula_version,
                days=[],
                by_day={},
                sleep_sessions_by_day={},
                workout_results={},
                baselines_by_day={},
            )
            for _ in params_list
        ]

    eff_eval_start = min(eval_start_day, start_day)
    fallback_tz = ZoneInfo(default_tz_name)
    tz_resolver = lambda ts: _resolve_tz_offset_min(ts, tz_spans, manual_workouts, fallback_tz)

    all_eval_days = [
        eff_eval_start + timedelta(days=i)
        for i in range((end_day - eff_eval_start).days + 1)
    ]
    tz_days = [eff_eval_start - timedelta(days=1)] + all_eval_days + [end_day + timedelta(days=1)]
    day_tz_offsets: dict[date, int] = {
        d: _resolve_day_tz_offset_min(d, tz_spans, manual_workouts, fallback_tz)
        for d in tz_days
    }

    ordered_workouts = sorted(manual_workouts, key=lambda w: w.start_ts)
    all_workout_spans = [(w.start_ts, w.end_ts) for w in ordered_workouts]
    sorted_profiles = sorted(
        [(_to_epoch_sec(p.effective_from), p) for p in user_profile_history],
        key=lambda item: item[0],
    )

    workout_peaks_by_id: dict[str, float | None] = (
        dict(prior_context.workout_peaks) if prior_context is not None else {}
    )

    first_win_lo = (
        (_local_wall_ts(eff_eval_start - timedelta(days=1), 12, 0, day_tz_offsets[eff_eval_start - timedelta(days=1)]) - 3600)
        // 30
    ) * 30

    # Precompute robust peak HR ONLY for historical workouts starting before the streamed window
    # that don't already have a cached robust_peak_hr in prior_context.
    for wk in ordered_workouts:
        if wk.start_ts < first_win_lo and wk.workout_id not in workout_peaks_by_id:
            ch = raw_loader.load_chunk(wk.start_ts, wk.end_ts + 1)
            hr_s = DenseHRStream.from_chunks([ch], wk.start_ts, wk.end_ts + 1)
            workout_peaks_by_id[wk.workout_id] = compute_robust_peak_hr(
                hr_s, wk.start_ts, wk.end_ts
            )

    states = [_StreamedRunState(cfg, prior_context, eff_eval_start) for cfg in params_list]
    raw_buf = SlidingRawBuffer(raw_loader, chunk_sec=86400)
    sri_keep_from = start_day - timedelta(days=14)

    try:
        for d in all_eval_days:
            prev_d = d - timedelta(days=1)
            next_d = d + timedelta(days=1)
            tz_d = day_tz_offsets[d]
            tz_prev = day_tz_offsets[prev_d]
            tz_next = day_tz_offsets[next_d]

            # Tight ~61h sliding window covering Noon-to-Noon(d), Noon-to-Noon(d+1),
            # full calendar day d, and d+1's overnight main sleep.
            win_lo = ((_local_wall_ts(prev_d, 12, 0, tz_prev) - 3600) // 30) * 30
            win_hi = ((_local_wall_ts(d + timedelta(days=2), 0, 0, tz_next) + 29) // 30) * 30

            hr_win, grav_win, rr_win = raw_buf.get_window(win_lo, win_hi)
            (
                skin_temp_ts_win,
                skin_temp_raw_win,
                spo2_u86_ts_win,
                spo2_u86_val_win,
            ) = raw_buf.get_wave_b_window(win_lo, win_hi)
            has_any_raw = bool(hr_win) or bool(grav_win)

            if has_any_raw:
                qc_epochs = evaluate_worn_epochs(win_lo, win_hi, hr_win, grav_win, epoch_sec=30)
                unworn_mask = np.array([not q.worn for q in qc_epochs], dtype=bool)
                worn_hr = hr_win.masked_worn(unworn_mask, win_lo, epoch_sec=30)
            else:
                qc_epochs = []
                worn_hr = hr_win

            # Compute robust_peak_hr for any workout inside this sliding window (shared across configs)
            for wk in ordered_workouts:
                if wk.workout_id in workout_peaks_by_id:
                    continue
                if wk.start_ts >= win_lo and wk.end_ts < win_hi:
                    workout_peaks_by_id[wk.workout_id] = compute_robust_peak_hr(
                        worn_hr, wk.start_ts, wk.end_ts
                    )

            need_sri_grid = d >= sri_keep_from

            for st in states:
                if has_any_raw:
                    extracted = extract_sleep_candidates(
                        start_ts=win_lo,
                        end_ts=win_hi,
                        grav_by_sec=grav_win,
                        hr_by_sec=worn_hr,
                        qc_epochs=qc_epochs,
                        hdcza_p10_multiplier=st.cfg.hdcza_p10_multiplier,
                        hdcza_threshold_deg=st.cfg.hdcza_threshold_deg,
                        tz_offset_resolver=tz_resolver,
                        default_tz_name=default_tz_name,
                        prior_hdcza_thresholds=st.valid_hdcza_thresholds,
                    )
                    if extracted.valid_hdcza_thresholds:
                        st.valid_hdcza_thresholds.update(extracted.valid_hdcza_thresholds)
                    cands_by_day = _group_candidates_by_wake_day(extracted, tz_resolver, epoch_sec=30)
                else:
                    extracted = SleepCandidateExtraction([], [], [], [], {}, {})
                    cands_by_day = {}

                # Stage day d with strictly prior (< d) zero-leakage RHR baseline
                prior_rhr_base_d = st.rhr_tracker.prior_ewma_mean()
                day_sessions, ms, naps = _stage_candidates_for_day(
                    target_day=d,
                    extracted=extracted,
                    cands_by_day=cands_by_day,
                    worn_hr=worn_hr,
                    rhr_baseline=prior_rhr_base_d,
                    tz_resolver=tz_resolver,
                    epoch_sec=30,
                    rr_stream=rr_win,
                )

                if ms is not None:
                    rhr_res = compute_nocturnal_rhr(worn_hr, ms.start_ts, ms.end_ts)
                    hrv_res = compute_nocturnal_hrv(rr_win, worn_hr, ms.start_ts, ms.end_ts)
                else:
                    rhr_res = None
                    hrv_res = None
                resp_rate_res, skin_temp_res, spo2_res = _compute_wave_b_night(
                    ms=ms,
                    rr_stream=rr_win,
                    worn_hr=worn_hr,
                    skin_temp_ts=skin_temp_ts_win,
                    skin_temp_raw=skin_temp_raw_win,
                    spo2_u86_ts=spo2_u86_ts_win,
                    spo2_u86_val=spo2_u86_val_win,
                    qc_epochs=qc_epochs,
                    qc_base_ts=win_lo,
                    include_spo2=(d >= start_day),
                )

                hrv_val = hrv_res.ln_rmssd if hrv_res is not None else None
                rhr_val = rhr_res.rhr_bpm if rhr_res is not None else None
                eff_val = ms.efficiency_spt if ms is not None else None
                resp_val = (
                    resp_rate_res.resp_rate_bpm if resp_rate_res is not None else None
                )
                skin_val = (
                    skin_temp_res.raw_median if skin_temp_res is not None else None
                )

                b_hrv = st.hrv_tracker.score(d, hrv_val)
                b_rhr = st.rhr_tracker.score(d, rhr_val)
                b_eff = st.eff_tracker.score(d, eff_val)
                b_resp_rate = st.resp_rate_tracker.score(d, resp_val)
                b_skin_temp = st.skin_temp_tracker.score(d, skin_val)

                # Update trackers AFTER scoring day d (zero leakage)
                st.hrv_tracker.update(d, hrv_val)
                st.rhr_tracker.update(d, rhr_val)
                st.eff_tracker.update(d, eff_val)
                st.resp_rate_tracker.update(d, resp_val)
                st.skin_temp_tracker.update(d, skin_val)

                # Stage d+1 using the newly updated RHR baseline (needed for d's evening SRI grid
                # and to bound d's strain window [ms.end_ts, next_ms.start_ts))
                next_sessions: list[SleepSessionResult] = []
                next_ms: SleepSessionResult | None = None
                if need_sri_grid or d >= start_day:
                    prior_rhr_base_next = st.rhr_tracker.prior_ewma_mean()
                    next_sessions, next_ms, _ = _stage_candidates_for_day(
                        target_day=next_d,
                        extracted=extracted,
                        cands_by_day=cands_by_day,
                        worn_hr=worn_hr,
                        rhr_baseline=prior_rhr_base_next,
                        tz_resolver=tz_resolver,
                        epoch_sec=30,
                        rr_stream=rr_win,
                    )

                sri_grid_rle: str | None = None
                if need_sri_grid:
                    grid_d = _build_day_sri_grid(
                        day=d,
                        tz_off=tz_d,
                        sessions_for_grid=[*day_sessions, *next_sessions],
                        qc_epochs=qc_epochs,
                        qc_base_ts=win_lo,
                        epoch_sec=30,
                    )
                    st.daily_grids[d] = grid_d
                    if d >= start_day:
                        sri_grid_rle = encode_sri_grid_rle(grid_d)
                    if ms is not None:
                        st.recent_timings.append(_make_sleep_timing_point(d, ms, tz_d))

                    # Keep only the 14-day sliding consistency window
                    prune_before = d - timedelta(days=14)
                    for old_d in [k for k in st.daily_grids if k < prune_before]:
                        del st.daily_grids[old_d]
                    st.recent_timings = [p for p in st.recent_timings if p.wake_day >= prune_before]

                if d >= start_day:
                    cons_res = compute_sleep_consistency(
                        timings=st.recent_timings,
                        daily_grids=st.daily_grids,
                        target_day=d,
                    )
                    out, wk_res, day_baselines = _assemble_target_day_output(
                        day=d,
                        tz_off=tz_d,
                        next_tz_off=tz_next,
                        ms=ms,
                        next_ms=next_ms,
                        naps=naps,
                        day_sessions=day_sessions,
                        rhr_res=rhr_res,
                        hrv_res=hrv_res,
                        b_hrv=b_hrv,
                        b_rhr=b_rhr,
                        b_eff=b_eff,
                        cons_res=cons_res,
                        sri_grid_rle=sri_grid_rle,
                        hdcza_threshold_deg=extracted.resolved_hdcza_thresholds.get(d),
                        hdcza_valid_window=(d in extracted.valid_hdcza_thresholds),
                        worn_hr=worn_hr,
                        qc_epochs=qc_epochs,
                        ordered_workouts=ordered_workouts,
                        workout_peaks_by_id=workout_peaks_by_id,
                        all_workout_spans=all_workout_spans,
                        sorted_profiles=sorted_profiles,
                        effective_as_of_ts=as_of_ts,
                        formula_version=formula_version,
                        cfg=st.cfg,
                        resp_rate_res=resp_rate_res,
                        skin_temp_res=skin_temp_res,
                        spo2_res=spo2_res,
                        b_resp_rate=b_resp_rate,
                        b_skin_temp=b_skin_temp,
                        grav_source=grav_win,
                        pedometer_buckets=pedometer_buckets,
                    )
                    st.days_out.append(out)
                    st.by_day_out[d] = out
                    st.out_sleep_sessions_by_day[d] = day_sessions
                    st.out_workout_results.update(wk_res)
                    st.out_baselines_by_day[d] = day_baselines
    finally:
        raw_buf.clear()

    return [
        RecomputeRangeResult(
            start_day=start_day,
            end_day=end_day,
            formula_version=formula_version,
            days=st.days_out,
            by_day=st.by_day_out,
            sleep_sessions_by_day=st.out_sleep_sessions_by_day,
            workout_results=st.out_workout_results,
            baselines_by_day=st.out_baselines_by_day,
        )
        for st in states
    ]


def recompute_streamed(
    *,
    start_day: date,
    end_day: date,
    eval_start_day: date,
    raw_loader: RawChunkLoader,
    manual_workouts: Sequence[ManualWorkoutInput] = (),
    user_profile_history: Sequence[UserProfileSnapshot] = (),
    tz_spans: Sequence[TimeZoneSpan] = (),
    default_tz_name: str = "Europe/Rome",
    as_of_ts: int | None = None,
    formula_version: str = FORMULA_VERSION,
    params: AnalysisParams | None = None,
    prior_context: PriorDerivedContext | None = None,
    pedometer_buckets: Sequence[PedometerBucket] = (),
) -> RecomputeRangeResult:
    """Single-config convenience wrapper around `recompute_streamed_multi`."""
    return recompute_streamed_multi(
        start_day=start_day,
        end_day=end_day,
        eval_start_day=eval_start_day,
        raw_loader=raw_loader,
        params_list=[params or AnalysisParams()],
        manual_workouts=manual_workouts,
        user_profile_history=user_profile_history,
        tz_spans=tz_spans,
        default_tz_name=default_tz_name,
        as_of_ts=as_of_ts,
        formula_version=formula_version,
        prior_context=prior_context,
        pedometer_buckets=pedometer_buckets,
    )[0]
