/**
 * TypeScript mirrors of backend Pydantic schemas (`src/backend/app/models.py`).
 */

export type AuthMethod = 'bearer' | 'tailscale' | 'cookie';

export interface AuthMeResponse {
  authenticated: boolean;
  auth_method: AuthMethod;
  user: string | null;
}

export interface AuthSessionResponse {
  authenticated: boolean;
  auth_method: 'cookie';
  expires_at: string;
}

export interface AuthLogoutResponse {
  authenticated: boolean;
  status: string;
}

export interface LatestBatteryResponse {
  ts: string;
  soc: number | null;
  mv: number | null;
  charging: boolean | null;
}

export interface DeviceSummaryResponse {
  device_id: string;
  mac: string | null;
  name: string | null;
  firmware_version: string | null;
  first_seen: string | null;
  last_seen: string | null;
  latest_battery: LatestBatteryResponse | null;
  latest_batch_received_at: string | null;
  latest_hr_ts: string | null;
  raw_batches_count: number;
  manual_workouts_count: number;
}

export interface DevicesListResponse {
  count: number;
  items: DeviceSummaryResponse[];
}

export interface DailySleepSessionResponse {
  start_ts: string;
  end_ts: string;
  biometric_day: string | null;
  is_nap: boolean;
  spt_min: number | null;
  tst_min: number | null;
  waso_min: number | null;
  efficiency: number | null;
  deep_min: number | null;
  rem_min: number | null;
  light_min: number | null;
  unknown_min: number | null;
  disturbances: number | null;
  coverage_pct: number | null;
  rr_coverage_pct: number | null;
  resting_hr: number | null;
  avg_hrv: number | null;
}

export interface DailyWorkoutSummaryResponse {
  workout_id: string;
  category: string;
  start_ts: string;
  end_ts: string;
  srpe: number | null;
  recovery_protocol: string;
  active_duration_s: number | null;
  tz_offset_min: number | null;
  tags: string[];
  notes: string | null;
  avg_hr: number | null;
  peak_hr: number | null;
  robust_peak_hr: number | null;
  trimp: number | null;
  strain: number | null;
  srpe_load: number | null;
  hybrid_load: number | null;
  calories_kcal?: number | null;
  hrr_1min: number | null;
  hrr_2min: number | null;
  time_above_85_hrmax_s: number | null;
  zone_time_pct: Record<string, number>;
  hrmax_used: number | null;
}

export interface DailyMetricsItemResponse {
  device_id: string;
  day: string;
  formula_version: string;
  tz_offset_min: number | null;
  provisional: boolean;
  calibrating: boolean;
  confidence: string | null;
  baseline_stale: boolean;
  worn_pct: number | null;
  recovery: number | null;
  recovery_band: string | null;
  resting_hr: number | null;
  avg_hrv: number | null;
  ln_rmssd: number | null;
  sleep_target_min: number | null;
  sleep_performance_pct: number | null;
  total_sleep_min: number | null;
  spt_min: number | null;
  waso_min: number | null;
  efficiency: number | null;
  deep_min: number | null;
  rem_min: number | null;
  light_min: number | null;
  disturbances: number | null;
  sleep_consistency: number | null;
  sri: number | null;
  social_jetlag_min: number | null;
  strain: number | null;
  trimp: number | null;
  hybrid_load: number | null;
  srpe_load_au: number | null;
  rr_coverage_pct: number | null;
  sleep_coverage_pct: number | null;
  resp_rate_bpm?: number | null;
  skin_temp_dev_z?: number | null;
  calories_kcal?: number | null;
  spo2_pct?: number | null;
  hybrid_steps?: number | null;
  sleep_start: string | null;
  sleep_end: string | null;
  metadata: Record<string, unknown>;
  sleep_sessions: DailySleepSessionResponse[];
  workouts: DailyWorkoutSummaryResponse[];
}

export interface DailyMetricsListResponse {
  device_id: string;
  formula_version: string;
  count: number;
  items: DailyMetricsItemResponse[];
}

export interface BaselineItemResponse {
  day: string;
  metric_id: string;
  ewma_mean: number | null;
  mad_sigma: number | null;
  valid_nights: number;
  days_since_last: number | null;
  confidence: string;
  stale: boolean;
  formula_version: string;
}

export interface BaselinesListResponse {
  device_id: string;
  formula_version: string;
  count: number;
  items: BaselineItemResponse[];
}

export interface HrIntradayPoint {
  ts: string;
  avg_bpm: number;
  min_bpm: number;
  max_bpm: number;
  sample_count: number;
}

export interface HrIntradayResponse {
  device_id: string;
  day: string;
  tz_offset_min: number;
  bucket_min: number;
  window_start_ts: string;
  window_end_ts: string;
  sample_count: number;
  coverage_pct: number;
  min_bpm: number | null;
  avg_bpm: number | null;
  max_bpm: number | null;
  points: HrIntradayPoint[];
}

export type SleepStageName = 'deep' | 'rem' | 'light' | 'wake' | 'unknown';

export interface SleepStageEpochResponse {
  ts: number;
  stage: string;
}

export interface SleepHrPointResponse {
  ts: string;
  avg_bpm: number;
  min_bpm: number;
  max_bpm: number;
}

export interface SleepDetailResponse extends DailySleepSessionResponse {
  device_id: string;
  formula_version: string;
  stages: SleepStageEpochResponse[];
  hr_series_1m: SleepHrPointResponse[];
  naps: DailySleepSessionResponse[];
}

export interface WorkoutsListResponse {
  device_id: string;
  formula_version: string;
  count: number;
  items: DailyWorkoutSummaryResponse[];
}

export type RecoveryProtocol = 'active' | 'passive' | 'unknown';

export interface ManualWorkoutRequest {
  workout_id?: string | null;
  device_id: string;
  category: string;
  start_ts: string;
  end_ts: string;
  srpe?: number | null;
  tags?: string[];
  notes?: string | null;
  hrmax_used?: number | null;
  tz_offset_min?: number | null;
  recovery_protocol?: RecoveryProtocol;
  active_duration_s?: number | null;
}

export interface ManualWorkoutResponse {
  workout_id: string;
  status: string;
  metrics: DailyWorkoutSummaryResponse | null;
  recomputed_start_day: string | null;
  recomputed_end_day: string | null;
}

export interface DeleteManualWorkoutResponse {
  workout_id: string;
  deleted: boolean;
  recomputed_day: string | null;
}

export interface WorkoutHrSampleResponse {
  ts: string;
  elapsed_s: number;
  bpm: number;
  phase: 'workout' | 'recovery';
}

export interface WorkoutSeriesResponse {
  workout: DailyWorkoutSummaryResponse;
  device_id: string;
  formula_version: string;
  calories_kcal?: number | null;
  post_window_s: number;
  sample_count: number;
  samples: WorkoutHrSampleResponse[];
}

export interface WorkoutHrPreviewResponse {
  device_id: string;
  start_ts: string;
  end_ts: string;
  duration_s: number;
  sample_count: number;
  expected_samples: number;
  coverage_pct: number;
  avg_hr: number | null;
  peak_hr: number | null;
  min_hr: number | null;
  has_hr_data: boolean;
}

export interface LabParamOverrides {
  half_life_nights?: number | null;
  winsor_sigma?: number | null;
  t_ref?: number | null;
  srpe_scale_c?: number | null;
  recovery_weight_hrv?: number | null;
  recovery_weight_rhr?: number | null;
  recovery_weight_sleep?: number | null;
  hdcza_p10_multiplier?: number | null;
  hdcza_threshold_deg?: number | null;
}

export interface LabSimulateRequest {
  device_id: string;
  start_day: string;
  end_day: string;
  tz_offset_min?: number | null;
  formula_version?: string | null;
  params?: LabParamOverrides;
}

export interface LabResolvedParams {
  half_life_nights: number;
  winsor_sigma: number;
  t_ref: number;
  srpe_scale_c: number;
  recovery_weight_hrv: number;
  recovery_weight_rhr: number;
  recovery_weight_sleep: number;
  hdcza_p10_multiplier: number;
  hdcza_threshold_deg: number | null;
}

export interface LabDaySnapshot {
  avg_hrv: number | null;
  ln_rmssd: number | null;
  resting_hr: number | null;
  total_sleep_min: number | null;
  sleep_efficiency_pct: number | null;
  recovery: number | null;
  recovery_band: string | null;
  strain: number;
  trimp: number;
  hybrid_load: number;
  srpe_load_au: number;
  confidence: string;
  calibrating: boolean;
  provisional: boolean;
  baseline_stale: boolean;
  hrmax_used: number;
  resp_rate_bpm?: number | null;
  skin_temp_dev_z?: number | null;
  calories_kcal?: number | null;
  spo2_pct?: number | null;
  spo2_status?: string | null;
  hybrid_steps?: number | null;
}

export interface LabDayDeltas {
  avg_hrv: number | null;
  resting_hr: number | null;
  total_sleep_min: number | null;
  recovery: number | null;
  strain: number | null;
  hybrid_load: number | null;
}

export interface LabDayComparison {
  day: string;
  production: LabDaySnapshot;
  candidate: LabDaySnapshot;
  deltas: LabDayDeltas;
  recovery_band_changed: boolean;
}

export interface LabMetricDeltaSummary {
  mean_delta: number | null;
  mean_abs_delta: number | null;
  max_abs_delta: number | null;
  days_with_delta: number;
}

export interface LabSummaryDeltas {
  days_compared: number;
  recovery_band_changes_count: number;
  avg_hrv: LabMetricDeltaSummary;
  resting_hr: LabMetricDeltaSummary;
  total_sleep_min: LabMetricDeltaSummary;
  recovery: LabMetricDeltaSummary;
  strain: LabMetricDeltaSummary;
  hybrid_load: LabMetricDeltaSummary;
}

export interface LabSimulateResponse {
  device_id: string;
  formula_version: string;
  start_day: string;
  end_day: string;
  days_count: number;
  warmup_start_day: string;
  production_params: LabResolvedParams;
  candidate_params: LabResolvedParams;
  days: LabDayComparison[];
  summary_deltas: LabSummaryDeltas;
}

export interface CoachBriefProfile {
  effective_from: string | null;
  hrmax_override: number | null;
  hrmax_used: number | null;
  sleep_target_min: number | null;
  height_cm: number | null;
  weight_kg: number | null;
  sex: string | null;
}

export interface CoachBriefBaseline {
  metric_id: string;
  unit: string;
  day: string | null;
  ewma_mean: number | null;
  mad_sigma: number | null;
  valid_nights: number;
  days_since_last: number | null;
  confidence: string;
  stale: boolean;
  latest_day: string | null;
  latest_value: number | null;
  delta: number | null;
  z_score: number | null;
}

export interface CoachBriefDailyItem {
  day: string;
  resting_hr_bpm: number | null;
  avg_hrv_ms: number | null;
  ln_rmssd: number | null;
  recovery_pct: number | null;
  recovery_band: string | null;
  total_sleep_min: number | null;
  sleep_efficiency_pct: number | null;
  deep_sleep_min: number | null;
  rem_sleep_min: number | null;
  light_sleep_min: number | null;
  waso_min: number | null;
  sri: number | null;
  social_jetlag_min: number | null;
  strain: number | null;
  trimp: number | null;
  hybrid_load: number | null;
  srpe_load_au: number | null;
  confidence: string | null;
  calibrating: boolean;
  provisional: boolean;
  baseline_stale: boolean;
  worn_pct: number | null;
  rr_coverage_pct: number | null;
  sleep_coverage_pct: number | null;
}

export interface CoachBriefWorkoutItem {
  workout_id: string;
  day: string;
  category: string;
  start_ts: string;
  end_ts: string;
  active_duration_s: number | null;
  duration_min: number;
  avg_hr_bpm: number | null;
  peak_hr_bpm: number | null;
  zone_time_pct: Record<string, number>;
  trimp: number | null;
  strain: number | null;
  srpe: number | null;
  srpe_load_au: number | null;
  hybrid_load: number | null;
  hrr_1min_bpm: number | null;
  hrr_2min_bpm: number | null;
  time_above_85_hrmax_s: number | null;
  recovery_protocol: string;
  tags: string[];
  notes: string | null;
}

export interface CoachBriefResponse {
  generated_at: string;
  device_id: string;
  formula_version: string;
  window_days: number;
  start_day: string;
  end_day: string;
  days_present: number;
  workouts_count: number;
  units: Record<string, string>;
  profile: CoachBriefProfile;
  baselines: Record<string, CoachBriefBaseline>;
  daily: CoachBriefDailyItem[];
  workouts: CoachBriefWorkoutItem[];
}

export type ExportKind = 'daily' | 'workouts';
export type ExportFormat = 'json' | 'csv';

export interface ExportDownloadParams {
  deviceId: string;
  startDay?: string;
  endDay?: string;
  category?: string;
  tag?: string;
}

export interface ExportDownloadResult {
  blob: Blob;
  filename: string;
}

export interface UserProfileRequest {
  device_id: string;
  effective_from: string;
  birth_date?: string | null;
  sex?: string | null;
  height_cm?: number | null;
  weight_kg?: number | null;
  sleep_target_min: number;
  hrmax_override?: number | null;
  notes?: string | null;
}

export interface UserProfileResponse {
  device_id: string;
  effective_from: string;
  birth_date: string | null;
  sex: string | null;
  height_cm: number | null;
  weight_kg: number | null;
  sleep_target_min: number;
  hrmax_override: number | null;
  notes: string | null;
}

export interface UserProfileHistoryResponse {
  device_id: string;
  count: number;
  items: UserProfileResponse[];
}

export type TimeframeDays = 7 | 30 | 90;
