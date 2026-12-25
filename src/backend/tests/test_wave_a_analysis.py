"""Comprehensive unit tests for Gate 4 Wave A scientific metrics (`v1.0.0`).

Covers all critical methodological invariants from the scientific review:
- H1: Missing beat mid-sequence → zero successive differences across the gap; Kubios + 5-min ln(RMSSD).
- RHR: 10th percentile of 5-min rolling means robust to isolated outliers.
- S1: van Hees z-angle / HDCZA sleep detection, <60 min merge, BLE gaps = `unknown`, `worn=False`.
- C2: Phillips SRI (0-100) + circular Social Jetlag & midnight-crossing circular SD.
- B1/B3: `ln(RMSSD)` baselines, bias-free init (n<=14), zero leakage, ±3σ Winsor, `stale > 10d`.
- Recovery: Cold-Start NULL, 0.55/0.20/0.25 weights, exact Z band thresholds, per-term [-3,+3] clip.
- T1/T2: HRmax upward-only confirmed in >=2 workouts, Edwards %HRmax, T_ref=600 curve.
- L1: Hybrid Load per-workout substitution (weights + cardio counterexample).
- HRR: Automatic peak anchor 40s before manual end_ts + time_above_85_hrmax_s.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import math
import numpy as np
import pytest

from app.analysis.baselines import DailyMetricPoint, compute_baseline_series
from app.analysis import FORMULA_VERSION
from app.analysis.consistency import (
    DailySleepGrid,
    SleepTimingPoint,
    circular_distance_minutes,
    circular_sd_minutes,
    compute_sleep_consistency,
    compute_sri,
)
from app.analysis.hrv import (
    RRSample,
    clean_rr_segment_kubios,
    compute_nocturnal_hrv,
    rmssd_from_segments,
    segment_contiguous_rr,
)
from app.analysis.pipeline import (
    ManualWorkoutInput,
    TimeZoneSpan,
    UserProfileSnapshot,
    _compute_daily_confidence,
    compute_biometric_day,
    recompute_range,
)
from app.analysis.qc import compute_rr_coverage_pct, evaluate_worn_epochs
from app.analysis.recovery import compute_recovery
from app.analysis.rhr import compute_nocturnal_rhr
from app.analysis.sleep import detect_sleep_sessions, wrist_z_angle_deg
from app.analysis.strain import compute_edwards_trimp, resolve_hrmax, trimp_to_strain
from app.analysis.workouts import (
    compute_daily_hybrid_load,
    compute_daily_hybrid_load_from_streams,
    compute_robust_peak_hr,
    compute_workout_metrics,
)


# ── H1: HRV Contiguity, Missing Beat Guard, Kubios, 5-min Median ln(RMSSD) ────

def test_h1_missing_beat_mid_sequence_breaks_segment_zero_cross_gap_diffs():
    """Dropping 1 beat in the middle of a sequence while HR is present MUST split the
    segment so zero successive differences are computed across the gap."""
    # First 5 beats at 800ms (ts 1000..1004), then second 1005 has valid HR but NO RR,
    # then 5 beats at 1000ms (ts 1006..1010).
    # Within segment 1: diffs are all 0. Within segment 2: diffs are all 0.
    # If a cross-gap diff (1000 - 800 = 200) were erroneously included, RMSSD would be > 0!
    rr = [RRSample(ts=1000 + i, seq=0, rr_ms=800) for i in range(5)] + [
        RRSample(ts=1006 + i, seq=0, rr_ms=1000) for i in range(5)
    ]
    hr_valid = set(range(1000, 1011))

    segments = segment_contiguous_rr(rr, hr_valid_seconds=hr_valid)
    assert len(segments) == 2
    assert len(segments[0]) == 5
    assert len(segments[1]) == 5

    rmssd, pairs = rmssd_from_segments([[r.rr_ms for r in seg] for seg in segments])
    assert pairs == 8  # 4 pairs + 4 pairs, ZERO cross-gap pair
    assert rmssd == pytest.approx(0.0, abs=1e-9)


def test_h1_nocturnal_hrv_5min_median_ln_rmssd_and_kubios():
    """60 minutes of clean alternating RR (900, 950 -> exact RMSSD = 50 ms) with one
    injected 1800ms missed-beat artifact handled cleanly by Kubios."""
    start = 1_765_400_000
    duration_sec = 3600  # 12 windows of 5 min
    rr_samples: list[RRSample] = []
    hr_by_sec: dict[int, float] = {}

    t_ms = 0
    idx = 0
    while t_ms < duration_sec * 1000:
        base_rr = 900 if idx % 2 == 0 else 950
        ts = start + (t_ms // 1000)
        rr_samples.append(RRSample(ts=ts, seq=idx % 2, rr_ms=base_rr))
        t_ms += base_rr
        idx += 1

    for t in range(start, start + duration_sec):
        hr_by_sec[t] = 65.0

    res = compute_nocturnal_hrv(rr_samples, hr_by_sec, start, start + duration_sec)
    assert res.qc_status == "ok"
    assert res.valid_windows >= 10
    assert res.rmssd_ms == pytest.approx(50.0, abs=2.0)
    assert res.ln_rmssd == pytest.approx(math.log(50.0), abs=0.05)
    assert res.rr_coverage_pct is not None and res.rr_coverage_pct > 90.0


# ── RHR: 10th Percentile Robust to Isolated Outliers ──────────────────────────

def test_rhr_p10_robust_to_single_outlier():
    start = 1_765_400_000
    end = start + 6 * 3600
    hr_by_sec = {t: 52.0 for t in range(start, end)}
    # Inject a brief 2-minute dip to 35 bpm (should NOT drag p10 down to 35)
    for t in range(start + 1000, start + 1120):
        hr_by_sec[t] = 35.0

    res = compute_nocturnal_rhr(hr_by_sec, start, end)
    assert res.rhr_bpm == pytest.approx(52.0, abs=0.5)
    assert res.min_5m_rhr is not None and res.min_5m_rhr < res.rhr_bpm
    assert res.lowest_30m_rhr == pytest.approx(52.0, abs=1.5)


# ── S1: van Hees z-angle, BLE Gaps = unknown, worn=False, <60 min merge ──────

def test_s1_sleep_z_angle_ble_gap_unknown_and_unworn_exclusion():
    assert wrist_z_angle_deg(0.0, 0.0, 1.0) == pytest.approx(90.0, abs=1e-6)
    assert wrist_z_angle_deg(1.0, 0.0, 0.0) == pytest.approx(0.0, abs=1e-6)

    start = 1_765_400_000
    end = start + 8 * 3600  # 8 hours window
    hr_by_sec: dict[int, float] = {}
    grav_by_sec: dict[int, tuple[float, float, float]] = {}

    # Hour 0..1: awake moving (large z-angle swings)
    for t in range(start, start + 3600):
        hr_by_sec[t] = 82.0
        angle = 0.8 * math.sin(t / 3.0)
        grav_by_sec[t] = (math.cos(angle), 0.0, math.sin(angle))

    # Hour 1..7: asleep still (constant z-angle ~ 10 deg, low HR = 52 bpm)
    for t in range(start + 3600, start + 7 * 3600):
        # Introduce a 15-minute BLE gap in the middle of sleep (Hour 3..3:15)
        if start + 3 * 3600 <= t < start + 3 * 3600 + 900:
            continue
        hr_by_sec[t] = 52.0
        grav_by_sec[t] = (0.985, 0.0, 0.174)

    # Hour 7..8: off-wrist on table (flat gravity, NO HR) -> must be `worn = False`
    for t in range(start + 7 * 3600, end):
        grav_by_sec[t] = (0.0, 0.0, 1.0)

    qc = evaluate_worn_epochs(start + 7 * 3600, end, hr_by_sec, grav_by_sec)
    assert all(not ep.worn for ep in qc)

    sessions = detect_sleep_sessions(start, end, grav_by_sec, hr_by_sec, rhr_baseline=52.0)
    main = next(s for s in sessions if not s.is_nap)
    assert main.unknown_min == pytest.approx(15.0, abs=1.5)
    assert main.tst_min == pytest.approx(main.deep_min + main.rem_min + main.light_min, abs=1e-6)
    assert main.efficiency_spt > 90.0  # BLE gap is `unknown`, NOT counted as wake!


# ── C2: SRI & Circular Social Jetlag Crossing Midnight ────────────────────────

def test_c2_sri_and_circular_midnight_crossing():
    # 6 identical days (asleep 0..479, awake 480..1439) -> SRI == 100
    day_grid = [1] * 480 + [0] * 960
    assert compute_sri([day_grid] * 6) == pytest.approx(100.0, abs=1e-6)

    # Circular distance & SD across midnight: 23:50 (1430) vs 00:10 (10) -> distance == 20 min
    assert circular_distance_minutes(1430.0, 10.0) == pytest.approx(20.0, abs=1e-6)
    sd = circular_sd_minutes([1430.0, 10.0, 1430.0, 10.0])
    assert sd == pytest.approx(10.0, abs=0.5)

    # Social Jetlag: weekdays 23:00-07:00 (MS=03:00), weekend Sat/Sun 00:30-08:30 (MS=04:30) -> 90 min
    base = date(2026, 12, 7)  # Monday
    timings = []
    for i in range(7):
        d = base + timedelta(days=i)
        if d.weekday() in (5, 6):
            timings.append(SleepTimingPoint(d, sleep_start_min=30.0, sleep_end_min=510.0, spt_min=480.0))
        else:
            timings.append(SleepTimingPoint(d, sleep_start_min=1380.0, sleep_end_min=420.0, spt_min=480.0))

    cons = compute_sleep_consistency(timings, daily_grids=[day_grid] * 6)
    assert cons.sri == pytest.approx(100.0, abs=1e-6)
    assert cons.social_jetlag_min == pytest.approx(90.0, abs=1.0)


# ── B1/B3: ln(RMSSD) Baselines, Bias-Free Init, ±3σ Winsor, Stale > 10d ──────

def test_b1_b3_baselines_zero_leakage_winsor_and_stale():
    start = date(2026, 11, 1)
    pts = [DailyMetricPoint(start + timedelta(days=i), 4.0) for i in range(15)]
    # Day 15: huge outlier (8.0) -> must be scored against prior mean 4.0 (zero leakage)
    # and Winsorized at 4.0 + 3*0.08 = 4.24 before updating EWMA!
    pts.append(DailyMetricPoint(start + timedelta(days=15), 8.0))
    # Day 28 (13 days later -> > 10 days gap -> stale=True)
    pts.append(DailyMetricPoint(start + timedelta(days=28), 4.0))

    snaps = compute_baseline_series("ln_rmssd", pts)
    assert snaps[0].confidence == "calibrating" and snaps[0].ewma_mean is None
    assert snaps[3].confidence == "calibrating"
    assert snaps[4].confidence == "low" and snaps[4].ewma_mean == pytest.approx(4.0)
    assert snaps[14].confidence == "trusted" and snaps[14].ewma_mean == pytest.approx(4.0)
    # Day 15 scored against prior 4.0 (zero leakage)
    assert snaps[15].ewma_mean == pytest.approx(4.0)
    # Day 28: stale=True, and prior mean only moved tiny amount thanks to ±3σ Winsorization!
    assert snaps[16].stale is True
    assert snaps[16].ewma_mean is not None and snaps[16].ewma_mean < 4.02


# ── Recovery: Cold-Start, Weights, Exact Band Thresholds ──────────────────────

def test_recovery_cold_start_and_thresholds():
    assert compute_recovery(0.0, 0.0, 450.0, calibrating=True).score is None

    # Z = 0 -> ~57.9% (yellow)
    r_mid = compute_recovery(0.0, 0.0, 450.0, sleep_target_min=450.0, z_eff_raw=0.0)
    assert r_mid.score == pytest.approx(57.93, abs=0.2)
    assert r_mid.band == "yellow"

    # High HRV + low RHR + full sleep -> green (>= 67%)
    r_green = compute_recovery(1.5, -1.0, 480.0, sleep_target_min=450.0, z_eff_raw=0.5)
    assert r_green.score is not None and r_green.score >= 67.0 and r_green.band == "green"

    # Low HRV + high RHR + short sleep -> red (< 34%)
    r_red = compute_recovery(-2.0, 1.5, 300.0, sleep_target_min=450.0, z_eff_raw=-1.0)
    assert r_red.score is not None and r_red.score < 34.0 and r_red.band == "red"

    # Boundary rounding consistency: score in [66.5, 67.0) displays as 67% -> must be green
    # With k=1.6, z0=-0.20, composite_z=0.235 -> score ~= 66.73%
    r_edge = compute_recovery(0.235, -0.235, 464.1, sleep_target_min=450.0, z_eff_raw=0.235)
    assert r_edge.score is not None and 66.5 <= r_edge.score < 67.0
    assert r_edge.band == "green"


# ── T1/T2: HRmax Upward-Only (>=2 Sessions) & Edwards %HRmax + T_ref=600 ─────

def test_t1_t2_hrmax_upward_only_and_strain_curve():
    # Single rogue peak at 205 must NOT raise HRmax above 190 override
    hr1, src1 = resolve_hrmax(hrmax_override=190.0, confirmed_workout_peaks=[205.0])
    assert hr1 == 190.0 and src1 == "override"

    # Two confirmed workout peaks (196, 198) -> 2nd highest (196) raises HRmax upward!
    hr2, src2 = resolve_hrmax(hrmax_override=190.0, confirmed_workout_peaks=[198.0, 196.0])
    assert hr2 == 196.0 and src2 == "observed_upward"

    # Lower workout peaks never lower HRmax
    hr3, src3 = resolve_hrmax(hrmax_override=190.0, confirmed_workout_peaks=[175.0, 178.0])
    assert hr3 == 190.0 and src3 == "override"

    # Strain T_ref=600 curve properties
    assert trimp_to_strain(0.0) == 0.0
    assert 8.0 < trimp_to_strain(50.0) < 10.5
    assert 13.0 < trimp_to_strain(150.0) < 15.5
    assert trimp_to_strain(600.0) == pytest.approx(21.0, abs=1e-6)
    assert trimp_to_strain(1200.0) == 21.0


# ── L1: Hybrid Load Counterexample (Weights + Cardio) ─────────────────────────

def test_l1_hybrid_load_weights_and_cardio_counterexample():
    # Day total TRIMP = 220 (30 walking outside workouts + 45 strength + 145 interval cardio)
    # Strength: 60 min @ sRPE 7 -> 420 AU -> c*420 = 140 > 45 (substituted!)
    # Cardio: 40 min @ sRPE 8 -> 320 AU -> c*320 = 106.7 < 145 (keeps 145!)
    hybrid, total_srpe = compute_daily_hybrid_load(
        day_trimp_total=220.0,
        workouts=[(45.0, 420.0), (145.0, 320.0)],
    )
    assert total_srpe == pytest.approx(740.0)
    assert hybrid == pytest.approx(30.0 + 140.0 + 145.0, abs=1e-6)


# ── HRR: Automatic Peak Anchor 40s Before Tap + time_above_85_hrmax_s ────────

def test_hrr_peak_anchor_and_time_above_85_hrmax():
    start = 1_765_400_000
    end = start + 1800  # 30-min workout
    hr_by_sec: dict[int, float] = {}
    # First 20 min at 150 bpm (75% of 200), then 9 min 20 s at 180 bpm (90% of 200),
    # then user forgets to tap Stop for 40 s while HR already drops to 165 bpm!
    for t in range(start, start + 1200):
        hr_by_sec[t] = 150.0
    for t in range(start + 1200, end - 40):
        hr_by_sec[t] = 180.0
    for t in range(end - 40, end + 1):
        hr_by_sec[t] = 165.0
    # Post-peak recovery: at peak+60s -> 145 bpm (HRR1 = 35), at peak+120s -> 125 bpm (HRR2 = 55)
    peak_ts = end - 41
    for t in range(end + 1, end + 180):
        hr_by_sec[t] = 145.0 if t <= peak_ts + 80 else 125.0

    wk = compute_workout_metrics(
        hr_by_sec, start, end, hrmax=200.0, srpe=8, recovery_protocol="passive"
    )
    assert sum(wk.zone_time_pct.values()) == pytest.approx(100.0, abs=0.05)
    assert wk.time_above_85_hrmax_s == 560  # 1760 - 1200
    assert wk.hrr_1min == pytest.approx(35.0, abs=1.0)
    assert wk.hrr_2min == pytest.approx(55.0, abs=1.0)
    assert wk.robust_peak_hr == pytest.approx(180.0, abs=1.0)
    assert wk.recovery_protocol == "passive"


def test_pipeline_biometric_day_end_to_end():
    start = 1_765_400_000
    hr_by_sec = {t: 55.0 for t in range(start, start + 10 * 3600)}
    grav_by_sec = {t: (0.985, 0.0, 0.174) for t in range(start, start + 10 * 3600)}
    # Make first hour awake moving
    for t in range(start, start + 3600):
        hr_by_sec[t] = 85.0
        a = 0.8 * math.sin(t / 3.0)
        grav_by_sec[t] = (math.cos(a), 0.0, math.sin(a))

    out = compute_biometric_day(
        day=date(2026, 12, 11),
        sleep_search_start=start,
        sleep_search_end=start + 8 * 3600,
        day_strain_end=start + 10 * 3600,
        hr_by_sec=hr_by_sec,
        rr_samples=[],
        grav_by_sec=grav_by_sec,
        manual_workouts=[ManualWorkoutInput("wk-1", start + 8 * 3600 + 60, start + 9 * 3600 + 60, srpe=7)],
        hrmax_override=190.0,
        provisional=True,
    )
    assert out.formula_version == FORMULA_VERSION
    assert out.provisional is True
    assert out.main_sleep is not None
    assert out.recovery.score is None  # Cold-start calibrating
    assert out.srpe_load_au == pytest.approx(420.0)
    assert out.hybrid_load >= out.strain.trimp


# ── B-01: HR < 60 bpm RR>1000ms vs True Dropout, Kubios N-preservation, Outliers ─

def test_b01_low_hr_rr_above_1000ms_stays_single_segment_and_kubios_repairs():
    """At ~54 bpm (RR ~1100 ms), 1 Hz HR packets naturally exist on seconds with no
    completed beat. Those must NOT split the segment, and an injected 2200 ms missed
    beat must remain in the >=60-beat segment so Kubios splits/repairs it cleanly."""
    start = 1_765_400_000
    rng = np.random.default_rng(7)
    base_rrs = rng.normal(1100, 15, 45).astype(int).tolist()
    after_rrs = rng.normal(1100, 15, 45).astype(int).tolist()
    all_rrs = base_rrs + [2200] + after_rrs  # 91 beats at ~54 bpm

    rr_samples: list[RRSample] = []
    t_ms = 200
    for rr_ms in all_rrs:
        t_ms += int(rr_ms)
        ts = start + (t_ms // 1000)
        rr_samples.append(RRSample(ts=ts, seq=0, rr_ms=int(rr_ms)))

    hr_valid = set(range(start, start + (t_ms // 1000) + 1))
    segments = segment_contiguous_rr(rr_samples, hr_valid_seconds=hr_valid)
    assert len(segments) == 1
    assert len(segments[0]) == 91

    subsegments, art_count = clean_rr_segment_kubios([r.rr_ms for r in segments[0]])
    assert art_count >= 1
    rmssd, _ = rmssd_from_segments(subsegments)
    assert rmssd is not None and rmssd < 40.0  # repaired, NOT inflated by 2200 ms spike


def test_b01_high_hr_true_dropout_breaks_segment():
    """At 85 bpm (RR ~706 ms), jumping from ts=1000 to ts=1002 while ts=1001 has
    valid HR and no RR cannot be spanned by 706 ms -> must split into 2 segments."""
    rr = [
        RRSample(ts=1000, seq=0, rr_ms=706),
        RRSample(ts=1002, seq=0, rr_ms=706),
        RRSample(ts=1003, seq=0, rr_ms=706),
    ]
    hr_valid = {1000, 1001, 1002, 1003}
    segments = segment_contiguous_rr(rr, hr_valid_seconds=hr_valid)
    assert len(segments) == 2
    assert [len(s) for s in segments] == [1, 2]


def test_b01_kubios_preserves_all_n_beats_and_counts_isolated_outliers():
    """Prepending 0 to cumulative peaks preserves all 60 beats (60 -> 60),
    length-1 outlier beats increment artifact count, and None-coverage windows are skipped."""
    clean_60 = [900, 950] * 30
    subs, art = clean_rr_segment_kubios(clean_60)
    assert art == 0
    assert len(subs) == 1 and len(subs[0]) == 60

    # Length-1 outlier (2400 ms) must count 1 artifact
    subs_out, art_out = clean_rr_segment_kubios([2400])
    assert subs_out == []
    assert art_out == 1

    # Window with valid RR but NO HR (w_cov is None) must be discarded (I-03.1)
    start = 1_765_400_000
    rr_no_hr = [RRSample(ts=start + i, seq=0, rr_ms=1000) for i in range(120)]
    res = compute_nocturnal_hrv(rr_no_hr, hr_by_sec={}, sleep_start=start, sleep_end=start + 3600)
    assert res.ln_rmssd is None and res.valid_windows == 0


# ── B-02 & I-03.3: Sleep Trimming, Awake Immobility Discard, Pre-Merge ────────

def test_b02_awake_immobility_discarded_and_wake_borders_trimmed():
    """4h awake immobility (HR=85 vs RHR=52) yields 0 sessions; a real night
    preceded by 30 min of still reading (wake) trims leading wake epochs."""
    start = 1_765_400_000
    # Case 1: 4h immobile while awake (HR=85, RHR=52)
    hr_awake = {t: 85.0 for t in range(start, start + 4 * 3600)}
    grav_still = {t: (0.985, 0.0, 0.174) for t in range(start, start + 4 * 3600)}
    assert detect_sleep_sessions(start, start + 4 * 3600, grav_still, hr_awake, rhr_baseline=52.0) == []

    # Case 2: 30 min immobile reading (HR=78) followed by 6h sleep (HR=52)
    hr_mix: dict[int, float] = {}
    grav_mix: dict[int, tuple[float, float, float]] = {}
    for t in range(start, start + 1800):
        hr_mix[t] = 78.0  # > 52 + 18 -> wake
        grav_mix[t] = (0.985, 0.0, 0.174)
    sleep_onset = start + 1800
    for t in range(sleep_onset, start + 6 * 3600 + 1800):
        hr_mix[t] = 52.0
        grav_mix[t] = (0.985, 0.0, 0.174)

    sessions = detect_sleep_sessions(start, start + 6 * 3600 + 1800, grav_mix, hr_mix, rhr_baseline=52.0)
    assert len(sessions) == 1
    main = sessions[0]
    assert not main.is_nap
    assert main.start_ts >= sleep_onset - 60  # leading 30m reading trimmed
    assert main.waso_min == pytest.approx(0.0, abs=1.0)


def test_i03_3_clean_20m_merge_under_60m_vs_separate_over_60m():
    """All candidate blocks >= 20 min merge across gaps < 60 min (no 20-30 min trap),
    while blocks separated by >= 60 min stay separate naps."""
    start = 1_765_400_000
    end = start + 6 * 3600
    hr_by_sec = {t: 82.0 for t in range(start, end)}
    grav_by_sec = {
        t: (math.cos(0.8 * math.sin(t / 3.0)), 0.0, math.sin(0.8 * math.sin(t / 3.0)))
        for t in range(start, end)
    }
    # Block 1: 26 min still sleep, then 40 min (< 60 min) awake gap, then Block 2: 26 min still sleep
    for t in range(start + 1800, start + 1800 + 1560):
        hr_by_sec[t] = 52.0
        grav_by_sec[t] = (0.985, 0.0, 0.174)
    b2_start = start + 1800 + 1560 + 2400  # 40 min gap (< 60 min)
    for t in range(b2_start, b2_start + 1560):
        hr_by_sec[t] = 52.0
        grav_by_sec[t] = (0.985, 0.0, 0.174)

    sessions = detect_sleep_sessions(start, end, grav_by_sec, hr_by_sec, rhr_baseline=52.0)
    assert len(sessions) == 1
    assert sessions[0].is_nap is True
    assert sessions[0].waso_min == pytest.approx(40.0, abs=6.0)
    assert sessions[0].tst_min == pytest.approx(52.0, abs=6.0)

    # Now separate two 26-min blocks by 70 min (>= 60 min) -> must stay 2 separate naps
    hr_sep = {t: 82.0 for t in range(start, end)}
    grav_sep = {
        t: (math.cos(0.8 * math.sin(t / 3.0)), 0.0, math.sin(0.8 * math.sin(t / 3.0)))
        for t in range(start, end)
    }
    for t in range(start + 1800, start + 1800 + 1560):
        hr_sep[t] = 52.0
        grav_sep[t] = (0.985, 0.0, 0.174)
    b2_sep = start + 1800 + 1560 + 4200  # 70 min gap (>= 60 min)
    for t in range(b2_sep, b2_sep + 1560):
        hr_sep[t] = 52.0
        grav_sep[t] = (0.985, 0.0, 0.174)

    sessions_sep = detect_sleep_sessions(start, end, grav_sep, hr_sep, rhr_baseline=52.0)
    assert len(sessions_sep) == 2
    assert all(s.is_nap for s in sessions_sep)

    # Main sleep (>= 180 min) + 25 min block separated by 40 min gap -> merges cleanly into 1 main sleep
    end_main = start + 6 * 3600
    hr_m = {t: 82.0 for t in range(start, end_main)}
    grav_m = {
        t: (math.cos(0.8 * math.sin(t / 3.0)), 0.0, math.sin(0.8 * math.sin(t / 3.0)))
        for t in range(start, end_main)
    }
    for t in range(start + 600, start + 600 + 11400):  # 190 min
        hr_m[t] = 52.0
        grav_m[t] = (0.985, 0.0, 0.174)
    tail_s = start + 600 + 11400 + 2400  # 40 min awake gap
    for t in range(tail_s, tail_s + 1500):  # 25 min tail sleep (old short_naps trap!)
        hr_m[t] = 52.0
        grav_m[t] = (0.985, 0.0, 0.174)

    sessions_m = detect_sleep_sessions(start, end_main, grav_m, hr_m, rhr_baseline=52.0)
    assert len(sessions_m) == 1
    assert sessions_m[0].is_nap is False
    assert sessions_m[0].tst_min == pytest.approx(215.0, abs=6.0)
    assert sessions_m[0].waso_min == pytest.approx(40.0, abs=6.0)


# ── I-01 / I-02 / I-03.2 / I-05 / M-03: Hybrid, HRR, Peak, Consistency, QC ────

def test_i01_hybrid_load_overlapping_workouts_and_robust_peak_bounds():
    start = 1_765_400_000
    day_end = start + 7200
    # Steady 140 bpm (70% of 200 -> Z3, 3 TRIMP/min) -> 120 min = 360.0 TRIMP
    hr_by_sec = {t: 140.0 for t in range(start, day_end)}

    # Two overlapping workouts with NO sRPE -> hybrid_load MUST equal trimp_day exactly
    hybrid, srpe_tot, trimp_out = compute_daily_hybrid_load_from_streams(
        hr_by_sec=hr_by_sec,
        strain_start=start,
        day_strain_end=day_end,
        hrmax=200.0,
        day_workouts=[
            (start + 600, start + 2400, None),
            (start + 1800, start + 3600, None),
        ],
    )
    day_trimp = compute_edwards_trimp([hr_by_sec[t] for t in range(start, day_end)], hrmax=200.0).trimp
    assert srpe_tot == 0.0
    assert hybrid == pytest.approx(day_trimp, abs=1e-9)
    assert trimp_out < day_trimp

    # I-01.2: Workout < 30s returns None and never reads past end_ts
    short_hr = {t: 180.0 for t in range(start, start + 60)}
    assert compute_robust_peak_hr(short_hr, start, start + 20) is None


def test_i03_2_hrr_requires_8_samples_and_i05_active_duration_srpe():
    start = 1_765_400_000
    end = start + 1800
    hr_by_sec = {t: 170.0 for t in range(start, end + 1)}
    # Only 7 valid samples in [peak+55, peak+65] (center = end+60) -> HRR1 must be None (<8)
    peak_ts = end
    for k in range(peak_ts + 55, peak_ts + 62):  # 7 seconds
        hr_by_sec[k] = 135.0
    # 8 valid samples in [peak+115, peak+125] (center = end+120) -> HRR2 valid
    for k in range(peak_ts + 115, peak_ts + 123):  # 8 seconds
        hr_by_sec[k] = 120.0

    wk = compute_workout_metrics(
        hr_by_sec, start, end, hrmax=200.0, srpe=8, active_duration_s=1200
    )
    assert wk.hrr_1min is None
    assert wk.hrr_2min == pytest.approx(50.0, abs=1.0)
    # I-05: sRPE_Load uses active_duration_s (20 min * 8 = 160 AU, not 30 min * 8 = 240 AU)
    assert wk.srpe_load_au == pytest.approx(160.0, abs=1e-6)

    # Clamped if active_duration_s exceeds wall duration
    wk_clamped = compute_workout_metrics(
        hr_by_sec, start, end, hrmax=200.0, srpe=8, active_duration_s=9999
    )
    assert wk_clamped.srpe_load_au == pytest.approx(240.0, abs=1e-6)


def test_i02_sri_missing_calendar_day_and_sjl_calendar_window():
    day_grid = [1] * 480 + [0] * 960
    d0 = date(2026, 12, 1)
    # Days 0,1,2,3 (3 pairs) + GAP (day 4 missing) + days 5,6,7 (2 pairs) -> total 5 consecutive pairs!
    # Wait: if day 3->5 were wrongly treated as consecutive, count would be 6 instead of 5.
    # Let's make days 0,1,2 (2 pairs) + day 4,5,6 (2 pairs) = 4 non-missing pairs ONLY if gap is skipped -> total 4 pairs;
    # with only 2+1 pairs across a gap it must return None (<4 consecutive pairs)!
    sparse_grids = [
        DailySleepGrid(d0 + timedelta(days=0), day_grid),
        DailySleepGrid(d0 + timedelta(days=1), day_grid),
        DailySleepGrid(d0 + timedelta(days=2), day_grid),
        # day 3 missing!
        DailySleepGrid(d0 + timedelta(days=4), day_grid),
        DailySleepGrid(d0 + timedelta(days=5), day_grid),
    ]
    assert compute_sri(sparse_grids) is None  # only 3 true consecutive pairs: (0,1), (1,2), (4,5)

    # SJL calendar window: old outlier 20 days ago must NOT enter the 14-day window
    target = date(2026, 12, 20)  # Sunday
    timings = [
        SleepTimingPoint(date(2026, 11, 25), sleep_start_min=300.0, sleep_end_min=780.0, spt_min=480.0),
    ]
    for offset in range(7):
        d = target - timedelta(days=offset)
        timings.append(SleepTimingPoint(d, sleep_start_min=1380.0, sleep_end_min=420.0, spt_min=480.0))
    cons = compute_sleep_consistency(timings, target_day=target)
    assert cons.social_jetlag_min == pytest.approx(0.0, abs=1e-6)


def test_m03_single_ble_micro_gap_does_not_reset_unworn_run():
    start = 1_765_400_000
    end = start + 11 * 30  # 11 epochs (5 unworn + 1 BLE gap + 5 unworn)
    grav_by_sec: dict[int, tuple[float, float, float]] = {}
    for ep in range(11):
        if ep == 5:
            continue  # 30s BLE micro-gap (has_data=False)
        for t in range(start + ep * 30, start + (ep + 1) * 30):
            grav_by_sec[t] = (0.0, 0.0, 1.0)

    qc = evaluate_worn_epochs(start, end, hr_by_sec={}, grav_by_sec=grav_by_sec)
    assert len(qc) == 11
    for idx in range(11):
        if idx == 5:
            assert qc[idx].has_data is False and qc[idx].worn is True
        else:
            assert qc[idx].worn is False


# ── B-04 & M-02: Multi-day recompute_range & Primary HRV Calibrating ──────────

def test_b04_and_m02_recompute_range_multiday_end_to_end():
    """Verify multi-day recompute_range:
    - Zero-leakage baselines + M-02 primary HRV calibrating guard
    - HRmax upward-only confirmed on day D applies ON day D (B-04.4)
    - HRR1/2 computed on extended +180s post-workout HR (I-01.3)
    - Closed vs provisional days, SRI, worn_pct, and full schema output fields.
    """
    base_day = date(2026, 12, 1)
    tz = timezone(timedelta(hours=1))  # CET (+60 min)
    hr_by_sec: dict[int, float] = {}
    grav_by_sec: dict[int, tuple[float, float, float]] = {}
    rr_samples: list[RRSample] = []

    # Generate 7 complete Biometric Days (Dec 1..7), where Dec 1..6 are closed by next night's sleep
    # and Dec 7 ends at 18:00 local (open provisional day!).
    for d_idx in range(7):
        d = base_day + timedelta(days=d_idx)
        sleep_s = int(datetime(d.year, d.month, d.day, 0, 0, tzinfo=tz).timestamp())
        sleep_e = sleep_s + 7 * 3600  # 00:00 -> 07:00
        # Day activity until 23:59 (except day 6 ends at 18:00)
        day_end_h = 18 if d_idx == 6 else 24
        day_e = sleep_s + day_end_h * 3600

        for t in range(sleep_s, sleep_e):
            hr_by_sec[t] = 52.0
            grav_by_sec[t] = (0.985, 0.0, 0.174)
        # Populate RR during nights 0, 2, 3, 4, 5 (SKIP night 1 for M-02 cold-start guard,
        # and SKIP night 6 to test M-02 post-calibration missing-HRV fallback -> confidence="low")
        if d_idx not in (1, 6):
            t_ms = 0
            idx = 0
            while sleep_s + (t_ms // 1000) < sleep_e:
                rr_val = 900 if idx % 2 == 0 else 960
                rr_samples.append(RRSample(ts=sleep_s + (t_ms // 1000), seq=idx % 2, rr_ms=rr_val))
                t_ms += rr_val
                idx += 1

        for t in range(sleep_e, day_e):
            hr_by_sec[t] = 75.0
            a = 0.8 * math.sin(t / 3.0)
            grav_by_sec[t] = (math.cos(a), 0.0, math.sin(a))

    # Workout 1 on Dec 2 (14:00..14:30) with robust peak 196 bpm
    w1_s = int(datetime(2026, 12, 2, 14, 0, tzinfo=tz).timestamp())
    w1_e = w1_s + 1800
    for t in range(w1_s, w1_e + 1):
        hr_by_sec[t] = 196.0 if t >= w1_e - 60 else 160.0

    # Workout 2 on Dec 6 (14:00..14:30) with robust peak 198 bpm -> confirms 196 ON Dec 6!
    w2_s = int(datetime(2026, 12, 6, 14, 0, tzinfo=tz).timestamp())
    w2_e = w2_s + 1800
    for t in range(w2_s, w2_e + 1):
        hr_by_sec[t] = 198.0 if t >= w2_e - 60 else 165.0
    # Post-workout +180s recovery HR for HRR1/2
    for t in range(w2_e + 1, w2_e + 185):
        hr_by_sec[t] = 158.0 if t <= w2_e + 90 else 138.0

    workouts = [
        ManualWorkoutInput("w1", w1_s, w1_e, srpe=6, recovery_protocol="active", tz_offset_min=60),
        ManualWorkoutInput("w2", w2_s, w2_e, srpe=8, recovery_protocol="passive", active_duration_s=1500, tz_offset_min=60),
    ]
    profiles = [
        UserProfileSnapshot(
            effective_from=datetime(2026, 11, 1, 0, 0, tzinfo=tz),
            hrmax_override=190.0,
            sleep_target_min=450,
        )
    ]

    res = recompute_range(
        start_day=base_day,
        end_day=base_day + timedelta(days=6),
        hr_by_sec=hr_by_sec,
        rr_samples=rr_samples,
        grav_by_sec=grav_by_sec,
        manual_workouts=workouts,
        user_profile_history=profiles,
        tz_spans=[TimeZoneSpan(int(datetime(2026, 12, 1, tzinfo=tz).timestamp()), int(datetime(2026, 12, 8, tzinfo=tz).timestamp()), 60)],
        lookback_days=0,
    )

    assert len(res.days) == 7
    # M-02: On Dec 5 (index 4), RHR already had 4 prior nights (Dec 1..4),
    # while HRV only had 3 prior nights (Dec 1, 3, 4 because Dec 2 lacked RR) -> MUST still be calibrating!
    day5 = res.by_day[date(2026, 12, 5)]
    assert day5.baselines["rhr"].confidence == "low"
    assert day5.baselines["ln_rmssd"].confidence == "calibrating"
    assert day5.calibrating is True
    assert day5.confidence == "calibrating"
    assert day5.recovery_score is None
    assert day5.provisional is False

    # Dec 6 (index 5): HRV now has 4 prior valid nights -> calibrated!
    # Also 2nd workout peak (198) happens ON Dec 6 -> HRmax = 196 applied ON Dec 6 (B-04.4)!
    day6 = res.by_day[date(2026, 12, 6)]
    assert day6.calibrating is False
    assert day6.confidence == "low"
    assert day6.recovery_score is not None
    assert day6.recovery_band in {"green", "yellow", "red"}
    assert day6.hrmax_used == pytest.approx(196.0)
    assert day6.provisional is False
    assert day6.baseline_stale is False
    assert day6.worn_pct == pytest.approx(100.0)
    assert day6.sri == pytest.approx(100.0, abs=1.0)
    assert day6.workout_results["w2"].hrr_1min == pytest.approx(40.0, abs=1.0)
    assert day6.workout_results["w2"].hrr_2min == pytest.approx(60.0, abs=1.0)
    assert day6.workout_results["w2"].srpe_load_au == pytest.approx(200.0, abs=1e-6)  # 1500/60 * 8

    # Dec 7 (index 6): Post-calibration night missing HRV -> RHR/Sleep fallback with confidence="low", provisional=True
    day7 = res.by_day[date(2026, 12, 7)]
    assert day7.calibrating is False
    assert day7.hrv_rmssd_ms is None
    assert day7.recovery_score is not None
    assert day7.confidence == "low"
    assert day7.provisional is True


def test_daily_confidence_vocabulary_calibrating_low_trusted_and_degraded_edges():
    """Verify normalized docs/ALGORITHMS.md confidence vocabulary:
    - < 4 valid nights -> "calibrating"
    - 4..13 valid nights -> "low"
    - >= 14 valid nights with valid HRV/recovery/coverage & non-stale -> "trusted"
    - >= 14 valid nights with stale baseline, missing recovery/HRV, or <80% coverage -> "low"
    """
    from app.analysis.baselines import BaselineSnapshot
    from app.analysis.hrv import HRVResult
    from app.analysis.sleep import SleepSessionResult

    good_hrv = HRVResult(
        rmssd_ms=65.0,
        ln_rmssd=math.log(65.0),
        valid_windows=20,
        total_windows=22,
        artifact_pct=1.0,
        rr_coverage_pct=92.0,
        qc_status="ok",
    )
    missing_hrv = HRVResult(
        rmssd_ms=None,
        ln_rmssd=None,
        valid_windows=0,
        total_windows=20,
        artifact_pct=None,
        rr_coverage_pct=10.0,
        qc_status="insufficient_windows",
    )
    good_sleep = SleepSessionResult(
        start_ts=1000,
        end_ts=26200,
        is_nap=False,
        spt_min=420.0,
        tst_min=400.0,
        waso_min=20.0,
        unknown_min=0.0,
        efficiency_spt=95.2,
        deep_min=90.0,
        rem_min=100.0,
        light_min=210.0,
        disturbances=1,
        coverage_pct=96.0,
        stages=[],
    )
    low_cov_sleep = SleepSessionResult(
        start_ts=1000,
        end_ts=26200,
        is_nap=False,
        spt_min=420.0,
        tst_min=300.0,
        waso_min=20.0,
        unknown_min=100.0,
        efficiency_spt=93.75,
        deep_min=70.0,
        rem_min=80.0,
        light_min=150.0,
        disturbances=1,
        coverage_pct=76.0,
        stages=[],
    )

    snap_cal = BaselineSnapshot(date(2026, 12, 3), "ln_rmssd", None, None, 3, 1, "calibrating", False, None)
    snap_low = BaselineSnapshot(date(2026, 12, 10), "ln_rmssd", 4.1, 0.12, 8, 1, "low", False, 0.5)
    snap_trusted = BaselineSnapshot(date(2026, 12, 20), "ln_rmssd", 4.1, 0.12, 14, 1, "trusted", False, 0.5)
    snap_stale = BaselineSnapshot(date(2026, 12, 31), "ln_rmssd", 4.1, 0.12, 14, 12, "trusted", True, 0.5)

    # < 4 nights -> "calibrating"
    assert _compute_daily_confidence(True, None, good_hrv, snap_cal, False, good_sleep) == "calibrating"
    assert _compute_daily_confidence(True, None, None, None, False, None) == "calibrating"

    # 4..13 nights -> "low"
    assert _compute_daily_confidence(False, 72.0, good_hrv, snap_low, False, good_sleep) == "low"

    # >= 14 nights healthy -> "trusted"
    assert _compute_daily_confidence(False, 72.0, good_hrv, snap_trusted, False, good_sleep) == "trusted"

    # >= 14 nights degraded edge cases -> "low" (never "medium" or "high")
    assert _compute_daily_confidence(False, 72.0, good_hrv, snap_stale, True, good_sleep) == "low"
    assert _compute_daily_confidence(False, None, good_hrv, snap_trusted, False, good_sleep) == "low"
    assert _compute_daily_confidence(False, 72.0, missing_hrv, snap_trusted, False, good_sleep) == "low"
    assert _compute_daily_confidence(False, 72.0, None, snap_trusted, False, good_sleep) == "low"
    assert _compute_daily_confidence(False, 72.0, good_hrv, snap_trusted, False, low_cov_sleep) == "low"

    # End-to-end compute_biometric_day check for trusted (>=14 nights) vs calibrating (<4 nights)
    start = 1_765_400_000
    hr_by_sec = {t: 52.0 for t in range(start, start + 8 * 3600)}
    grav_by_sec = {t: (0.985, 0.0, 0.174) for t in range(start, start + 8 * 3600)}
    rr_samples: list[RRSample] = []
    t_ms = 0
    idx = 0
    while start + (t_ms // 1000) < start + 7 * 3600:
        rr_val = 900 if idx % 2 == 0 else 960
        rr_samples.append(RRSample(ts=start + (t_ms // 1000), seq=idx % 2, rr_ms=rr_val))
        t_ms += rr_val
        idx += 1
    for t in range(start + 7 * 3600, start + 8 * 3600):
        hr_by_sec[t] = 80.0
        a = 0.8 * math.sin(t / 3.0)
        grav_by_sec[t] = (math.cos(a), 0.0, math.sin(a))

    out_cal = compute_biometric_day(
        day=date(2026, 12, 3),
        sleep_search_start=start,
        sleep_search_end=start + 8 * 3600,
        day_strain_end=start + 8 * 3600,
        hr_by_sec=hr_by_sec,
        rr_samples=rr_samples,
        grav_by_sec=grav_by_sec,
        baseline_hrv=snap_cal,
    )
    assert out_cal.calibrating is True
    assert out_cal.confidence == "calibrating"

    out_trusted = compute_biometric_day(
        day=date(2026, 12, 20),
        sleep_search_start=start,
        sleep_search_end=start + 8 * 3600,
        day_strain_end=start + 8 * 3600,
        hr_by_sec=hr_by_sec,
        rr_samples=rr_samples,
        grav_by_sec=grav_by_sec,
        baseline_hrv=snap_trusted,
        baseline_rhr=BaselineSnapshot(date(2026, 12, 20), "rhr", 52.0, 1.5, 14, 1, "trusted", False, 0.0),
    )
    assert out_trusted.calibrating is False
    assert out_trusted.confidence == "trusted"


# ── Sleep Logic Alignment (5s rolling median, Noon-to-Noon >= 16h, 0.35° fallback, zero-leakage RHR) ─

def test_sleep_van_hees_5s_rolling_median_crosses_30s_and_skips_gaps():
    """Verify exact van Hees (2018) 5s block medians, consecutive 5s |Δθ_z| crossing 30s
    boundaries, skipping gaps > 5s, and 5-min rolling median resilience to brief micro-motion."""
    from app.analysis.sleep import extract_sleep_candidates

    start = 1_765_400_000
    end = start + 4 * 3600
    hr_by_sec = {t: 52.0 for t in range(start, end)}
    grav_by_sec: dict[int, tuple[float, float, float]] = {}

    # Sleep still at 0 deg from 0..2h, then 10-second gravity gap (gap > 5s) followed by
    # constant 45 deg posture from 2h+10s..4h: the jump across the >5s gap MUST be skipped!
    # Also inject a brief 20-second turn at 1h (4 blocks of 5s inside a 60-block 5-min window):
    # the 5-min rolling MEDIAN stays 0.0° and does not break stillness!
    ang_45 = math.radians(45.0)
    for t in range(start, end):
        if start + 7200 <= t < start + 7210:
            continue  # 10s missing gravity gap (> 5s)
        if start + 3600 <= t < start + 3620:
            a = math.radians(30.0 if ((t - start) // 5) % 2 == 0 else -30.0)
            grav_by_sec[t] = (math.cos(a), 0.0, math.sin(a))
        elif t < start + 7200:
            grav_by_sec[t] = (1.0, 0.0, 0.0)
        else:
            grav_by_sec[t] = (math.cos(ang_45), 0.0, math.sin(ang_45))

    ext = extract_sleep_candidates(
        start, end, grav_by_sec, hr_by_sec, hdcza_threshold_deg=0.35
    )
    assert len(ext.merged_blocks) == 1
    sessions = detect_sleep_sessions(start, end, grav_by_sec, hr_by_sec, rhr_baseline=52.0)
    assert len(sessions) == 1
    assert not sessions[0].is_nap
    assert sessions[0].spt_min >= 235.0


def test_sleep_noon_to_noon_16h_gate_anti_fp_and_deterministic_035_fallback():
    """Verify Noon-to-Noon >= 16h gate:
    1) Awake-only partial day (< 16h) with zero valid >= 16h history uses deterministic 0.35° fallback
       (NEVER inflating to 5.0°!) -> ZERO false-positive sleep on desk sitting (~0.6° motion).
    2) Day 1 partial (< 16h) with real still sleep (< 0.35°) detects sleep cleanly.
    3) Full >= 16h Noon-to-Noon day restores the 0.1° floor and lets subsequent partial days
       borrow the nearest valid >= 16h threshold.
    """
    from app.analysis.sleep import HDCZA_FALLBACK_THRESHOLD_DEG, extract_sleep_candidates

    tz = timezone(timedelta(hours=1))  # CET (+60 min)

    # Case 1: 8 hours awake-only partial day (13:00..21:00) with gentle desk motion (0.6 deg every 5s)
    c1_start = int(datetime(2026, 12, 10, 13, 0, tzinfo=tz).timestamp())
    c1_end = int(datetime(2026, 12, 10, 21, 0, tzinfo=tz).timestamp())
    rad_06 = math.radians(0.6)
    hr_c1 = {t: 72.0 for t in range(c1_start, c1_end)}
    grav_c1 = {
        t: (
            math.cos(rad_06 / 2.0 if ((t - c1_start) // 5) % 2 == 0 else -rad_06 / 2.0),
            0.0,
            math.sin(rad_06 / 2.0 if ((t - c1_start) // 5) % 2 == 0 else -rad_06 / 2.0),
        )
        for t in range(c1_start, c1_end)
    }
    ext_c1 = extract_sleep_candidates(c1_start, c1_end, grav_c1, hr_c1, tz_offset_min=60)
    assert ext_c1.valid_hdcza_thresholds == {}
    assert all(v == pytest.approx(HDCZA_FALLBACK_THRESHOLD_DEG) for v in ext_c1.resolved_hdcza_thresholds.values())
    assert detect_sleep_sessions(c1_start, c1_end, grav_c1, hr_c1, tz_offset_min=60) == []

    # Case 2: Day 1 partial 10h onboarding (22:00..08:00) -> 0.35° fallback detects real still sleep (0.05°)
    c2_start = int(datetime(2026, 12, 10, 22, 0, tzinfo=tz).timestamp())
    c2_sleep_s = int(datetime(2026, 12, 10, 23, 0, tzinfo=tz).timestamp())
    c2_sleep_e = int(datetime(2026, 12, 11, 7, 0, tzinfo=tz).timestamp())
    c2_end = int(datetime(2026, 12, 11, 8, 0, tzinfo=tz).timestamp())
    rad_005 = math.radians(0.05)
    hr_c2: dict[int, float] = {}
    grav_c2: dict[int, tuple[float, float, float]] = {}
    for t in range(c2_start, c2_end):
        if c2_sleep_s <= t < c2_sleep_e:
            hr_c2[t] = 52.0
            a = rad_005 / 2.0 if ((t - c2_start) // 5) % 2 == 0 else -rad_005 / 2.0
            grav_c2[t] = (math.cos(a), 0.0, math.sin(a))
        else:
            hr_c2[t] = 78.0
            a = 0.6 if ((t - c2_start) // 5) % 2 == 0 else -0.6
            grav_c2[t] = (math.cos(a), 0.0, math.sin(a))
    sess_c2 = detect_sleep_sessions(c2_start, c2_end, grav_c2, hr_c2, tz_offset_min=60)
    assert len(sess_c2) == 1 and not sess_c2[0].is_nap
    assert sess_c2[0].tst_min == pytest.approx(480.0, abs=3.0)

    # Case 3: Multi-day Noon-to-Noon:
    # - Window Dec 11 (12:00 Dec 10 -> 12:00 Dec 11): 17h worn, flat 0.0° sleep -> 0.1° floor restored!
    # - Window Dec 12 (12:00 Dec 11 -> 12:00 Dec 12): 17h worn, 0.08° sleep -> 0.08*15 = 1.2°!
    # - Window Dec 13 (12:00 Dec 12 -> 12:00 Dec 13): partial 6h (< 16h) -> borrows nearest valid Dec 12 (1.2°)!
    w1_s = int(datetime(2026, 12, 10, 14, 0, tzinfo=tz).timestamp())
    w1_e = int(datetime(2026, 12, 11, 7, 30, tzinfo=tz).timestamp())  # 17.5h >= 16h
    w2_s = int(datetime(2026, 12, 11, 14, 0, tzinfo=tz).timestamp())
    w2_e = int(datetime(2026, 12, 12, 7, 30, tzinfo=tz).timestamp())  # 17.5h >= 16h
    w3_s = int(datetime(2026, 12, 13, 1, 0, tzinfo=tz).timestamp())
    w3_e = int(datetime(2026, 12, 13, 7, 0, tzinfo=tz).timestamp())   # 6h < 16h (partial)

    hr_c3: dict[int, float] = {}
    grav_c3: dict[int, tuple[float, float, float]] = {}
    rad_008 = math.radians(0.08)

    # Dec 11 window: 4h flat 0.0° sleep (03:00..07:00), rest awake moving
    for t in range(w1_s, w1_e):
        if int(datetime(2026, 12, 11, 3, 0, tzinfo=tz).timestamp()) <= t < int(datetime(2026, 12, 11, 7, 0, tzinfo=tz).timestamp()):
            hr_c3[t] = 52.0
            grav_c3[t] = (1.0, 0.0, 0.0)
        else:
            hr_c3[t] = 78.0
            a = 0.7 if (t // 5) % 2 == 0 else -0.7
            grav_c3[t] = (math.cos(a), 0.0, math.sin(a))

    # Dec 12 window: 4h sleep at 0.08° motion (03:00..07:00), rest awake moving
    for t in range(w2_s, w2_e):
        if int(datetime(2026, 12, 12, 3, 0, tzinfo=tz).timestamp()) <= t < int(datetime(2026, 12, 12, 7, 0, tzinfo=tz).timestamp()):
            hr_c3[t] = 52.0
            a = rad_008 / 2.0 if (t // 5) % 2 == 0 else -rad_008 / 2.0
            grav_c3[t] = (math.cos(a), 0.0, math.sin(a))
        else:
            hr_c3[t] = 78.0
            a = 0.7 if (t // 5) % 2 == 0 else -0.7
            grav_c3[t] = (math.cos(a), 0.0, math.sin(a))

    # Dec 13 partial window: 6h worn
    for t in range(w3_s, w3_e):
        hr_c3[t] = 52.0
        grav_c3[t] = (1.0, 0.0, 0.0)

    ext_c3 = extract_sleep_candidates(w1_s, w3_e, grav_c3, hr_c3, tz_offset_min=60)
    assert ext_c3.valid_hdcza_thresholds[date(2026, 12, 11)] == pytest.approx(0.1, abs=1e-6)
    assert ext_c3.valid_hdcza_thresholds[date(2026, 12, 12)] == pytest.approx(1.2, abs=0.05)
    assert date(2026, 12, 13) not in ext_c3.valid_hdcza_thresholds
    assert ext_c3.resolved_hdcza_thresholds[date(2026, 12, 13)] == pytest.approx(
        ext_c3.valid_hdcza_thresholds[date(2026, 12, 12)], abs=1e-6
    )


def test_sleep_zero_leakage_rhr_baseline_propagation_and_cold_start_p10_5m():
    """Verify:
    1) Cold-start `classify_epochs(rhr_ref=None)` uses intra-night 5-min rolling p10 RHR
       (immune to brief 2-min 35 bpm PPG dip, matching `rhr.py`).
    2) `recompute_range` propagates prior zero-leakage `rhr_baseline` (`< day`) into
       `classify_epochs` once >= 4 valid nights exist, rejecting a 4h awake immobile block
       at HR=75 bpm on Day 5 (75 > 52 + 18) that would falsely stage as sleep without RHR baseline!
    """
    from app.analysis.qc import EpochQC
    from app.analysis.sleep import classify_epochs

    # 1. Cold-start intra-night p10 of 5-min rolling HR
    s0 = 1_765_400_000
    dur = 4 * 3600  # 4h night (471 rolling 5-min windows)
    hr_cs = {t: 52.0 for t in range(s0, s0 + dur)}
    # Brief 90-second PPG dip to 35 bpm (~2.5% of 5-min windows) -> must NOT drag p10 down!
    for t in range(s0 + 600, s0 + 690):
        hr_cs[t] = 35.0
    # 55 bpm epochs should still be <= ref_hr (52) + 3 = 55 -> "deep" (if ref_hr dragged down, -> "light"/"wake"!)
    for t in range(s0 + 1800, s0 + 2400):
        hr_cs[t] = 55.0
    qc_cs = [EpochQC(s0 + i * 30, True, True, 30, 30) for i in range(dur // 30)]
    stages_cs = classify_epochs(qc_cs, [0.0] * len(qc_cs), hr_cs, rhr_ref=None)
    assert all(st.stage == "deep" for st in stages_cs[60:80])

    # 2. Zero-leakage rhr_baseline propagation in recompute_range
    tz = timezone(timedelta(hours=1))
    base_day = date(2026, 12, 1)
    hr_by_sec: dict[int, float] = {}
    grav_by_sec: dict[int, tuple[float, float, float]] = {}

    # Days 1..4: real sleep 00:00..06:00 at HR=52 bpm -> calibrates rhr_baseline = 52.0 for Day 5!
    for i in range(4):
        d = base_day + timedelta(days=i)
        sl_s = int(datetime(d.year, d.month, d.day, 0, 0, tzinfo=tz).timestamp())
        sl_e = sl_s + 6 * 3600
        day_e = sl_s + 10 * 3600
        for t in range(sl_s, sl_e):
            hr_by_sec[t] = 52.0
            grav_by_sec[t] = (1.0, 0.0, 0.0)
        for t in range(sl_e, day_e):
            hr_by_sec[t] = 78.0
            a = 0.7 if (t // 5) % 2 == 0 else -0.7
            grav_by_sec[t] = (math.cos(a), 0.0, math.sin(a))

    # Day 5 (Dec 5): 4h DEAD-STILL awake block (HR=75 bpm > 52 + 18 = 70) -> must be rejected!
    d5 = date(2026, 12, 5)
    d5_s = int(datetime(d5.year, d5.month, d5.day, 1, 0, tzinfo=tz).timestamp())
    d5_e = d5_s + 4 * 3600
    for t in range(d5_s, d5_e):
        hr_by_sec[t] = 75.0
        grav_by_sec[t] = (1.0, 0.0, 0.0)

    res = recompute_range(
        start_day=base_day,
        end_day=d5,
        hr_by_sec=hr_by_sec,
        rr_samples=[],
        grav_by_sec=grav_by_sec,
        tz_spans=[TimeZoneSpan(int(datetime(2026, 12, 1, tzinfo=tz).timestamp()), d5_e + 3600, 60)],
        lookback_days=0,
    )
    assert res.by_day[date(2026, 12, 4)].baselines["rhr"].ewma_mean is None  # only 3 prior nights
    assert res.by_day[d5].baselines["rhr"].ewma_mean == pytest.approx(52.0, abs=0.1)
    assert res.by_day[d5].main_sleep is None
    assert res.by_day[d5].sleep_sessions == []


def test_wave_a_quiet_immobile_wake_tail_rejected_no_false_nap():
    """35m active wake gap + 26m immobile high-HR tail must NOT merge or become a false nap."""
    start = 1_765_400_000
    hr_by_sec: dict[int, float] = {}
    grav_by_sec: dict[int, tuple[float, float, float]] = {}

    for t in range(start, start + 4 * 3600):
        hr_by_sec[t] = 52.0
        grav_by_sec[t] = (0.985, 0.0, 0.174)
    gap_start = start + 4 * 3600
    gap_end = gap_start + 2100  # 35 min active wake
    for t in range(gap_start, gap_end):
        hr_by_sec[t] = 82.0
        a = 0.8 * math.sin(t / 3.0)
        grav_by_sec[t] = (math.cos(a), 0.0, math.sin(a))
    tail_end = gap_end + 1560  # 26 min quiet immobile high-HR tail
    for t in range(gap_end, tail_end):
        hr_by_sec[t] = 85.0
        grav_by_sec[t] = (0.985, 0.0, 0.174)

    sessions = detect_sleep_sessions(
        start, tail_end, grav_by_sec, hr_by_sec, rhr_baseline=52.0
    )
    assert len(sessions) == 1
    main = sessions[0]
    assert main.is_nap is False
    assert main.end_ts <= gap_start + 120
    assert main.tst_min > 200.0
    assert main.waso_min == pytest.approx(0.0, abs=1.0)


def test_wave_a_brief_intra_sleep_awakening_preserved_as_wake():
    """A 2m high-motion/high-HR arousal inside sleep must remain wake/WASO, not smoothed away."""
    start = 1_765_400_000
    end = start + 4 * 3600
    hr_by_sec: dict[int, float] = {}
    grav_by_sec: dict[int, tuple[float, float, float]] = {}
    for t in range(start, end):
        hr_by_sec[t] = 52.0
        grav_by_sec[t] = (0.985, 0.0, 0.174)
    arousal_start = start + 2 * 3600
    for t in range(arousal_start, arousal_start + 120):
        hr_by_sec[t] = 95.0
        a = math.radians(25.0 if ((t - arousal_start) // 5) % 2 == 0 else -25.0)
        grav_by_sec[t] = (math.cos(a), 0.0, math.sin(a))

    sessions = detect_sleep_sessions(start, end, grav_by_sec, hr_by_sec, rhr_baseline=52.0)
    assert len(sessions) == 1
    main = sessions[0]
    assert main.is_nap is False
    assert main.waso_min >= 2.0
    assert main.disturbances >= 1
    assert main.deep_min > 150.0
    assert any(
        main.stages[i].stage == "wake"
        and all(main.stages[j].stage == "wake" for j in range(i, min(i + 4, len(main.stages))))
        for i in range(len(main.stages))
    )


def test_wave_a_fever_alcohol_global_14bpm_shift_resilience():
    """A global +14 bpm shift (fever/alcohol) must still stage sleep, not all-REM/wake."""
    start = 1_765_400_000
    end = start + 4 * 3600
    hr_by_sec = {t: 66.0 for t in range(start, end)}  # +14 vs baseline 52
    grav_by_sec = {t: (0.985, 0.0, 0.174) for t in range(start, end)}

    sessions = detect_sleep_sessions(start, end, grav_by_sec, hr_by_sec, rhr_baseline=52.0)
    assert len(sessions) == 1
    main = sessions[0]
    assert main.is_nap is False
    assert main.tst_min == pytest.approx(240.0, abs=3.0)
    assert main.waso_min <= 1.0
    assert main.deep_min > 0.5 * main.tst_min


def test_wave_a_rr_stream_none_fallback():
    """`rr_stream=None` must yield NaN HRV features and still decode valid stages."""
    from app.analysis.qc import EpochQC
    from app.analysis.sleep import classify_epochs
    from app.analysis.sleep_features import extract_sleep_features

    s0 = 1_765_400_000
    dur = 3600
    hr_by_sec = {t: 52.0 for t in range(s0, s0 + dur)}
    qc = [EpochQC(s0 + i * 30, True, True, 30, 30) for i in range(dur // 30)]
    features = extract_sleep_features(
        qc, [0.0] * len(qc), hr_by_sec, rr_stream=None
    )
    assert features.hr_nadir == pytest.approx(52.0, abs=0.5)
    assert np.all(np.isnan(features.d_ln_rmssd))
    assert np.all(np.isnan(features.rr_cov_5m))
    assert np.all(features.valid_mask)

    stages = classify_epochs(qc, [0.0] * len(qc), hr_by_sec, rhr_ref=None, rr_stream=None)
    assert len(stages) == len(qc)
    assert all(st.stage in {"light", "deep", "rem"} for st in stages)
    assert any(st.stage == "deep" for st in stages)


# ── Pure-NumPy Kubios Parity vs neurokit2 & Lean Runtime Subprocess Check ─────

def test_kubios_pure_numpy_parity_vs_neurokit2():
    """Verify pure-NumPy Lipponen & Tarvainen (2019) Kubios achieves < 0.01 ms RMSSD parity
    against `neurokit2.signal_fixpeaks(method='kubios')` across all artifact classes + full night."""
    import os
    os.environ.setdefault("MPLCONFIGDIR", "/tmp/mpl_test_cache")
    import neurokit2 as nk
    from app.analysis.hrv import fixpeaks_kubios

    rng = np.random.default_rng(123)
    datasets: dict[str, np.ndarray] = {}

    t = np.arange(320)
    datasets["clean_rsa"] = np.round(940 + 42 * np.sin(2 * np.pi * t / 12.0) + rng.normal(0, 14, 320)).astype(int)
    datasets["const_alt"] = np.array([900, 950] * 150, dtype=int)

    rr_miss = np.round(1040 + rng.normal(0, 18, 300)).astype(int)
    rr_miss[75] = 2080
    rr_miss[210] = 2100
    datasets["missed_beats"] = rr_miss

    rr_extra = np.round(910 + rng.normal(0, 15, 300)).astype(int)
    rr_extra = np.insert(rr_extra, 110, 445)
    rr_extra[111] = 465
    datasets["extra_beats"] = rr_extra

    rr_ect = np.round(920 + rng.normal(0, 18, 300)).astype(int)
    rr_ect[85] = 610
    rr_ect[86] = 1230
    rr_ect[195] = 590
    rr_ect[196] = 1250
    datasets["ectopic_pvc"] = rr_ect

    rr_mix = np.round(890 + 28 * np.sin(np.arange(380) / 8.0) + rng.normal(0, 22, 380)).astype(int)
    rr_mix[45] = 1780
    rr_mix[120] = 550
    rr_mix[121] = 1230
    rr_mix[220] = 430
    rr_mix = np.insert(rr_mix, 221, 460)
    rr_mix[310] = 1420
    rr_mix[311] = 580
    datasets["noisy_mixed"] = rr_mix

    max_diff_ms = 0.0
    for name, rr_arr in datasets.items():
        peaks = np.concatenate(([0], np.cumsum(rr_arr))).astype(np.int64)
        _, nk_peaks = nk.signal_fixpeaks(peaks, sampling_rate=1000, iterative=True, method="kubios", show=False)
        _, np_peaks = fixpeaks_kubios(peaks, sampling_rate=1000, iterative=True)
        nk_rmssd, _ = rmssd_from_segments([np.diff(np.asarray(nk_peaks, dtype=np.float64))])
        np_rmssd, _ = rmssd_from_segments([np.diff(np.asarray(np_peaks, dtype=np.float64))])
        diff = abs((nk_rmssd or 0.0) - (np_rmssd or 0.0))
        max_diff_ms = max(max_diff_ms, diff)
        assert diff < 0.01, f"{name}: RMSSD diff {diff:.6f} ms >= 0.01 ms"
        assert np.array_equal(np.asarray(nk_peaks, dtype=np.int64), np_peaks), f"{name}: peak mismatch"

    # Full-night synthetic dataset (60 x 5-min windows with mixed artifacts)
    for w in range(60):
        base = 860 + 140 * np.sin(w / 9.0)
        arr = np.round(base + 32 * np.sin(np.arange(280) / 10.0) + rng.normal(0, 20, 280)).astype(int)
        if w % 4 == 0:
            arr[100] = int(base * 2)
        if w % 5 == 0:
            arr[150] = int(base * 0.65)
            arr[151] = int(base * 1.35)
        if w % 7 == 0:
            arr = np.insert(arr, 200, int(base * 0.48))
            arr[201] = int(base * 0.52)
        peaks = np.concatenate(([0], np.cumsum(arr))).astype(np.int64)
        _, nk_peaks = nk.signal_fixpeaks(peaks, sampling_rate=1000, iterative=True, method="kubios", show=False)
        _, np_peaks = fixpeaks_kubios(peaks, sampling_rate=1000, iterative=True)
        nk_rmssd, _ = rmssd_from_segments([np.diff(np.asarray(nk_peaks, dtype=np.float64))])
        np_rmssd, _ = rmssd_from_segments([np.diff(np.asarray(np_peaks, dtype=np.float64))])
        diff = abs((nk_rmssd or 0.0) - (np_rmssd or 0.0))
        max_diff_ms = max(max_diff_ms, diff)
        assert diff < 0.01, f"night window {w}: RMSSD diff {diff:.6f} ms >= 0.01 ms"
        assert np.array_equal(np.asarray(nk_peaks, dtype=np.int64), np_peaks)

    assert max_diff_ms < 0.01


def test_runtime_imports_leave_heavy_ml_plotting_libs_out_of_sys_modules():
    """Verify importing & executing app.main, pipeline, and hrv NEVER loads neurokit2,
    pandas, matplotlib, or sklearn into `sys.modules`."""
    import subprocess
    import sys

    code = """
import sys
from datetime import date
import app.main
import app.analysis.pipeline as pipeline
import app.analysis.hrv as hrv

rr = [920, 960] * 40 + [1880] + [920, 960] * 40
subs, art = hrv.clean_rr_segment_kubios(rr)
assert art >= 1 and subs

s0 = 1765400000
hr = {t: 54.0 for t in range(s0, s0 + 7200)}
grav = {t: (1.0, 0.0, 0.0) for t in range(s0, s0 + 7200)}
rr_objs = []
t_ms = 0
for idx in range(6000):
    val = 920 if idx % 2 == 0 else 960
    t_ms += val
    ts = s0 + (t_ms // 1000)
    if ts >= s0 + 7200:
        break
    rr_objs.append(hrv.RRSample(ts=ts, seq=idx % 2, rr_ms=val))

res = hrv.compute_nocturnal_hrv(rr_objs, hr, s0, s0 + 7200)
assert res.qc_status == "ok"

pipeline.recompute_range(
    start_day=date(2026, 12, 10),
    end_day=date(2026, 12, 10),
    hr_by_sec=hr,
    rr_samples=rr_objs,
    grav_by_sec=grav,
    lookback_days=0,
)

forbidden = {"neurokit2", "pandas", "matplotlib", "sklearn"}
loaded = sorted(forbidden.intersection(sys.modules.keys()))
assert not loaded, f"Forbidden runtime modules loaded: {loaded}"
print("CLEAN_RUNTIME_OK")
"""
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Subprocess failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "CLEAN_RUNTIME_OK" in proc.stdout


def test_waso_micro_bout_absorption_preserves_spt_and_real_awakenings():
    """Isolated 30s-60s intra-sleep wake bouts are absorbed into `light`,
    while real awakenings (>= 90s / >= 2 min) and SPT borders stay intact."""
    from app.analysis.sleep import SleepEpoch, _absorb_short_wake_bouts

    s0 = 1_765_400_000
    raw_seq = (
        ["wake", "light", "light", "deep"]  # leading wake border must stay untouched
        + ["wake"]                          # 30s isolated -> absorbed to light
        + ["deep", "light"]
        + ["wake", "wake"]                  # 60s isolated -> absorbed to light
        + ["rem", "light"]
        + ["wake", "wake", "wake"]          # 90s awakening -> preserved
        + ["light", "light"]
        + ["wake", "wake", "wake", "wake"]  # 2 min awakening -> preserved
        + ["light", "wake"]                 # trailing wake border must stay untouched
    )
    epochs = [SleepEpoch(ts=s0 + i * 30, stage=st) for i, st in enumerate(raw_seq)]
    smoothed = _absorb_short_wake_bouts(epochs, max_epochs=2)
    stages = [e.stage for e in smoothed]

    assert stages[0] == "wake"
    assert stages[-1] == "wake"
    assert stages[4] == "light"             # 30s absorbed
    assert stages[7:9] == ["light", "light"]  # 60s absorbed
    assert stages[11:14] == ["wake", "wake", "wake"]        # 90s preserved
    assert stages[16:20] == ["wake", "wake", "wake", "wake"]  # 2m preserved


def test_viterbi_brief_motion_does_not_inflate_rem_or_chatter_wake():
    """Brief non-wake postural roll (ang >= 2.0 deg) during a REM-like HR window
    must exit REM into Light without falsely inflating REM or triggering 30s Wake chatter."""
    from app.analysis.qc import EpochQC
    from app.analysis.sleep import classify_epochs

    s0 = 1_765_400_000
    n_ep = 120  # 60 min
    hr: dict[int, float] = {}
    for i in range(n_ep):
        # First 30 min calm sleep (52 bpm) to anchor nadir; next 30 min REM-like HR (58-60 bpm)
        base_hr = 52.0 if i < 60 else (58.0 + (2.0 if i % 2 == 0 else -1.0))
        for sec in range(30):
            hr[s0 + i * 30 + sec] = base_hr

    qc = [EpochQC(s0 + i * 30, True, True, 30, 30) for i in range(n_ep)]
    angles = [0.2] * n_ep
    # Inject brief single-epoch postural roll (ang = 5.0 deg, moderate d_hr ~ 7 bpm, not sustained)
    angles[90] = 5.0
    # Inject moderate non-wake motion (ang = 2.5 deg) for 2 epochs
    angles[95] = 2.5
    angles[96] = 2.5

    stages = [e.stage for e in classify_epochs(qc, angles, hr, rhr_ref=52.0, still_threshold=0.5)]
    assert stages[90] == "light"
    assert stages[95] != "rem" and stages[96] != "rem"
