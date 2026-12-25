#!/usr/bin/env python3
"""Deterministic synthetic biometric dataset generator for the OpenStrap zero-hardware demo.

Generates 21 consecutive days of physiologically coherent 1 Hz wearable telemetry,
beat-to-beat nocturnal RR intervals (with respiratory sinus arrhythmia for Lomb-Scargle
EDR and ~1.5% synthetic artifacts for Kubios-parity cleaning), 4-stage sleep architecture
with realistic WASO and occasional BLE gaps (`unknown`), relative nocturnal skin
temperature (including one elevated thermal-deviation night), observational SpO2 bursts,
15-minute CoreMotion pedometer buckets (plus phone-free locomotor sessions for hybrid
step fusion), and 10 mixed workouts with +180 s post-workout HR recovery curves.

After seeding the raw hypertables, this script invokes the real Python metrics engine
(`PostgresStore.recompute_device_metrics`) so 100% of metrics displayed in the Web App
and API are computed by the production signal-processing pipeline.

Usage:
    python scripts/seed_demo_data.py --days 21 --seed 42
    python scripts/seed_demo_data.py --if-empty
    python scripts/seed_demo_data.py --reset
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, time, timedelta, timezone
import io
import math
import os
from pathlib import Path
import random
import sys
import uuid

import numpy as np

# Ensure `src/backend` is importable whether invoked from repo root or inside container (/app).
_HERE = Path(__file__).resolve()
for _candidate in (_HERE.parents[1] / "src" / "backend", _HERE.parents[1]):
    if (_candidate / "app").is_dir():
        sys.path.insert(0, str(_candidate))
        break

from app.config import Settings
from app.migrations import apply_migrations
from app.store import PostgresStore


DEFAULT_DEVICE_ID = "DEMO-STRAP-01"
DEFAULT_DEVICE_NAME = "OpenStrap Demo"
DEFAULT_FIRMWARE = "41.16.2.0"


def _utc_ts(d: date, hour: float) -> int:
    base = datetime.combine(d, time(0, 0), tzinfo=timezone.utc)
    return int((base + timedelta(hours=hour)).timestamp())


def _iso_utc(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _copy_rows(cur, table: str, columns: tuple[str, ...], rows: list[tuple]) -> int:
    if not rows:
        return 0
    col_list = ", ".join(columns)
    with cur.copy(f"COPY {table} ({col_list}) FROM STDIN") as copy:
        for row in rows:
            copy.write_row(row)
    return len(rows)


def _device_has_metrics(conn, device_id: str) -> bool:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT EXISTS (SELECT 1 FROM derived_daily_metrics WHERE device_id = %s);",
            (device_id,),
        )
        row = cur.fetchone()
        return bool(row and row[0])


def _wipe_device(conn, device_id: str) -> None:
    tables = (
        "derived_baselines",
        "derived_daily_metrics",
        "derived_sleep_sessions",
        "manual_workouts",
        "user_profile_history",
        "ios_pedometer_buckets",
        "battery_samples",
        "device_events",
        "spo2_samples",
        "skin_temp_samples",
        "resp_samples",
        "gravity_samples",
        "rr_intervals",
        "hr_samples",
        "raw_batches",
        "client_flight_events",
        "devices",
    )
    with conn.cursor() as cur:
        for tbl in tables:
            cur.execute(f"DELETE FROM {tbl} WHERE device_id = %s;", (device_id,))
    conn.commit()


def _build_workout_plan(start_day: date, days: int) -> list[dict]:
    """Curated mix of 10 workouts across the 21-day window."""
    # (day_offset from start_day, start_hour_utc, duration_min, category, peak_hr, avg_hr, srpe, protocol, phone_absent, tags, notes)
    templates = [
        (1, 17.5, 55, "strength", 142, 114, 7, "passive", False, ["indoor", "upper"], "Upper body hypertrophy session"),
        (3, 18.0, 75, "padel", 174, 146, 8, "active", True, ["outdoor", "match"], "Competitive doubles match (phone in bag)"),
        (5, 7.5, 45, "cycling", 156, 134, 6, "active", False, ["zone2", "indoor"], "Steady aerobic base ride"),
        (7, 17.0, 50, "strength", 138, 110, 8, "passive", False, ["indoor", "lower"], "Lower body strength — squats and RDLs"),
        (9, 18.0, 38, "running", 182, 158, 8, "active", False, ["outdoor", "tempo"], "Threshold 7 km tempo run"),
        (11, 18.5, 70, "padel", 171, 143, 7, "active", True, ["outdoor", "match"], "Evening doubles session (phone in bag)"),
        (13, 12.0, 42, "walking", 118, 102, 3, "passive", False, ["outdoor", "recovery"], "Active recovery brisk walk"),
        (15, 17.5, 55, "strength", 144, 116, 8, "passive", False, ["indoor", "fullbody"], "Full-body compound strength block"),
        (17, 18.0, 32, "hiit", 186, 162, 9, "active", False, ["intervals", "indoor"], "4x4 min VO2 intervals on bike"),
        (19, 17.0, 50, "cycling", 160, 138, 6, "active", False, ["zone2", "indoor"], "Aerobic tempo spin"),
    ]
    plan: list[dict] = []
    for idx, (off, hr_start, dur_m, cat, peak, avg, srpe, proto, no_phone, tags, notes) in enumerate(templates, 1):
        if off >= days:
            continue
        d = start_day + timedelta(days=off)
        s_ts = _utc_ts(d, hr_start)
        e_ts = s_ts + dur_m * 60
        plan.append(
            {
                "workout_id": f"demo-wk-{idx:02d}",
                "day": d,
                "start_ts": s_ts,
                "end_ts": e_ts,
                "duration_min": dur_m,
                "category": cat,
                "peak_hr": peak,
                "avg_hr": avg,
                "srpe": srpe,
                "recovery_protocol": proto,
                "phone_absent": no_phone,
                "tags": tags,
                "notes": notes,
            }
        )
    return plan


def seed_demo_dataset(
    *,
    device_id: str = DEFAULT_DEVICE_ID,
    days: int = 21,
    seed: int = 42,
    end_day: date | None = None,
    if_empty: bool = False,
    reset: bool = False,
) -> dict:
    import psycopg

    rng = np.random.default_rng(seed)
    py_rng = random.Random(seed)

    cfg = Settings.from_env()

    with psycopg.connect(**cfg.db_connect_kwargs()) as conn:
        apply_migrations(conn, cfg.migrations_dir)
        if if_empty and _device_has_metrics(conn, device_id):
            print(f"[seed_demo_data] Device '{device_id}' already populated; skipping (--if-empty).")
            return {"skipped": True, "device_id": device_id}

        if reset or _device_has_metrics(conn, device_id):
            _wipe_device(conn, device_id)

        # Anchor window so the last completed day is yesterday (or today - 1) and today has
        # morning sleep + partial daytime intraday HR, making the dashboard feel live!
        today_utc = end_day or datetime.now(timezone.utc).date()
        start_day = today_utc - timedelta(days=days - 1)
        now_utc_ts = int(datetime.now(timezone.utc).timestamp())
        # Cap samples to current time if end_day is today so no future timestamps exist
        horizon_end_ts = (
            min(now_utc_ts, _utc_ts(today_utc, 23.95))
            if end_day is None
            else _utc_ts(today_utc, 21.0)
        )
        # Ensure today always has at least up to 14:00 UTC if running early in the morning UTC
        if horizon_end_ts < _utc_ts(today_utc, 12.0):
            today_utc = today_utc - timedelta(days=1)
            start_day = today_utc - timedelta(days=days - 1)
            horizon_end_ts = _utc_ts(today_utc, 21.0)

        sim_start_ts = _utc_ts(start_day - timedelta(days=1), 18.0)

        workouts = _build_workout_plan(start_day, days)
        workout_by_span = [(w["start_ts"], w["end_ts"], w) for w in workouts]

        # 1. Insert device + profile history
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO devices (device_id, mac, name, firmware_version, first_seen, last_seen)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (device_id) DO UPDATE SET
                    name = EXCLUDED.name,
                    firmware_version = EXCLUDED.firmware_version,
                    last_seen = EXCLUDED.last_seen;
                """,
                (
                    device_id,
                    "00:11:22:33:44:55",
                    DEFAULT_DEVICE_NAME,
                    DEFAULT_FIRMWARE,
                    datetime.fromtimestamp(sim_start_ts, tz=timezone.utc),
                    datetime.fromtimestamp(horizon_end_ts, tz=timezone.utc),
                ),
            )
            cur.execute(
                """
                INSERT INTO user_profile_history (
                    device_id, effective_from, height_cm, weight_kg, birth_date,
                    sex, hrmax_override, sleep_target_min, notes
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (device_id, effective_from) DO NOTHING;
                """,
                (
                    device_id,
                    datetime.fromtimestamp(sim_start_ts - 86400, tz=timezone.utc),
                    177.0,
                    72.5,
                    date(1992, 6, 15),
                    "male",
                    191.0,
                    450,
                    "Synthetic demo profile",
                ),
            )
            # Single synthetic raw_batch metadata row so /v1/devices reports realistic sync state
            cur.execute(
                """
                INSERT INTO raw_batches (
                    batch_id, device_id, received_at, device_clock_ref, wall_clock_ref,
                    start_ts, end_ts, packet_count, file_path, sha256, byte_size, tz_offset_min
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (batch_id) DO NOTHING;
                """,
                (
                    "demo-seed-batch-001",
                    device_id,
                    datetime.fromtimestamp(horizon_end_ts, tz=timezone.utc),
                    horizon_end_ts,
                    datetime.fromtimestamp(horizon_end_ts, tz=timezone.utc),
                    datetime.fromtimestamp(sim_start_ts, tz=timezone.utc),
                    datetime.fromtimestamp(horizon_end_ts, tz=timezone.utc),
                    days * 1440,
                    f"{device_id}/demo-seed-batch-001.bin",
                    "0" * 64,
                    days * 65536,
                    0,
                ),
            )

            # Insert manual workouts
            for w in workouts:
                cur.execute(
                    """
                    INSERT INTO manual_workouts (
                        workout_id, device_id, category, start_ts, end_ts,
                        srpe, tags, notes, hrmax_used, recovery_protocol,
                        tz_offset_min, active_duration_s
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (workout_id) DO NOTHING;
                    """,
                    (
                        w["workout_id"],
                        device_id,
                        w["category"],
                        datetime.fromtimestamp(w["start_ts"], tz=timezone.utc),
                        datetime.fromtimestamp(w["end_ts"], tz=timezone.utc),
                        w["srpe"],
                        w["tags"],
                        w["notes"],
                        191.0,
                        w["recovery_protocol"],
                        0,
                        w["duration_min"] * 60,
                    ),
                )

            # Insert battery telemetry samples (every 6h)
            bat_rows = []
            soc = 94.0
            t_bat = sim_start_ts
            while t_bat <= horizon_end_ts:
                charging = soc < 28.0
                if charging:
                    soc = min(98.0, soc + 42.0)
                else:
                    soc = max(18.0, soc - 5.5)
                mv = int(3650 + (soc / 100.0) * 580)
                bat_rows.append(
                    (
                        device_id,
                        datetime.fromtimestamp(t_bat, tz=timezone.utc),
                        round(soc, 1),
                        mv,
                        charging,
                    )
                )
                t_bat += 6 * 3600
            _copy_rows(cur, "battery_samples", ("device_id", "ts", "soc", "mv", "charging"), bat_rows)
        conn.commit()

        # 2. Generate per-day 1 Hz HR, gravity, nocturnal RR, skin_temp, SpO2, and pedometer buckets
        total_hr = 0
        total_rr = 0
        total_grav = 0
        total_temp = 0
        total_spo2 = 0
        total_ped = 0

        # Anomaly night index (e.g. 3 days before end -> visible thermal deviation + recovery dip)
        anomaly_idx = max(0, days - 4)

        for day_idx in range(days):
            d = start_day + timedelta(days=day_idx)
            is_weekend = d.weekday() >= 5
            is_anomaly = day_idx == anomaly_idx

            # Bedtime (previous evening) and wake time (morning of `d`)
            bed_shift_h = (0.45 if is_weekend else 0.0) + float(rng.normal(0.0, 0.22))
            wake_shift_h = (0.55 if is_weekend else 0.0) + float(rng.normal(0.0, 0.20))
            sleep_start_ts = _utc_ts(d - timedelta(days=1), 23.15 + bed_shift_h)
            sleep_end_ts = _utc_ts(d, 6.95 + wake_shift_h)
            if sleep_end_ts - sleep_start_ts < 6.5 * 3600:
                sleep_end_ts = sleep_start_ts + int(7.2 * 3600)

            # Nightly physiological state
            base_rhr = 51.0 + float(rng.normal(0.0, 1.3)) + (4.5 if is_anomaly else 0.0)
            base_rmssd_ms = (46.0 if is_anomaly else 68.0) + float(rng.normal(0.0, 6.5))
            base_rmssd_ms = max(35.0, min(95.0, base_rmssd_ms))
            resp_hz = (0.258 if is_anomaly else 0.235) + float(rng.normal(0.0, 0.006))
            skin_adc_base = 3120.0 + (45.0 if is_anomaly else float(rng.normal(0.0, 6.0)))

            # Define 2 brief WASO windows during the night (3 min each)
            night_dur = sleep_end_ts - sleep_start_ts
            waso_spans = [
                (sleep_start_ts + int(night_dur * 0.36), sleep_start_ts + int(night_dur * 0.36) + 180),
                (sleep_start_ts + int(night_dur * 0.71), sleep_start_ts + int(night_dur * 0.71) + 180),
            ]
            # Inject 1 short BLE gap (`unknown`) on 2 nights so gap handling is visible
            ble_gap_span: tuple[int, int] | None = None
            if day_idx in (days - 2, days - 6):
                g0 = sleep_start_ts + int(night_dur * 0.52)
                ble_gap_span = (g0, g0 + 240)

            # Window for this day's 1 Hz synthesis: from 18:00 prev day (day 0) or 00:00 of d
            # Actually cleanly partition non-overlapping [day_win_start, day_win_end):
            # Each iteration writes [prev_day 21:00, d 21:00) so sleep belongs cleanly to `d`!
            win_start = _utc_ts(d - timedelta(days=1), 21.0)
            win_end = min(_utc_ts(d, 21.0), horizon_end_ts)
            if win_end <= win_start:
                continue

            n_sec = win_end - win_start
            ts_arr = np.arange(win_start, win_end, dtype=np.int64)

            # Build 1 Hz HR & gravity arrays using vectorized NumPy for speed
            hr_arr = np.full(n_sec, base_rhr + 18.0, dtype=np.float64)
            # Circadian daytime curve + realistic low-frequency activity fluctuations
            local_hours = ((ts_arr % 86400) / 3600.0)
            hr_arr += 5.5 * np.sin((local_hours - 9.0) * math.pi / 12.0)
            # Smooth 15-minute physiological wake variability (commute/desk/walk waves)
            wave_nodes = rng.normal(0.0, 5.5, size=(n_sec // 900) + 2)
            node_pos = np.linspace(0.0, float(wave_nodes.size - 1), n_sec)
            hr_arr += np.interp(node_pos, np.arange(wave_nodes.size, dtype=np.float64), wave_nodes)
            # Short morning activity bump around 08:25 and lunchtime movement around 12:45
            hr_arr += 14.0 * np.exp(-0.5 * ((local_hours - 8.4) / 0.35) ** 2)
            hr_arr += 10.0 * np.exp(-0.5 * ((local_hours - 12.75) / 0.4) ** 2)
            hr_arr += rng.normal(0.0, 2.2, size=n_sec)

            # Active wrist motion during wake (5s changing z-angle -> high HDCZA delta)
            block_count = (n_sec + 4) // 5
            wake_angles = rng.uniform(-55.0, 55.0, size=block_count)
            z_angle_deg = np.repeat(wake_angles, 5)[:n_sec] + rng.normal(0.0, 2.5, size=n_sec)

            # Sleep mask & 90-min ultradian sleep cycles
            in_sleep = (ts_arr >= sleep_start_ts) & (ts_arr < sleep_end_ts)
            if np.any(in_sleep):
                s_idx = np.nonzero(in_sleep)[0]
                rel_s = ts_arr[s_idx] - sleep_start_ts
                frac = rel_s / max(1.0, float(night_dur))
                cycle_pos = (rel_s % 5400) / 5400.0  # 90-minute cycles

                # Deep early in night, REM later in night
                is_deep = (frac < 0.55) & (cycle_pos >= 0.18) & (cycle_pos < 0.58)
                is_rem = (frac >= 0.25) & (cycle_pos >= 0.72) & (cycle_pos < 0.94)

                sleep_hr = np.full(s_idx.size, base_rhr + 3.0, dtype=np.float64)
                sleep_hr[is_deep] = base_rhr - 1.2 + rng.normal(0.0, 0.7, size=int(np.sum(is_deep)))
                sleep_hr[is_rem] = base_rhr + 6.5 + rng.normal(0.0, 3.0, size=int(np.sum(is_rem)))
                light_mask = ~(is_deep | is_rem)
                sleep_hr[light_mask] = base_rhr + 2.2 + rng.normal(0.0, 1.4, size=int(np.sum(light_mask)))
                hr_arr[s_idx] = sleep_hr

                # Still wrist posture during sleep (tiny sub-degree jitter)
                sleep_base_angle = float(rng.uniform(-20.0, 20.0))
                sleep_ang = np.full(s_idx.size, sleep_base_angle, dtype=np.float64)
                sleep_ang += rng.normal(0.0, 0.08, size=s_idx.size)
                # Slight postural shift every ~45 min
                posture_steps = (rel_s // 2700) * 1.4
                sleep_ang += posture_steps
                z_angle_deg[s_idx] = sleep_ang

            # Apply brief WASO awakenings (elevated HR + wrist turn)
            for w0, w1 in waso_spans:
                m = (ts_arr >= w0) & (ts_arr < w1)
                if np.any(m):
                    k = int(np.sum(m))
                    hr_arr[m] = base_rhr + 15.0 + rng.normal(0.0, 2.5, size=k)
                    z_angle_deg[m] += rng.uniform(10.0, 28.0, size=k)

            # Overlay workouts + post-workout +180s HRR exponential decay
            active_motion_mask = np.zeros(n_sec, dtype=bool)
            for ws, we, wk in workout_by_span:
                if we + 180 < win_start or ws >= win_end:
                    continue
                m_wk = (ts_arr >= ws) & (ts_arr < we)
                if np.any(m_wk):
                    idx_wk = np.nonzero(m_wk)[0]
                    prog = (ts_arr[idx_wk] - ws) / max(1.0, float(we - ws))
                    # Warmup -> intervals/steady -> high finish near end for clean HRR anchor
                    wave = 0.5 + 0.5 * np.sin(prog * math.pi * (6.0 if wk["category"] in ("hiit", "padel") else 2.5))
                    ramp = np.minimum(1.0, prog * 5.0)
                    wk_hr = (
                        wk["avg_hr"] - 14.0
                        + ramp * ((wk["peak_hr"] - wk["avg_hr"] + 12.0) * (0.45 + 0.55 * wave))
                        + rng.normal(0.0, 2.0, size=idx_wk.size)
                    )
                    # Smooth finish surge in final 12% so HR_peak_end >= 0.65 * HRmax without a flat step
                    end_boost = prog > 0.88
                    if np.any(end_boost):
                        surge = (prog[end_boost] - 0.88) / 0.12
                        target_end = wk["peak_hr"] - 3.5 + rng.normal(0.0, 1.4, size=int(np.sum(end_boost)))
                        wk_hr[end_boost] = wk_hr[end_boost] * (1.0 - 0.75 * surge) + target_end * (0.75 * surge)
                    hr_arr[idx_wk] = np.clip(wk_hr, 85.0, 192.0)
                    if wk["category"] in ("padel", "walking", "running"):
                        active_motion_mask[idx_wk] = True

                # Post-workout recovery curve (+180 s)
                m_rec = (ts_arr >= we) & (ts_arr < we + 180)
                if np.any(m_rec):
                    idx_rec = np.nonzero(m_rec)[0]
                    dt_rec = ts_arr[idx_rec] - we
                    end_hr = max(135.0, float(wk["peak_hr"]) - 4.0)
                    drop_1m = 34.0 if wk["recovery_protocol"] == "passive" else 26.0
                    tau = 55.0 if wk["recovery_protocol"] == "passive" else 75.0
                    target_floor = end_hr - drop_1m * 1.55
                    rec_hr = target_floor + (end_hr - target_floor) * np.exp(-dt_rec / tau)
                    hr_arr[idx_rec] = rec_hr + rng.normal(0.0, 1.0, size=idx_rec.size)

            # Convert z-angle to unit gravity vector (gx, gy, gz) with |g| = 1.0
            rad = np.deg2rad(np.clip(z_angle_deg, -85.0, 85.0))
            az = rng.uniform(0.0, 2.0 * math.pi, size=n_sec)
            # Keep azimuth smooth during sleep so gravity doesn't jump
            if np.any(in_sleep):
                az[in_sleep] = 0.7 + rng.normal(0.0, 0.01, size=int(np.sum(in_sleep)))
            cos_r = np.cos(rad)
            gx = cos_r * np.cos(az)
            gy = cos_r * np.sin(az)
            gz = np.sin(rad)

            # Boost dg/dt on locomotor workouts so hybrid_steps auxiliary motion gate triggers
            if np.any(active_motion_mask):
                a_idx = np.nonzero(active_motion_mask)[0]
                sign_alt = np.where((a_idx % 2) == 0, 0.32, -0.32)
                gx[a_idx] = np.clip(gx[a_idx] + sign_alt, -1.0, 1.0)
                gy[a_idx] = np.clip(gy[a_idx] - sign_alt * 0.7, -1.0, 1.0)

            # Build valid mask (excluding BLE gap)
            keep_mask = np.ones(n_sec, dtype=bool)
            if ble_gap_span is not None:
                keep_mask &= ~((ts_arr >= ble_gap_span[0]) & (ts_arr < ble_gap_span[1]))

            valid_indices = np.nonzero(keep_mask)[0]
            hr_ints = np.clip(np.rint(hr_arr[valid_indices]), 40, 195).astype(int)

            hr_rows = [
                (device_id, datetime.fromtimestamp(int(ts_arr[i]), tz=timezone.utc), int(b))
                for i, b in zip(valid_indices, hr_ints)
            ]
            grav_rows = [
                (
                    device_id,
                    datetime.fromtimestamp(int(ts_arr[i]), tz=timezone.utc),
                    float(gx[i]),
                    float(gy[i]),
                    float(gz[i]),
                )
                for i in valid_indices
            ]

            # 3. Nocturnal beat-to-beat RR intervals with sinusoidal RSA for Lomb-Scargle EDR
            rr_rows: list[tuple] = []
            cur_t = float(sleep_start_ts)
            sec_seq_counter: dict[int, int] = {}
            while cur_t < float(sleep_end_ts):
                t_sec = int(cur_t)
                if ble_gap_span is not None and ble_gap_span[0] <= t_sec < ble_gap_span[1]:
                    cur_t = float(ble_gap_span[1])
                    continue
                idx_local = t_sec - win_start
                inst_hr = float(hr_arr[idx_local]) if 0 <= idx_local < n_sec else base_rhr
                mean_rr = 60000.0 / max(42.0, inst_hr)

                # Stage-aware RSA amplitude so RMSSD matches realistic Deep/Light/REM profile
                rel_t = cur_t - float(sleep_start_ts)
                frac = rel_t / max(1.0, float(night_dur))
                c_pos = (rel_t % 5400.0) / 5400.0
                if frac < 0.55 and 0.18 <= c_pos < 0.58:
                    rsa_amp = base_rmssd_ms * 0.95  # Deep
                elif frac >= 0.25 and 0.72 <= c_pos < 0.94:
                    rsa_amp = base_rmssd_ms * 0.55  # REM
                else:
                    rsa_amp = base_rmssd_ms * 0.75  # Light

                # Sinusoidal respiratory modulation (clean HF peak at resp_hz)
                rr_val = mean_rr + rsa_amp * math.sin(2.0 * math.pi * resp_hz * rel_t) + py_rng.gauss(0.0, 6.0)
                # Inject ~1.4% ectopic/missed-beat artifacts to exercise Kubios cleaning
                if py_rng.random() < 0.014:
                    rr_val *= 1.55 if py_rng.random() < 0.5 else 0.62
                rr_int = max(350, min(1850, int(round(rr_val))))

                seq = sec_seq_counter.get(t_sec, 0)
                sec_seq_counter[t_sec] = seq + 1
                rr_rows.append((device_id, datetime.fromtimestamp(t_sec, tz=timezone.utc), seq, rr_int))
                cur_t += rr_int / 1000.0

            # 4. Nocturnal skin temperature ADC (1 Hz during sleep so nights pass >= 3600 valid-sample QC)
            temp_ts = np.arange(sleep_start_ts, sleep_end_ts, dtype=np.int64)
            if ble_gap_span is not None:
                temp_ts = temp_ts[(temp_ts < ble_gap_span[0]) | (temp_ts >= ble_gap_span[1])]
            elapsed_min = (temp_ts - sleep_start_ts) / 60.0
            warmup = -18.0 * np.exp(-elapsed_min / 15.0)
            temp_vals = np.rint(skin_adc_base + warmup + rng.normal(0.0, 2.5, size=temp_ts.size)).astype(int)
            temp_rows: list[tuple] = [
                (device_id, datetime.fromtimestamp(int(t), tz=timezone.utc), int(v))
                for t, v in zip(temp_ts, temp_vals)
            ]

            # 5. Observational SpO2 bursts (every ~20 min during sleep, 20 s burst)
            spo2_rows: list[tuple] = []
            for b_start in range(sleep_start_ts + 900, sleep_end_ts - 600, 1200):
                burst_val = py_rng.choice([96, 97, 97, 98, 98, 99])
                for offset in range(20):
                    t_sec = b_start + offset
                    if ble_gap_span is not None and ble_gap_span[0] <= t_sec < ble_gap_span[1]:
                        continue
                    spo2_rows.append(
                        (
                            device_id,
                            datetime.fromtimestamp(t_sec, tz=timezone.utc),
                            12400 + py_rng.randint(-150, 150),
                            13200 + py_rng.randint(-150, 150),
                            burst_val,
                        )
                    )

            # 6. 15-minute iPhone CoreMotion pedometer buckets for calendar day `d`
            ped_rows: list[tuple] = []
            day_zero_ts = _utc_ts(d, 0.0)
            day_end_cap = min(_utc_ts(d + timedelta(days=1), 0.0), horizon_end_ts)
            for b0 in range(day_zero_ts, day_end_cap, 900):
                b1 = b0 + 900
                if b1 > day_end_cap:
                    break
                # Check overlap with phone-absent workout -> explicit 0-step bucket so wrist aux triggers!
                overlaps_no_phone = any(
                    w["phone_absent"] and b0 < w["end_ts"] and b1 > w["start_ts"]
                    for w in workouts
                )
                in_sleep_b = b0 < sleep_end_ts and b1 > sleep_start_ts
                hr_of_day = ((b0 % 86400) / 3600.0)
                if in_sleep_b or overlaps_no_phone:
                    steps = 0
                elif 7.5 <= hr_of_day <= 21.5:
                    # Commute / lunch / evening walk peaks
                    if (8.0 <= hr_of_day < 9.0) or (12.5 <= hr_of_day < 13.5) or (18.0 <= hr_of_day < 19.0):
                        steps = py_rng.randint(350, 950)
                    else:
                        steps = py_rng.randint(0, 220) if py_rng.random() < 0.72 else 0
                else:
                    steps = 0
                dist_m = round(steps * 0.74, 1) if steps > 0 else 0.0
                ped_rows.append(
                    (
                        device_id,
                        datetime.fromtimestamp(b0, tz=timezone.utc),
                        datetime.fromtimestamp(b1, tz=timezone.utc),
                        steps,
                        dist_m,
                        "iphone_coremotion",
                    )
                )

            with conn.cursor() as cur:
                total_hr += _copy_rows(cur, "hr_samples", ("device_id", "ts", "bpm"), hr_rows)
                total_grav += _copy_rows(cur, "gravity_samples", ("device_id", "ts", "x", "y", "z"), grav_rows)
                total_rr += _copy_rows(cur, "rr_intervals", ("device_id", "ts", "seq", "rr_ms"), rr_rows)
                total_temp += _copy_rows(cur, "skin_temp_samples", ("device_id", "ts", "raw"), temp_rows)
                total_spo2 += _copy_rows(cur, "spo2_samples", ("device_id", "ts", "red", "ir", "raw_spo2_u86"), spo2_rows)
                total_ped += _copy_rows(
                    cur,
                    "ios_pedometer_buckets",
                    ("device_id", "start_ts", "end_ts", "steps", "distance_m", "source"),
                    ped_rows,
                )
            conn.commit()

    print(
        f"[seed_demo_data] Seeded {days}d raw telemetry for '{device_id}': "
        f"hr={total_hr:,} rr={total_rr:,} grav={total_grav:,} "
        f"temp={total_temp:,} spo2={total_spo2:,} pedometer={total_ped:,} workouts={len(workouts)}"
    )

    # 7. Run the real Python signal-processing pipeline over the seeded window
    store = PostgresStore(cfg.db_connect_kwargs())
    try:
        recomp = store.recompute_device_metrics(
            device_id=device_id,
            start_day=start_day,
            end_day=today_utc,
            tz_offset_min=0,
        )
        daily = store.get_daily_metrics(device_id=device_id, limit=days)
    finally:
        store.close()

    trusted_days = sum(1 for item in daily.items if item.confidence == "trusted")
    latest = daily.items[0] if daily.items else None
    print(
        f"[seed_demo_data] Recomputed {recomp.days_recomputed} days "
        f"({recomp.start_day} -> {recomp.end_day}), "
        f"sleep_sessions={recomp.sleep_sessions_written}, workouts={recomp.workouts_written}, "
        f"trusted_days={trusted_days}"
    )
    if latest:
        print(
            f"[seed_demo_data] Latest day ({latest.day}): "
            f"confidence={latest.confidence}, recovery={latest.recovery}, "
            f"hrv={latest.avg_hrv}ms, rhr={latest.resting_hr}bpm, "
            f"sleep={latest.total_sleep_min}min, resp={latest.resp_rate_bpm}rpm, "
            f"steps={latest.hybrid_steps}"
        )
    return {
        "skipped": False,
        "device_id": device_id,
        "days_recomputed": recomp.days_recomputed,
        "sleep_sessions": recomp.sleep_sessions_written,
        "workouts": recomp.workouts_written,
        "trusted_days": trusted_days,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed deterministic synthetic demo data for OpenStrap.")
    parser.add_argument("--device-id", default=DEFAULT_DEVICE_ID)
    parser.add_argument("--days", type=int, default=21, help="Number of consecutive days (default: 21)")
    parser.add_argument("--seed", type=int, default=42, help="Deterministic RNG seed (default: 42)")
    parser.add_argument("--end-date", default=None, help="Optional YYYY-MM-DD end date (defaults to today UTC)")
    parser.add_argument("--if-empty", action="store_true", help="Exit 0 without changes if device already has metrics")
    parser.add_argument("--reset", action="store_true", help="Wipe and re-seed demo device")
    args = parser.parse_args(argv)

    end_d = date.fromisoformat(args.end_date) if args.end_date else None
    seed_demo_dataset(
        device_id=args.device_id,
        days=max(1, args.days),
        seed=args.seed,
        end_day=end_d,
        if_empty=args.if_empty,
        reset=args.reset,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
