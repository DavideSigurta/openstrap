-- 002_wave_a_metrics_schema.sql
-- Additive schema updates for Gate 4 Wave A scientific metrics (v1.0.0-rc1):
-- - Temporal profile target sleep duration & confirmed upward-only HRmax peaks
-- - Manual workout recovery protocol & UTC timezone offset for travel-safe Biometric Day
-- - Extended sleep, daily, and workout derived metadata/QC columns
-- - Auditable per-day `derived_baselines` table (zero-leakage EWMA + MAD snapshots)

-- 1. Temporal user profile & raw batch timezone extensions
ALTER TABLE user_profile_history
    ADD COLUMN IF NOT EXISTS sleep_target_min SMALLINT NOT NULL DEFAULT 450
        CHECK (sleep_target_min BETWEEN 240 AND 720);

CREATE UNIQUE INDEX IF NOT EXISTS idx_user_profile_device_effective_uniq
    ON user_profile_history (device_id, effective_from);

ALTER TABLE raw_batches
    ADD COLUMN IF NOT EXISTS tz_offset_min SMALLINT;

-- 2. Manual workouts extensions (HRR protocol + capture timezone offset + active duration)
ALTER TABLE manual_workouts
    ADD COLUMN IF NOT EXISTS recovery_protocol TEXT NOT NULL DEFAULT 'unknown'
        CHECK (recovery_protocol IN ('active', 'passive', 'unknown')),
    ADD COLUMN IF NOT EXISTS tz_offset_min SMALLINT,
    ADD COLUMN IF NOT EXISTS active_duration_s INTEGER
        CHECK (active_duration_s IS NULL OR active_duration_s > 0);

-- 3. Derived sleep sessions extensions (Biometric Day, naps, SPT/TST/WASO, QC coverage)
ALTER TABLE derived_sleep_sessions
    ADD COLUMN IF NOT EXISTS biometric_day   DATE,
    ADD COLUMN IF NOT EXISTS is_nap          BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS spt_min         REAL,
    ADD COLUMN IF NOT EXISTS tst_min         REAL,
    ADD COLUMN IF NOT EXISTS waso_min        REAL,
    ADD COLUMN IF NOT EXISTS coverage_pct    REAL,
    ADD COLUMN IF NOT EXISTS rr_coverage_pct REAL,
    ADD COLUMN IF NOT EXISTS unknown_min     REAL,
    ADD COLUMN IF NOT EXISTS metadata        JSONB;

CREATE INDEX IF NOT EXISTS derived_sleep_sessions_biometric_day_idx
    ON derived_sleep_sessions (device_id, biometric_day, formula_version);

-- 4. Derived daily metrics extensions (provisional strain, QC, ln(RMSSD), SRI, SJL, TRIMP, sRPE)
ALTER TABLE derived_daily_metrics
    ADD COLUMN IF NOT EXISTS provisional        BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS confidence         TEXT,
    ADD COLUMN IF NOT EXISTS baseline_stale     BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS rr_coverage_pct    REAL,
    ADD COLUMN IF NOT EXISTS sleep_coverage_pct REAL,
    ADD COLUMN IF NOT EXISTS worn_pct           REAL,
    ADD COLUMN IF NOT EXISTS ln_rmssd           REAL,
    ADD COLUMN IF NOT EXISTS trimp              REAL,
    ADD COLUMN IF NOT EXISTS srpe_load_au       REAL,
    ADD COLUMN IF NOT EXISTS sri                REAL,
    ADD COLUMN IF NOT EXISTS social_jetlag_min  REAL,
    ADD COLUMN IF NOT EXISTS tz_offset_min      SMALLINT;

-- 5. Derived workout metrics extensions (raw TRIMP, robust 30s peak HR, HRR protocol, >=85% HRmax)
ALTER TABLE derived_workout_metrics
    ADD COLUMN IF NOT EXISTS trimp                 REAL,
    ADD COLUMN IF NOT EXISTS robust_peak_hr        REAL,
    ADD COLUMN IF NOT EXISTS recovery_protocol     TEXT,
    ADD COLUMN IF NOT EXISTS time_above_85_hrmax_s INTEGER,
    ADD COLUMN IF NOT EXISTS metadata              JSONB;

-- 6. Auditable personal baselines table (one row per device, day, metric, formula_version)
CREATE TABLE IF NOT EXISTS derived_baselines (
    device_id       TEXT NOT NULL,
    day             DATE NOT NULL,
    metric_id       TEXT NOT NULL,
    formula_version TEXT NOT NULL,
    ewma_mean       REAL,
    mad_sigma       REAL,
    valid_nights    INTEGER NOT NULL DEFAULT 0,
    days_since_last INTEGER,
    confidence      TEXT NOT NULL DEFAULT 'calibrating',
    stale           BOOLEAN NOT NULL DEFAULT FALSE,
    computed_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (device_id, day, metric_id, formula_version)
);
