-- 003_wave_b_metrics_schema.sql
-- Additive schema updates for Wave B scientific metrics:
-- - Skin temperature deviation z-score on derived daily metrics
-- - Raw SpO2 u86 field extracted from HISTORICAL_DATA v12/v24 records

-- 1. Derived daily metrics extension (skin temperature deviation z-score)
ALTER TABLE derived_daily_metrics
    ADD COLUMN IF NOT EXISTS skin_temp_dev_z REAL;

-- 2. Raw SpO2 samples extension (u86 raw ADC field, populated by backfill)
ALTER TABLE spo2_samples
    ADD COLUMN IF NOT EXISTS raw_spo2_u86 SMALLINT;
