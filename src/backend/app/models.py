"""Pydantic request/response models for ingest, auth, workout, profile, and Wave A/Gate 5 metrics APIs."""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, Field, field_validator, model_validator


class AuthSessionRequest(BaseModel):
    token: str = Field(..., min_length=1, max_length=512)


class AuthSessionResponse(BaseModel):
    authenticated: bool = True
    auth_method: Literal["cookie"] = "cookie"
    expires_at: datetime


class AuthLogoutResponse(BaseModel):
    authenticated: bool = False
    status: str = "logged_out"


class AuthMeResponse(BaseModel):
    authenticated: bool = True
    auth_method: Literal["bearer", "tailscale", "cookie"]
    user: str | None = None


class RawBatchRequest(BaseModel):
    batch_id: str = Field(..., min_length=1, max_length=128)
    device_id: str = Field(..., min_length=1, max_length=64)
    device_clock_ref: int = Field(..., ge=0, le=4_102_444_800)
    wall_clock_ref: AwareDatetime
    frames_b64: list[str] = Field(default_factory=list, max_length=100_000)
    firmware_version: str | None = None
    mac: str | None = None
    device_name: str | None = None
    tz_offset_min: int | None = Field(default=None, ge=-840, le=840)


class RawBatchResponse(BaseModel):
    batch_id: str
    duplicate: bool
    packet_count: int
    sha256: str
    byte_size: int
    file_path: str


class RawBulkBatchResult(BaseModel):
    batch_id: str
    status: Literal["ok", "duplicate", "error", "transient_error"]
    frames_received: int = 0
    streams_written: int = 0
    error: str | None = None


class RawBulkIngestResponse(BaseModel):
    status: str = "ok"
    accepted: int
    duplicates: int
    errors: int
    results: list[RawBulkBatchResult]


class PedometerBucketIn(BaseModel):
    start_ts: AwareDatetime
    end_ts: AwareDatetime
    steps: int = Field(..., ge=0)
    distance_m: float | None = Field(default=None, ge=0)
    source: str = Field(default="iphone_coremotion", min_length=1, max_length=64)

    @model_validator(mode="after")
    def _validate_window(self) -> "PedometerBucketIn":
        if self.end_ts <= self.start_ts:
            raise ValueError("end_ts must be strictly after start_ts")
        return self


class PedometerIngestRequest(BaseModel):
    device_id: str = Field(..., min_length=1, max_length=64)
    buckets: list[PedometerBucketIn] = Field(default_factory=list, max_length=2000)
    tz_offset_min: int | None = Field(default=None, ge=-840, le=840)


class PedometerIngestResponse(BaseModel):
    status: str = "ok"
    device_id: str
    upserted: int


class DiagnosticFlightEventIn(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=128)
    client_event_id: int = Field(..., ge=0)
    ts: datetime
    ring: str = Field(..., min_length=1, max_length=64)
    level: Literal["debug", "info", "warn", "error"]
    event: str = Field(..., min_length=1, max_length=128)
    detail: str | None = Field(default=None, max_length=4000)
    state_json: dict[str, Any] | None = None

    @field_validator("state_json")
    @classmethod
    def _validate_state_json(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is not None and len(value) > 64:
            raise ValueError("state_json cannot contain more than 64 top-level keys")
        return value

    @field_validator("ts", mode="before")
    @classmethod
    def _parse_ts(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("ts must be epoch seconds or an ISO-8601 timestamp")
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        return value

    @field_validator("ts", mode="after")
    @classmethod
    def _ensure_ts_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value


class DiagnosticsIngestRequest(BaseModel):
    device_id: str = Field(..., min_length=1, max_length=64)
    events: list[DiagnosticFlightEventIn] = Field(..., max_length=500)


class DiagnosticsIngestResponse(BaseModel):
    accepted: int
    duplicates: int
    pruned: int


class DailySleepSessionResponse(BaseModel):
    start_ts: datetime
    end_ts: datetime
    biometric_day: date | None = None
    is_nap: bool = False
    spt_min: float | None = None
    tst_min: float | None = None
    waso_min: float | None = None
    efficiency: float | None = None
    deep_min: float | None = None
    rem_min: float | None = None
    light_min: float | None = None
    unknown_min: float | None = None
    disturbances: int | None = None
    coverage_pct: float | None = None
    rr_coverage_pct: float | None = None
    resting_hr: float | None = None
    avg_hrv: float | None = None


class DailyWorkoutSummaryResponse(BaseModel):
    workout_id: str
    category: str
    start_ts: datetime
    end_ts: datetime
    srpe: int | None = None
    recovery_protocol: str = "unknown"
    active_duration_s: int | None = None
    tz_offset_min: int | None = None
    tags: list[str] = Field(default_factory=list)
    notes: str | None = None
    avg_hr: float | None = None
    peak_hr: int | None = None
    robust_peak_hr: float | None = None
    trimp: float | None = None
    strain: float | None = None
    srpe_load: float | None = None
    hybrid_load: float | None = None
    calories_kcal: float | None = None
    hrr_1min: float | None = None
    hrr_2min: float | None = None
    time_above_85_hrmax_s: int | None = None
    zone_time_pct: dict[str, float] = Field(default_factory=dict)
    hrmax_used: float | None = None


class ManualWorkoutRequest(BaseModel):
    workout_id: str | None = Field(default=None, min_length=1, max_length=128)
    device_id: str = Field(..., min_length=1, max_length=64)
    category: str = Field(..., min_length=1, max_length=64)
    start_ts: AwareDatetime
    end_ts: AwareDatetime
    srpe: int | None = Field(default=None, ge=1, le=10)
    tags: list[str] = Field(default_factory=list, max_length=32)
    notes: str | None = Field(default=None, max_length=2000)
    hrmax_used: float | None = Field(default=None, gt=80, lt=240)
    tz_offset_min: int | None = Field(default=None, ge=-840, le=840)
    recovery_protocol: Literal["active", "passive", "unknown"] = "unknown"
    active_duration_s: int | None = Field(default=None, gt=0)

    @field_validator("tags")
    @classmethod
    def _validate_tags(cls, value: list[str]) -> list[str]:
        for tag in value:
            if len(tag) > 64:
                raise ValueError("each workout tag must be at most 64 characters")
        return value

    @model_validator(mode="after")
    def _validate_window(self) -> "ManualWorkoutRequest":
        if self.end_ts <= self.start_ts:
            raise ValueError("end_ts must be strictly after start_ts")
        total_s = int((self.end_ts - self.start_ts).total_seconds())
        if total_s > 48 * 3600:
            raise ValueError("workout duration cannot exceed 48 hours")
        if self.active_duration_s is not None:
            if total_s < 1:
                raise ValueError("workout duration must be at least 1 second when active_duration_s is set")
            if self.active_duration_s > total_s:
                self.active_duration_s = total_s
        return self


class ManualWorkoutResponse(BaseModel):
    workout_id: str
    status: str
    metrics: DailyWorkoutSummaryResponse | None = None
    recomputed_start_day: date | None = None
    recomputed_end_day: date | None = None


class DeleteManualWorkoutResponse(BaseModel):
    workout_id: str
    deleted: bool
    recomputed_day: date | None = None


class UserProfileRequest(BaseModel):
    device_id: str = Field(..., min_length=1, max_length=64)
    effective_from: date = Field(default_factory=lambda: datetime.now(timezone.utc).date())
    birth_date: date | None = None
    sex: str | None = Field(default=None, max_length=32)
    height_cm: float | None = Field(default=None, gt=0, lt=300)
    weight_kg: float | None = Field(default=None, gt=0, lt=500)
    sleep_target_min: int = Field(default=450, ge=240, le=720)
    hrmax_override: float | None = Field(default=None, gt=0, le=260)
    notes: str | None = Field(default=None, max_length=2000)


class UserProfileResponse(BaseModel):
    device_id: str
    effective_from: date
    birth_date: date | None = None
    sex: str | None = None
    height_cm: float | None = None
    weight_kg: float | None = None
    sleep_target_min: int
    hrmax_override: float | None = None
    notes: str | None = None


class UserProfileHistoryResponse(BaseModel):
    device_id: str
    count: int
    items: list[UserProfileResponse]


class RecomputeRequest(BaseModel):
    device_id: str = Field(..., min_length=1, max_length=64)
    start_day: date | None = None
    end_day: date | None = None
    formula_version: str | None = None
    tz_offset_min: int | None = Field(default=None, ge=-840, le=840)

    @model_validator(mode="after")
    def _validate_range(self) -> "RecomputeRequest":
        if self.start_day is not None and self.end_day is not None:
            if self.end_day < self.start_day:
                raise ValueError("end_day must be on or after start_day")
            if (self.end_day - self.start_day).days > 366:
                raise ValueError("recompute date span cannot exceed 366 days")
        return self


class RecomputeResponse(BaseModel):
    device_id: str
    formula_version: str
    days_recomputed: int
    start_day: date | None = None
    end_day: date | None = None
    sleep_sessions_written: int
    workouts_written: int


class DailyMetricsItemResponse(BaseModel):
    device_id: str
    day: date
    formula_version: str
    tz_offset_min: int | None = None
    provisional: bool = False
    calibrating: bool = False
    confidence: str | None = None
    baseline_stale: bool = False
    worn_pct: float | None = None
    recovery: float | None = None
    recovery_band: str | None = None
    resting_hr: float | None = None
    avg_hrv: float | None = None
    ln_rmssd: float | None = None
    sleep_target_min: int | None = None
    sleep_performance_pct: float | None = None
    total_sleep_min: float | None = None
    spt_min: float | None = None
    waso_min: float | None = None
    efficiency: float | None = None
    deep_min: float | None = None
    rem_min: float | None = None
    light_min: float | None = None
    disturbances: int | None = None
    sleep_consistency: float | None = None
    sri: float | None = None
    social_jetlag_min: float | None = None
    strain: float | None = None
    trimp: float | None = None
    hybrid_load: float | None = None
    srpe_load_au: float | None = None
    rr_coverage_pct: float | None = None
    sleep_coverage_pct: float | None = None
    resp_rate_bpm: float | None = None
    skin_temp_dev_z: float | None = None
    calories_kcal: float | None = None
    spo2_pct: float | None = None
    hybrid_steps: int | None = None
    sleep_start: datetime | None = None
    sleep_end: datetime | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    sleep_sessions: list[DailySleepSessionResponse] = Field(default_factory=list)
    workouts: list[DailyWorkoutSummaryResponse] = Field(default_factory=list)


class DailyMetricsListResponse(BaseModel):
    device_id: str
    formula_version: str
    count: int
    items: list[DailyMetricsItemResponse]


class LatestBatteryResponse(BaseModel):
    ts: datetime
    soc: float | None = None
    mv: int | None = None
    charging: bool | None = None


class DeviceSummaryResponse(BaseModel):
    device_id: str
    mac: str | None = None
    name: str | None = None
    firmware_version: str | None = None
    first_seen: datetime | None = None
    last_seen: datetime | None = None
    latest_battery: LatestBatteryResponse | None = None
    latest_batch_received_at: datetime | None = None
    latest_hr_ts: datetime | None = None
    raw_batches_count: int = 0
    manual_workouts_count: int = 0


class DevicesListResponse(BaseModel):
    count: int
    items: list[DeviceSummaryResponse]


class BaselineItemResponse(BaseModel):
    day: date
    metric_id: str
    ewma_mean: float | None = None
    mad_sigma: float | None = None
    valid_nights: int
    days_since_last: int | None = None
    confidence: str
    stale: bool
    formula_version: str


class BaselinesListResponse(BaseModel):
    device_id: str
    formula_version: str
    count: int
    items: list[BaselineItemResponse]


class SleepStageEpochResponse(BaseModel):
    ts: int
    stage: str


class SleepHrPointResponse(BaseModel):
    ts: datetime
    avg_bpm: float
    min_bpm: float
    max_bpm: float


class SleepDetailResponse(DailySleepSessionResponse):
    device_id: str
    formula_version: str
    stages: list[SleepStageEpochResponse] = Field(default_factory=list)
    hr_series_1m: list[SleepHrPointResponse] = Field(default_factory=list)
    naps: list[DailySleepSessionResponse] = Field(default_factory=list)


class WorkoutsListResponse(BaseModel):
    device_id: str
    formula_version: str
    count: int
    items: list[DailyWorkoutSummaryResponse]


class WorkoutHrSampleResponse(BaseModel):
    ts: datetime
    elapsed_s: int
    bpm: float
    phase: Literal["workout", "recovery"]


class WorkoutSeriesResponse(BaseModel):
    workout: DailyWorkoutSummaryResponse
    device_id: str
    formula_version: str
    calories_kcal: float | None = None
    post_window_s: int
    sample_count: int
    samples: list[WorkoutHrSampleResponse]


class WorkoutHrPreviewResponse(BaseModel):
    device_id: str
    start_ts: datetime
    end_ts: datetime
    duration_s: int
    sample_count: int
    expected_samples: int
    coverage_pct: float
    avg_hr: float | None = None
    peak_hr: int | None = None
    min_hr: int | None = None
    has_hr_data: bool


class HrIntradayPointResponse(BaseModel):
    ts: datetime
    avg_bpm: float
    min_bpm: int
    max_bpm: int
    sample_count: int


class HrIntradayResponse(BaseModel):
    device_id: str
    day: date
    tz_offset_min: int
    bucket_min: int
    window_start_ts: datetime
    window_end_ts: datetime
    sample_count: int
    coverage_pct: float
    min_bpm: int | None = None
    avg_bpm: float | None = None
    max_bpm: int | None = None
    points: list[HrIntradayPointResponse] = Field(default_factory=list)
