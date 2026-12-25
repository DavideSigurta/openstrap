-- 004_client_flight_events.sql
-- Additive schema for iOS client flight-recorder diagnostics ingest:
-- - Bounded-retention client_flight_events table (idempotent by client event id)
-- - Indexes for per-device time range reads and global retention pruning

CREATE TABLE IF NOT EXISTS client_flight_events (
    id              BIGSERIAL PRIMARY KEY,
    device_id       TEXT NOT NULL,
    session_id      TEXT NOT NULL,
    client_event_id BIGINT NOT NULL,
    ts              TIMESTAMPTZ NOT NULL,
    received_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ring            TEXT NOT NULL,
    level           TEXT NOT NULL,
    event           TEXT NOT NULL,
    detail          TEXT,
    state_json      JSONB,
    UNIQUE (device_id, session_id, client_event_id)
);

CREATE INDEX IF NOT EXISTS idx_client_flight_events_device_ts
    ON client_flight_events (device_id, ts DESC);

CREATE INDEX IF NOT EXISTS idx_client_flight_events_ts
    ON client_flight_events (ts);
