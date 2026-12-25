"""Unit tests for Wave B Block B1 pure-Python analysis modules (`v1.1.0-rc1`)."""
from __future__ import annotations

from datetime import date, timedelta
import math

import numpy as np
import pytest

from app.analysis.baselines import SIGMA_FLOORS, BaselineTracker
from app.analysis.calories import (
    COMPENDIUM_2024_MET,
    compute_bmr_mifflin_st_jeor,
    compute_daily_calories,
    compute_workout_calories,
    ee_kcal_per_min_continuous,
    keytel_kcal_per_min,
)
from app.analysis.hrv import RRSample
from app.analysis.resp_rate import compute_nocturnal_resp_rate
from app.analysis.skin_temp import compute_nocturnal_skin_temp
from app.analysis.spo2 import compute_nocturnal_spo2
from app.analysis.streams import CompactRRStream, DenseHRStream


# ---------------------------------------------------------------------------
# Baselines sigma floors
# ---------------------------------------------------------------------------


def test_wave_b_sigma_floors_present_and_wave_a_unchanged():
    assert SIGMA_FLOORS["resp_rate"] == 0.5
    assert SIGMA_FLOORS["skin_temp"] == 8.0
    assert SIGMA_FLOORS["ln_rmssd"] == 0.08
    assert SIGMA_FLOORS["rhr"] == 1.5
    assert SIGMA_FLOORS["efficiency_spt"] == 3.0


# ---------------------------------------------------------------------------
# resp_rate
# ---------------------------------------------------------------------------


def _synthetic_rr(start_ts: int, duration_s: float, freq_bpm: float) -> list[RRSample]:
    samples: list[RRSample] = []
    t = 0.0
    seq = 0
    freq_hz = freq_bpm / 60.0
    while t < duration_s:
        rr_ms = 1000.0 * (1.0 + 0.08 * math.sin(2.0 * math.pi * freq_hz * t))
        samples.append(RRSample(start_ts + int(round(t)), seq, int(round(rr_ms))))
        seq += 1
        t += rr_ms / 1000.0
    return samples


def test_resp_rate_recovers_sinusoidal_16_bpm_within_tolerance():
    start = 1_700_000_000
    duration = 600
    rr = _synthetic_rr(start, duration, 16.0)
    hr = DenseHRStream(start, np.full(duration, 55.0, dtype=np.float32))
    res = compute_nocturnal_resp_rate(rr, hr, start, start + duration)
    assert res.resp_rate_bpm is not None
    assert abs(res.resp_rate_bpm - 16.0) <= 0.2
    assert res.valid_windows >= 10
    assert res.iqr_bpm is not None

    # CompactRRStream path must match the Sequence[RRSample] path.
    compact = CompactRRStream(
        np.asarray([r.ts for r in rr], dtype=np.int64),
        np.asarray([r.seq for r in rr], dtype=np.int16),
        np.asarray([r.rr_ms for r in rr], dtype=np.int32),
    )
    res_compact = compute_nocturnal_resp_rate(compact, hr, start, start + duration)
    assert res_compact == res


def test_resp_rate_rejects_pure_white_noise():
    start = 1_700_000_000
    duration = 600
    rng = np.random.default_rng(0)
    rr: list[RRSample] = []
    t = 0.0
    seq = 0
    while t < duration:
        rr_ms = float(rng.uniform(500.0, 1500.0))  # pure white noise, no RSA
        rr.append(RRSample(start + int(round(t)), seq, int(round(rr_ms))))
        seq += 1
        t += rr_ms / 1000.0
    hr = DenseHRStream(start, np.full(duration, 55.0, dtype=np.float32))
    res = compute_nocturnal_resp_rate(rr, hr, start, start + duration)
    assert res.resp_rate_bpm is None
    assert res.iqr_bpm is None
    assert res.valid_windows < 10


# ---------------------------------------------------------------------------
# skin_temp
# ---------------------------------------------------------------------------


def test_skin_temp_excludes_first_30_minutes():
    sleep_start = 1000
    ts = np.arange(sleep_start, sleep_start + 5400, dtype=np.int64)
    raw = np.full(5400, 1000.0, dtype=np.float64)
    raw[:1800] = 2000.0  # post-onset transient
    res = compute_nocturnal_skin_temp(ts, raw, sleep_start, sleep_start + 5400)
    assert res.valid_samples == 3600
    assert res.raw_median == pytest.approx(1000.0)


def test_skin_temp_brief_off_blanket_dip_invariance():
    sleep_start = 1000
    ts = np.arange(sleep_start, sleep_start + 7200, dtype=np.int64)
    flat = np.full(7200, 1000.0, dtype=np.float64)
    dipped = flat.copy()
    dipped[3600:3660] = 700.0  # 60-second arm-out dip
    res_flat = compute_nocturnal_skin_temp(ts, flat, sleep_start, sleep_start + 7200)
    res_dipped = compute_nocturnal_skin_temp(ts, dipped, sleep_start, sleep_start + 7200)
    assert res_dipped.raw_median == pytest.approx(res_flat.raw_median)
    assert res_dipped.raw_p75 == pytest.approx(res_flat.raw_p75)
    assert res_dipped.raw_iqr == pytest.approx(res_flat.raw_iqr)


def test_skin_temp_requires_3600_valid_samples():
    sleep_start = 1000
    ts = np.arange(sleep_start, sleep_start + 5399, dtype=np.int64)
    raw = np.full(5399, 1000.0, dtype=np.float64)
    res = compute_nocturnal_skin_temp(ts, raw, sleep_start, sleep_start + 5399)
    assert res.valid_samples == 3599
    assert res.raw_median is None
    assert res.raw_p75 is None
    assert res.raw_iqr is None

    # Unworn and non-positive samples are excluded too.
    ts2 = np.arange(sleep_start, sleep_start + 7200, dtype=np.int64)
    raw2 = np.full(7200, 1000.0, dtype=np.float64)
    raw2[2000:2100] = 0.0
    worn2 = np.ones(7200, dtype=bool)
    worn2[1800:2000] = False
    res2 = compute_nocturnal_skin_temp(
        ts2, raw2, sleep_start, sleep_start + 7200, worn_mask=worn2
    )
    # Excludes 1800 s transient + 200 unworn + 100 non-positive samples.
    assert res2.valid_samples == 7200 - 1800 - 200 - 100


def test_skin_temp_baseline_cold_start_and_plus_3sigma_shift():
    tracker = BaselineTracker("skin_temp")
    start_day = date(2026, 1, 1)
    for offset in range(4):
        snap = tracker.score(start_day + timedelta(days=offset), 1000.0)
        assert snap.z_score is None  # < 4 prior valid nights
        tracker.update(start_day + timedelta(days=offset), 1000.0)

    shifted_day = start_day + timedelta(days=4)
    snap_shift = tracker.score(shifted_day, 1024.0)  # +3 * 8.0 floor
    assert snap_shift.z_score == pytest.approx(3.0, abs=1e-12)
    assert snap_shift.mad_sigma == pytest.approx(8.0)

    resp_tracker = BaselineTracker("resp_rate")
    for offset in range(4):
        resp_tracker.update(start_day + timedelta(days=offset), 16.0)
    resp_snap = resp_tracker.score(shifted_day, 17.5)
    assert resp_snap.mad_sigma == pytest.approx(0.5)
    assert resp_snap.z_score == pytest.approx(3.0, abs=1e-12)


# ---------------------------------------------------------------------------
# calories
# ---------------------------------------------------------------------------


def _profile() -> tuple[float, float, float, str]:
    return 70.0, 175.0, 30.0, "M"


def test_calories_bmr_mifflin_and_missing_profile():
    bmr = compute_bmr_mifflin_st_jeor(*_profile())
    assert bmr == pytest.approx(1648.75)
    assert compute_bmr_mifflin_st_jeor(70.0, 175.0, 30.0, "F") == pytest.approx(
        10 * 70 + 6.25 * 175 - 5 * 30 - 161
    )
    assert compute_bmr_mifflin_st_jeor(70.0, 175.0, 30.0, "other") == pytest.approx(
        10 * 70 + 6.25 * 175 - 5 * 30 - 78
    )
    assert compute_bmr_mifflin_st_jeor(None, 175.0, 30.0, "M") is None
    assert compute_bmr_mifflin_st_jeor(70.0, None, 30.0, "M") is None
    assert compute_bmr_mifflin_st_jeor(70.0, 175.0, None, "M") is None
    assert compute_bmr_mifflin_st_jeor(0.0, 175.0, 30.0, "M") is None
    assert compute_bmr_mifflin_st_jeor(70.0, 175.0, -1.0, "M") is None


def test_calories_continuous_ramp_continuity_at_flex_hr():
    weight, height, age, sex = _profile()
    bmr_min = compute_bmr_mifflin_st_jeor(weight, height, age, sex) / 1440.0
    hrmax = 190.0
    ee_max = keytel_kcal_per_min(hrmax, weight, age, sex)
    hr_flex = 0.50 * hrmax
    ee_sed = 1.15 * bmr_min

    assert ee_kcal_per_min_continuous(hr_flex, bmr_min, hrmax, ee_max) == pytest.approx(ee_sed)
    assert ee_kcal_per_min_continuous(0.0, bmr_min, hrmax, ee_max) == pytest.approx(ee_sed)
    assert ee_kcal_per_min_continuous(hr_flex + 1e-9, bmr_min, hrmax, ee_max) == pytest.approx(
        ee_sed, abs=1e-7
    )
    assert ee_kcal_per_min_continuous(hrmax, bmr_min, hrmax, ee_max) == pytest.approx(
        max(ee_max, ee_sed)
    )
    above = ee_kcal_per_min_continuous(hrmax + 20.0, bmr_min, hrmax, ee_max)
    assert above == pytest.approx(max(ee_max, ee_sed))


def test_calories_strength_srpe_and_met_fallback():
    weight, height, age, sex = _profile()
    start = 1_000_000
    end = start + 3600
    no_hr = DenseHRStream(start, np.full(3600, np.nan, dtype=np.float32))

    res_none = compute_workout_calories(
        "strength", start, end, no_hr, weight, height, age, sex, 190.0, srpe=None
    )
    assert res_none.calories_kcal == pytest.approx(3.8 * 70.0 * 1.0)
    assert res_none.calories_kcal == pytest.approx(266.0)
    assert res_none.method == "compendium_2024_met"

    res_srpe = compute_workout_calories(
        "strength", start, end, no_hr, weight, height, age, sex, 190.0, srpe=7
    )
    assert res_srpe.calories_kcal == pytest.approx(4.5 * 70.0 * 1.0)
    assert res_srpe.calories_kcal == pytest.approx(315.0)
    assert res_srpe.method == "srpe_met"

    res_mob = compute_workout_calories(
        "mobility", start, end, no_hr, weight, height, age, sex, 190.0
    )
    assert res_mob.calories_kcal == pytest.approx(2.3 * 70.0 * 1.0)

    # Aerobic workout with <50% HR coverage falls back to Compendium 2024 MET.
    res_fallback = compute_workout_calories(
        "running", start, end, no_hr, weight, height, age, sex, 190.0
    )
    assert res_fallback.calories_kcal == pytest.approx(8.3 * 70.0 * 1.0)
    assert res_fallback.method == "compendium_2024_met_fallback"
    assert COMPENDIUM_2024_MET["padel"] == 6.5
    assert COMPENDIUM_2024_MET["cardio"] == 6.5

    res_missing = compute_workout_calories(
        "strength", start, end, no_hr, None, height, age, sex, 190.0
    )
    assert res_missing.calories_kcal is None
    assert res_missing.active_kcal is None


def test_calories_daily_zero_double_counting_with_workout():
    weight, height, age, sex = _profile()
    day_start = 2_000_000
    day_end = day_start + 86400
    bmr_day = compute_bmr_mifflin_st_jeor(weight, height, age, sex)
    bmr_min = bmr_day / 1440.0
    no_hr = DenseHRStream(day_start, np.full(86400, np.nan, dtype=np.float32))

    # All-missing day imputes pure BMR (never 0 kcal).
    base = compute_daily_calories(
        day_start, day_end, no_hr, [], [], weight, height, age, sex, 190.0
    )
    assert base.calories_kcal == pytest.approx(bmr_day)
    assert base.bmr_kcal == pytest.approx(bmr_day)
    assert base.active_kcal == pytest.approx(0.0)
    assert base.workouts_kcal == pytest.approx(0.0)

    w_start = day_start + 3600
    w_end = w_start + 3600
    wk = compute_workout_calories(
        "strength", w_start, w_end, no_hr, weight, height, age, sex, 190.0, srpe=None
    )
    assert wk.calories_kcal == pytest.approx(266.0)

    with_wk = compute_daily_calories(
        day_start,
        day_end,
        no_hr,
        [],
        [(w_start, w_end, wk)],
        weight,
        height,
        age,
        sex,
        190.0,
    )
    expected = bmr_min * ((86400 - 3600) / 60.0) + 266.0
    assert with_wk.calories_kcal == pytest.approx(expected)
    assert with_wk.workouts_kcal == pytest.approx(266.0)
    # Workout kcal replaces that span instead of being added on top of full-day BMR.
    assert with_wk.calories_kcal != pytest.approx(base.calories_kcal + 266.0)
    assert with_wk.calories_kcal == pytest.approx(
        base.calories_kcal + 266.0 - bmr_min * (3600 / 60.0)
    )


def test_calories_daily_ble_gap_imputes_bmr():
    weight, height, age, sex = _profile()
    day_start = 3_000_000
    day_end = day_start + 86400
    bmr_day = compute_bmr_mifflin_st_jeor(weight, height, age, sex)
    bmr_min = bmr_day / 1440.0
    hrmax = 190.0
    ee_max = keytel_kcal_per_min(hrmax, weight, age, sex)

    arr = np.full(86400, np.nan, dtype=np.float32)
    arr[:3600] = 60.0  # only 1 hour worn; remaining 23 hours are a BLE gap
    hr = DenseHRStream(day_start, arr)
    res = compute_daily_calories(
        day_start, day_end, hr, [], [], weight, height, age, sex, hrmax
    )
    valid_ee = ee_kcal_per_min_continuous(60.0, bmr_min, hrmax, ee_max)
    expected = valid_ee * 60.0 + bmr_min * (23 * 60.0)
    assert res.calories_kcal == pytest.approx(expected)
    # Missing seconds imputed BMR (>0), so total exceeds BMR by the awake margin.
    assert res.calories_kcal > res.bmr_kcal
    assert res.coverage_pct == pytest.approx(100.0 * 3600.0 / 86400.0)

    # Missing profile returns None-valued daily result.
    missing = compute_daily_calories(
        day_start, day_end, hr, [], [], None, height, age, sex, hrmax
    )
    assert missing.calories_kcal is None


def test_calories_daily_sleep_uses_095_bmr_and_workout_hr_ramp_scales():
    weight, height, age, sex = _profile()
    day_start = 4_000_000
    daytime = 3600
    day_end = day_start + 2 * daytime
    bmr_day = compute_bmr_mifflin_st_jeor(weight, height, age, sex)
    bmr_min = bmr_day / 1440.0
    hrmax = 190.0

    # First hour sleep with valid low HR; second hour awake with HR above Flex-HR.
    arr = np.empty(2 * daytime, dtype=np.float32)
    arr[:daytime] = 55.0
    arr[daytime:] = 150.0
    hr = DenseHRStream(day_start, arr)
    res = compute_daily_calories(
        day_start,
        day_end,
        hr,
        [(day_start, day_start + daytime)],
        [],
        weight,
        height,
        age,
        sex,
        hrmax,
    )
    ee_max = keytel_kcal_per_min(hrmax, weight, age, sex)
    awake_ee = ee_kcal_per_min_continuous(150.0, bmr_min, hrmax, ee_max)
    expected = 0.95 * bmr_min * 60.0 + awake_ee * 60.0
    assert res.calories_kcal == pytest.approx(expected)

    # Aerobic workout with full valid HR coverage integrates the ramp and rescales.
    wk_start = day_start + daytime
    wk_end = wk_start + 1800
    wk_arr = np.full(2 * daytime, np.nan, dtype=np.float32)
    wk_arr[daytime : daytime + 1800] = 150.0
    wk_hr = DenseHRStream(day_start, wk_arr)
    wk = compute_workout_calories(
        "cycling", wk_start, wk_end, wk_hr, weight, height, age, sex, hrmax
    )
    assert wk.method == "hr_ramp_continuous"
    assert wk.calories_kcal == pytest.approx(awake_ee * 30.0)


# ---------------------------------------------------------------------------
# spo2
# ---------------------------------------------------------------------------


def _burst_ts(start: int, n: int) -> np.ndarray:
    return np.arange(start, start + n, dtype=np.int64)


def test_spo2_bitmasks_filtered_and_bounds():
    bitmasks = np.array([2, 8, 16, 32, 128, 144, 160], dtype=np.int64)
    ts_parts = []
    val_parts = []
    for burst_idx in range(5):
        base = 10_000 + burst_idx * 1200
        vals = np.concatenate(
            (
                bitmasks,
                np.array([85, 96, 96, 96, 100], dtype=np.int64),
            )
        )
        ts_parts.append(_burst_ts(base, vals.shape[0]))
        val_parts.append(vals)
    ts = np.concatenate(ts_parts)
    vals = np.concatenate(val_parts)
    res = compute_nocturnal_spo2(ts, vals, 0, 100_000)
    assert res.spo2_pct == pytest.approx(96.0)
    assert res.spo2_pct is not None and 85.0 <= res.spo2_pct <= 100.0
    assert res.valid_bursts == 5
    assert res.total_bursts == 5
    assert res.status == "observational_unvalidated"
    assert res.p10_pct is not None and 85.0 <= res.p10_pct <= 100.0


def test_spo2_rejects_burst_with_fewer_than_5_valid_samples():
    # Four valid bursts plus one burst with only 4 physiological readings.
    ts_parts = []
    val_parts = []
    for burst_idx in range(4):
        base = 20_000 + burst_idx * 1200
        vals = np.array([96, 96, 96, 96, 96], dtype=np.int64)
        ts_parts.append(_burst_ts(base, vals.shape[0]))
        val_parts.append(vals)
    bad_base = 20_000 + 4 * 1200
    bad_vals = np.array([2, 8, 16, 32, 128, 96, 96, 96, 96], dtype=np.int64)
    ts_parts.append(_burst_ts(bad_base, bad_vals.shape[0]))
    val_parts.append(bad_vals)

    res = compute_nocturnal_spo2(
        np.concatenate(ts_parts), np.concatenate(val_parts), 0, 100_000
    )
    assert res.valid_bursts == 4
    assert res.total_bursts == 5
    assert res.spo2_pct is None
    assert res.p10_pct is None


def test_spo2_requires_at_least_5_valid_bursts():
    ts_parts = []
    val_parts = []
    for burst_idx in range(4):
        base = 30_000 + burst_idx * 1200
        vals = np.array([95, 96, 97, 98, 99], dtype=np.int64)
        ts_parts.append(_burst_ts(base, vals.shape[0]))
        val_parts.append(vals)
    res = compute_nocturnal_spo2(
        np.concatenate(ts_parts), np.concatenate(val_parts), 0, 100_000
    )
    assert res.valid_bursts == 4
    assert res.spo2_pct is None
    assert res.p10_pct is None


def test_spo2_values_outside_85_100_are_excluded():
    # Each burst has >=5 valid readings plus out-of-range values; medians must stay in bounds.
    ts_parts = []
    val_parts = []
    for burst_idx in range(5):
        base = 40_000 + burst_idx * 1200
        vals = np.array(
            [84, 101, 2, 128, 144, 160, 90, 92, 94, 96, 98, 100], dtype=np.int64
        )
        ts_parts.append(_burst_ts(base, vals.shape[0]))
        val_parts.append(vals)
    res = compute_nocturnal_spo2(
        np.concatenate(ts_parts), np.concatenate(val_parts), 0, 100_000
    )
    assert res.valid_bursts == 5
    assert res.spo2_pct == pytest.approx(95.0)
    assert res.p10_pct == pytest.approx(95.0)

    # Burst with only out-of-range values is rejected entirely.
    bad_ts = _burst_ts(50_000, 6)
    bad_vals = np.array([84, 101, 2, 128, 144, 160], dtype=np.int64)
    res_bad = compute_nocturnal_spo2(bad_ts, bad_vals, 0, 100_000)
    assert res_bad.total_bursts == 1
    assert res_bad.valid_bursts == 0
    assert res_bad.spo2_pct is None
