-- 001_initial_schema.sql
-- Initial TimescaleDB schema for personal WHOOP 4.0 biometrics system.
-- All raw streams are append-only/idempotent; all derived tables are keyed by
-- `formula_version` so historical recomputation and lab comparisons never
-- overwrite immutable raw data.

CREATE EXTENSION IF NOT EXISTS timescaledb;

-- Registered WHOOP devices
CREATE TABLE IF NOT EXISTS devices (
    device_id        TEXT PRIMARY KEY,
    mac              TEXT,
    name             TEXT,
    firmware_version TEXT,
    first_seen       TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen        TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Immutable raw frame archive index (actual binary frames live append-only on disk)
CREATE TABLE IF NOT EXISTS raw_batches (
    batch_id         TEXT PRIMARY KEY,
    device_id        TEXT NOT NULL REFERENCES devices(device_id),
    received_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    device_clock_ref BIGINT NOT NULL,
    wall_clock_ref   TIMESTAMPTZ NOT NULL,
    start_ts         TIMESTAMPTZ,
    end_ts           TIMESTAMPTZ,
    packet_count     INTEGER NOT NULL,
    file_path        TEXT NOT NULL,
    sha256           TEXT NOT NULL,
    byte_size        BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS raw_batches_device_time_idx
    ON raw_batches (device_id, start_ts);

-- ── Decoded raw time-series streams (TimescaleDB hypertables) ─────────────────

CREATE TABLE IF NOT EXISTS hr_samples (
    device_id TEXT NOT NULL,
    ts        TIMESTAMPTZ NOT NULL,
    bpm       SMALLINT NOT NULL,
    PRIMARY KEY (device_id, ts)
);
SELECT create_hypertable('hr_samples', 'ts', if_not_exists => TRUE);

CREATE TABLE IF NOT EXISTS rr_intervals (
    device_id TEXT NOT NULL,
    ts        TIMESTAMPTZ NOT NULL,
    seq       SMALLINT NOT NULL DEFAULT 0,
    rr_ms     INTEGER NOT NULL,
    PRIMARY KEY (device_id, ts, seq)
);
SELECT create_hypertable('rr_intervals', 'ts', if_not_exists => TRUE);

CREATE TABLE IF NOT EXISTS spo2_samples (
    device_id TEXT NOT NULL,
    ts        TIMESTAMPTZ NOT NULL,
    red       INTEGER NOT NULL,
    ir        INTEGER NOT NULL,
    PRIMARY KEY (device_id, ts)
);
SELECT create_hypertable('spo2_samples', 'ts', if_not_exists => TRUE);

CREATE TABLE IF NOT EXISTS skin_temp_samples (
    device_id TEXT NOT NULL,
    ts        TIMESTAMPTZ NOT NULL,
    raw       INTEGER NOT NULL,
    PRIMARY KEY (device_id, ts)
);
SELECT create_hypertable('skin_temp_samples', 'ts', if_not_exists => TRUE);

CREATE TABLE IF NOT EXISTS resp_samples (
    device_id TEXT NOT NULL,
    ts        TIMESTAMPTZ NOT NULL,
    raw       INTEGER NOT NULL,
    PRIMARY KEY (device_id, ts)
);
SELECT create_hypertable('resp_samples', 'ts', if_not_exists => TRUE);

CREATE TABLE IF NOT EXISTS gravity_samples (
    device_id TEXT NOT NULL,
    ts        TIMESTAMPTZ NOT NULL,
    x         REAL NOT NULL,
    y         REAL NOT NULL,
    z         REAL NOT NULL,
    PRIMARY KEY (device_id, ts)
);
SELECT create_hypertable('gravity_samples', 'ts', if_not_exists => TRUE);

CREATE TABLE IF NOT EXISTS battery_samples (
    device_id TEXT NOT NULL,
    ts        TIMESTAMPTZ NOT NULL,
    soc       REAL,
    mv        INTEGER,
    charging  BOOLEAN,
    PRIMARY KEY (device_id, ts)
);
SELECT create_hypertable('battery_samples', 'ts', if_not_exists => TRUE);

CREATE TABLE IF NOT EXISTS device_events (
    device_id TEXT NOT NULL,
    ts        TIMESTAMPTZ NOT NULL,
    kind      TEXT NOT NULL,
    payload   JSONB,
    PRIMARY KEY (device_id, ts, kind)
);
SELECT create_hypertable('device_events', 'ts', if_not_exists => TRUE);

-- iPhone CoreMotion pedometer buckets (foundation for hybrid steps in Gate 4)
CREATE TABLE IF NOT EXISTS ios_pedometer_buckets (
    device_id  TEXT NOT NULL,
    start_ts   TIMESTAMPTZ NOT NULL,
    end_ts     TIMESTAMPTZ NOT NULL,
    steps      INTEGER NOT NULL CHECK (steps >= 0),
    distance_m REAL,
    source     TEXT NOT NULL DEFAULT 'iphone_coremotion',
    PRIMARY KEY (device_id, start_ts, source)
);
SELECT create_hypertable('ios_pedometer_buckets', 'start_ts', if_not_exists => TRUE);

-- ── Temporal user profile & manual workouts ───────────────────────────────────

CREATE TABLE IF NOT EXISTS user_profile_history (
    id             BIGSERIAL PRIMARY KEY,
    device_id      TEXT NOT NULL REFERENCES devices(device_id),
    effective_from TIMESTAMPTZ NOT NULL,
    height_cm      REAL,
    weight_kg      REAL,
    birth_date     DATE,
    sex            TEXT,
    hrmax_override REAL,
    notes          TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS user_profile_history_device_eff_idx
    ON user_profile_history (device_id, effective_from DESC);

CREATE TABLE IF NOT EXISTS manual_workouts (
    workout_id TEXT PRIMARY KEY,
    device_id  TEXT NOT NULL REFERENCES devices(device_id),
    category   TEXT NOT NULL,
    start_ts   TIMESTAMPTZ NOT NULL,
    end_ts     TIMESTAMPTZ NOT NULL,
    srpe       SMALLINT CHECK (srpe IS NULL OR (srpe BETWEEN 1 AND 10)),
    tags       TEXT[] NOT NULL DEFAULT '{}',
    notes      TEXT,
    hrmax_used REAL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (end_ts > start_ts)
);
CREATE INDEX IF NOT EXISTS manual_workouts_device_time_idx
    ON manual_workouts (device_id, start_ts DESC);

-- ── Versioned derived tables (single source of truth in Python) ───────────────

CREATE TABLE IF NOT EXISTS derived_sleep_sessions (
    device_id       TEXT NOT NULL,
    start_ts        TIMESTAMPTZ NOT NULL,
    formula_version TEXT NOT NULL,
    end_ts          TIMESTAMPTZ NOT NULL,
    efficiency      REAL,
    resting_hr      REAL,
    avg_hrv         REAL,
    stages          JSONB,
    computed_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (device_id, start_ts, formula_version)
);

CREATE TABLE IF NOT EXISTS derived_daily_metrics (
    device_id         TEXT NOT NULL,
    day               DATE NOT NULL,
    formula_version   TEXT NOT NULL,
    total_sleep_min   REAL,
    efficiency        REAL,
    deep_min          REAL,
    rem_min           REAL,
    light_min         REAL,
    disturbances      INTEGER,
    sleep_consistency REAL,
    resting_hr        REAL,
    avg_hrv           REAL,
    recovery          REAL,
    strain            REAL,
    hybrid_load       REAL,
    hybrid_steps      INTEGER,
    calories_kcal     REAL,
    spo2_pct          REAL,
    skin_temp_dev_c   REAL,
    resp_rate_bpm     REAL,
    sleep_start       TIMESTAMPTZ,
    sleep_end         TIMESTAMPTZ,
    metadata          JSONB,
    computed_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (device_id, day, formula_version)
);

CREATE TABLE IF NOT EXISTS derived_workout_metrics (
    workout_id      TEXT NOT NULL REFERENCES manual_workouts(workout_id) ON DELETE CASCADE,
    formula_version TEXT NOT NULL,
    avg_hr          REAL,
    peak_hr         SMALLINT,
    strain          REAL,
    srpe_load       REAL,
    hybrid_load     REAL,
    calories_kcal   REAL,
    hrr_1min        REAL,
    hrr_2min        REAL,
    zone_time_pct   JSONB,
    hrmax_used      REAL,
    computed_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (workout_id, formula_version)
);
