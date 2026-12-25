"""Laboratory dry-run simulation engine (strictly read-only in memory, max 90-day window)."""
from __future__ import annotations

from datetime import date

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .analysis import FORMULA_VERSION
from .analysis.pipeline import (
    AnalysisParams,
    DailyComputationOutput,
    recompute_streamed_multi,
)
from .store import DEFAULT_TZ_NAME, StoreProtocol

LAB_MAX_WINDOW_DAYS = 90
LAB_WARMUP_DAYS = 60


class LabParamOverrides(BaseModel):
    """Optional Wave A algorithm parameter overrides for A/B dry-run simulation."""

    model_config = ConfigDict(extra="forbid")

    half_life_nights: float | None = Field(default=None, ge=2.0, le=60.0)
    winsor_sigma: float | None = Field(default=None, ge=1.5, le=6.0)
    t_ref: float | None = Field(default=None, ge=100.0, le=2000.0)
    srpe_scale_c: float | None = Field(default=None, ge=0.01, le=5.0)
    recovery_weight_hrv: float | None = Field(default=None, ge=0.0, le=1.0)
    recovery_weight_rhr: float | None = Field(default=None, ge=0.0, le=1.0)
    recovery_weight_sleep: float | None = Field(default=None, ge=0.0, le=1.0)
    hdcza_p10_multiplier: float | None = Field(default=None, ge=5.0, le=30.0)
    hdcza_threshold_deg: float | None = Field(default=None, ge=0.2, le=10.0)

    @model_validator(mode="after")
    def _validate_recovery_weights(self) -> "LabParamOverrides":
        defaults = AnalysisParams()
        w_hrv = (
            defaults.recovery_weight_hrv
            if self.recovery_weight_hrv is None
            else self.recovery_weight_hrv
        )
        w_rhr = (
            defaults.recovery_weight_rhr
            if self.recovery_weight_rhr is None
            else self.recovery_weight_rhr
        )
        w_sleep = (
            defaults.recovery_weight_sleep
            if self.recovery_weight_sleep is None
            else self.recovery_weight_sleep
        )
        weight_sum = w_hrv + w_rhr + w_sleep
        if abs(weight_sum - 1.0) > 1e-4:
            raise ValueError(
                f"Resolved recovery weights must sum to 1.0 within 1e-4 (got {weight_sum:.6f})"
            )
        return self


class LabSimulateRequest(BaseModel):
    """Request payload for `POST /v1/lab/simulate` (enforces <= 90-day window)."""

    model_config = ConfigDict(extra="forbid")

    device_id: str = Field(..., min_length=1, max_length=64)
    start_day: date
    end_day: date
    tz_offset_min: int | None = Field(default=None, ge=-840, le=840)
    formula_version: str | None = None
    params: LabParamOverrides = Field(default_factory=LabParamOverrides)

    @model_validator(mode="after")
    def _validate_window(self) -> "LabSimulateRequest":
        if self.end_day < self.start_day:
            raise ValueError("end_day must be on or after start_day")
        days_count = (self.end_day - self.start_day).days + 1
        if days_count > LAB_MAX_WINDOW_DAYS:
            raise ValueError(
                f"Simulation window cannot exceed {LAB_MAX_WINDOW_DAYS} days (requested {days_count})"
            )
        return self


class LabResolvedParams(BaseModel):
    """Fully resolved Wave A parameter set used for a simulation run."""

    half_life_nights: float
    winsor_sigma: float
    t_ref: float
    srpe_scale_c: float
    recovery_weight_hrv: float
    recovery_weight_rhr: float
    recovery_weight_sleep: float
    hdcza_p10_multiplier: float
    hdcza_threshold_deg: float | None = None


class LabDaySnapshot(BaseModel):
    """Compact daily metrics snapshot for either production or candidate run."""

    avg_hrv: float | None = None
    ln_rmssd: float | None = None
    resting_hr: float | None = None
    total_sleep_min: float | None = None
    sleep_efficiency_pct: float | None = None
    recovery: float | None = None
    recovery_band: str | None = None
    strain: float
    trimp: float
    hybrid_load: float
    srpe_load_au: float
    confidence: str
    calibrating: bool
    provisional: bool
    baseline_stale: bool
    hrmax_used: float
    resp_rate_bpm: float | None = None
    skin_temp_dev_z: float | None = None
    calories_kcal: float | None = None
    hybrid_steps: int | None = None
    spo2_pct: float | None = None
    spo2_status: str | None = None


class LabDayDeltas(BaseModel):
    """Signed daily deltas (`candidate - production`; `None` if either side is `None`)."""

    avg_hrv: float | None = None
    resting_hr: float | None = None
    total_sleep_min: float | None = None
    recovery: float | None = None
    strain: float | None = None
    hybrid_load: float | None = None


class LabDayComparison(BaseModel):
    day: date
    production: LabDaySnapshot
    candidate: LabDaySnapshot
    deltas: LabDayDeltas
    recovery_band_changed: bool


class LabMetricDeltaSummary(BaseModel):
    mean_delta: float | None = None
    mean_abs_delta: float | None = None
    max_abs_delta: float | None = None
    days_with_delta: int = 0


class LabSummaryDeltas(BaseModel):
    days_compared: int
    recovery_band_changes_count: int
    avg_hrv: LabMetricDeltaSummary
    resting_hr: LabMetricDeltaSummary
    total_sleep_min: LabMetricDeltaSummary
    recovery: LabMetricDeltaSummary
    strain: LabMetricDeltaSummary
    hybrid_load: LabMetricDeltaSummary


class LabSimulateResponse(BaseModel):
    device_id: str
    formula_version: str
    start_day: date
    end_day: date
    days_count: int
    warmup_start_day: date
    production_params: LabResolvedParams
    candidate_params: LabResolvedParams
    days: list[LabDayComparison]
    summary_deltas: LabSummaryDeltas


def resolve_candidate_params(overrides: LabParamOverrides) -> AnalysisParams:
    """Resolve optional user overrides onto production Wave A defaults."""
    base = AnalysisParams()
    return AnalysisParams(
        half_life_nights=(
            base.half_life_nights
            if overrides.half_life_nights is None
            else float(overrides.half_life_nights)
        ),
        winsor_sigma=(
            base.winsor_sigma
            if overrides.winsor_sigma is None
            else float(overrides.winsor_sigma)
        ),
        t_ref=base.t_ref if overrides.t_ref is None else float(overrides.t_ref),
        srpe_scale_c=(
            base.srpe_scale_c
            if overrides.srpe_scale_c is None
            else float(overrides.srpe_scale_c)
        ),
        recovery_weight_hrv=(
            base.recovery_weight_hrv
            if overrides.recovery_weight_hrv is None
            else float(overrides.recovery_weight_hrv)
        ),
        recovery_weight_rhr=(
            base.recovery_weight_rhr
            if overrides.recovery_weight_rhr is None
            else float(overrides.recovery_weight_rhr)
        ),
        recovery_weight_sleep=(
            base.recovery_weight_sleep
            if overrides.recovery_weight_sleep is None
            else float(overrides.recovery_weight_sleep)
        ),
        hdcza_p10_multiplier=(
            base.hdcza_p10_multiplier
            if overrides.hdcza_p10_multiplier is None
            else float(overrides.hdcza_p10_multiplier)
        ),
        hdcza_threshold_deg=(
            base.hdcza_threshold_deg
            if overrides.hdcza_threshold_deg is None
            else float(overrides.hdcza_threshold_deg)
        ),
    )


def _params_to_model(params: AnalysisParams) -> LabResolvedParams:
    return LabResolvedParams(
        half_life_nights=params.half_life_nights,
        winsor_sigma=params.winsor_sigma,
        t_ref=params.t_ref,
        srpe_scale_c=params.srpe_scale_c,
        recovery_weight_hrv=params.recovery_weight_hrv,
        recovery_weight_rhr=params.recovery_weight_rhr,
        recovery_weight_sleep=params.recovery_weight_sleep,
        hdcza_p10_multiplier=params.hdcza_p10_multiplier,
        hdcza_threshold_deg=params.hdcza_threshold_deg,
    )


def _day_output_to_snapshot(day_out: DailyComputationOutput) -> LabDaySnapshot:
    return LabDaySnapshot(
        avg_hrv=day_out.hrv_rmssd_ms,
        ln_rmssd=day_out.ln_rmssd,
        resting_hr=day_out.rhr_bpm,
        total_sleep_min=day_out.total_sleep_min,
        sleep_efficiency_pct=day_out.sleep_efficiency_pct,
        recovery=day_out.recovery_score,
        recovery_band=day_out.recovery_band,
        strain=day_out.day_strain,
        trimp=day_out.trimp_day,
        hybrid_load=day_out.hybrid_load,
        srpe_load_au=day_out.srpe_load_au,
        confidence=day_out.confidence,
        calibrating=day_out.calibrating,
        provisional=day_out.provisional,
        baseline_stale=day_out.baseline_stale,
        hrmax_used=day_out.hrmax_used,
        resp_rate_bpm=day_out.resp_rate_bpm,
        skin_temp_dev_z=day_out.skin_temp_dev_z,
        calories_kcal=day_out.calories_kcal,
        hybrid_steps=day_out.hybrid_steps,
        spo2_pct=day_out.spo2_pct,
        spo2_status=(
            "observational_unvalidated" if day_out.spo2_pct is not None else None
        ),
    )


def _signed_delta(prod_val: float | None, cand_val: float | None) -> float | None:
    if prod_val is None or cand_val is None:
        return None
    return float(cand_val - prod_val)


def _aggregate_metric_deltas(values: list[float | None]) -> LabMetricDeltaSummary:
    valid = [v for v in values if v is not None]
    if not valid:
        return LabMetricDeltaSummary(
            mean_delta=None,
            mean_abs_delta=None,
            max_abs_delta=None,
            days_with_delta=0,
        )
    abs_vals = [abs(v) for v in valid]
    return LabMetricDeltaSummary(
        mean_delta=sum(valid) / len(valid),
        mean_abs_delta=sum(abs_vals) / len(abs_vals),
        max_abs_delta=max(abs_vals),
        days_with_delta=len(valid),
    )


def run_lab_simulation(
    store: StoreProtocol,
    req: LabSimulateRequest,
) -> LabSimulateResponse:
    """Run an isolated in-memory A/B comparison on a read-only raw snapshot (zero writes)."""
    fv = req.formula_version or FORMULA_VERSION
    prod_params = AnalysisParams()
    cand_params = resolve_candidate_params(req.params)

    with store.open_recompute_stream(
        device_id=req.device_id,
        start_day=req.start_day,
        end_day=req.end_day,
        warmup_days=LAB_WARMUP_DAYS,
        tz_offset_min=req.tz_offset_min,
    ) as (stream_meta, raw_loader):
        prod_result, cand_result = recompute_streamed_multi(
            start_day=req.start_day,
            end_day=req.end_day,
            eval_start_day=stream_meta.eval_start_day,
            raw_loader=raw_loader,
            params_list=[prod_params, cand_params],
            manual_workouts=stream_meta.manual_workouts,
            user_profile_history=stream_meta.user_profile_history,
            tz_spans=stream_meta.tz_spans,
            default_tz_name=DEFAULT_TZ_NAME,
            as_of_ts=stream_meta.as_of_ts,
            formula_version=fv,
            pedometer_buckets=stream_meta.pedometer_buckets,
        )
        warmup_start_day = stream_meta.warmup_start_day

    comparisons: list[LabDayComparison] = []
    band_changes = 0
    metric_deltas: dict[str, list[float | None]] = {
        "avg_hrv": [],
        "resting_hr": [],
        "total_sleep_min": [],
        "recovery": [],
        "strain": [],
        "hybrid_load": [],
    }

    for prod_day, cand_day in zip(prod_result.days, cand_result.days):
        prod_snap = _day_output_to_snapshot(prod_day)
        cand_snap = _day_output_to_snapshot(cand_day)
        deltas = LabDayDeltas(
            avg_hrv=_signed_delta(prod_snap.avg_hrv, cand_snap.avg_hrv),
            resting_hr=_signed_delta(prod_snap.resting_hr, cand_snap.resting_hr),
            total_sleep_min=_signed_delta(prod_snap.total_sleep_min, cand_snap.total_sleep_min),
            recovery=_signed_delta(prod_snap.recovery, cand_snap.recovery),
            strain=_signed_delta(prod_snap.strain, cand_snap.strain),
            hybrid_load=_signed_delta(prod_snap.hybrid_load, cand_snap.hybrid_load),
        )
        band_changed = prod_snap.recovery_band != cand_snap.recovery_band
        if band_changed:
            band_changes += 1

        metric_deltas["avg_hrv"].append(deltas.avg_hrv)
        metric_deltas["resting_hr"].append(deltas.resting_hr)
        metric_deltas["total_sleep_min"].append(deltas.total_sleep_min)
        metric_deltas["recovery"].append(deltas.recovery)
        metric_deltas["strain"].append(deltas.strain)
        metric_deltas["hybrid_load"].append(deltas.hybrid_load)

        comparisons.append(
            LabDayComparison(
                day=prod_day.biometric_day,
                production=prod_snap,
                candidate=cand_snap,
                deltas=deltas,
                recovery_band_changed=band_changed,
            )
        )

    summary_deltas = LabSummaryDeltas(
        days_compared=len(comparisons),
        recovery_band_changes_count=band_changes,
        avg_hrv=_aggregate_metric_deltas(metric_deltas["avg_hrv"]),
        resting_hr=_aggregate_metric_deltas(metric_deltas["resting_hr"]),
        total_sleep_min=_aggregate_metric_deltas(metric_deltas["total_sleep_min"]),
        recovery=_aggregate_metric_deltas(metric_deltas["recovery"]),
        strain=_aggregate_metric_deltas(metric_deltas["strain"]),
        hybrid_load=_aggregate_metric_deltas(metric_deltas["hybrid_load"]),
    )

    return LabSimulateResponse(
        device_id=req.device_id,
        formula_version=fv,
        start_day=req.start_day,
        end_day=req.end_day,
        days_count=len(comparisons),
        warmup_start_day=warmup_start_day,
        production_params=_params_to_model(prod_params),
        candidate_params=_params_to_model(cand_params),
        days=comparisons,
        summary_deltas=summary_deltas,
    )
