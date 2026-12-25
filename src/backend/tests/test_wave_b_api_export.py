"""End-to-end Wave B Block B1 API, export, coach brief, and lab tests (`v1.1.0-rc1`)."""
from __future__ import annotations

import base64
import csv
from datetime import date, datetime, timedelta, timezone
import io
import math
from pathlib import Path
import struct

from fastapi.testclient import TestClient
import pytest

from app.analysis import FORMULA_VERSION
from app.analysis.calories import compute_bmr_mifflin_st_jeor
from app.config import Settings
from app.main import create_app
from app.store import InMemoryStore
from whoop_protocol import frame_from_payload


AUTH_HEADERS = {"Authorization": "Bearer super-secret-token"}
DEVICE_ID = "DEMO-STRAP-01"


def _make_client(tmp_path: Path) -> tuple[TestClient, InMemoryStore]:
    settings = Settings(
        db_host="whoop-db",
        db_port=5432,
        db_name="whoop",
        db_user="whoop",
        db_password="secret",
        api_token="super-secret-token",
        raw_root=tmp_path / "raw",
        migrations_dir=tmp_path / "migrations",
        ingest_recompute_debounce_s=0.0,
    )
    store = InMemoryStore()
    app = create_app(
        settings=settings,
        store=store,
        run_migrations_on_startup=False,
    )
    return TestClient(app), store


def _historical_v24_frame(
    ts: int,
    *,
    hr: int,
    rr_intervals: list[int],
    gravity: tuple[float, float, float],
    skin_temp_raw: int,
    spo2_u86: int | None = None,
) -> bytes:
    """Build a type-47 HISTORICAL_DATA V24 frame carrying all Wave A/B raw streams."""
    payload = bytearray(89)
    struct.pack_into("<L", payload, 11 - 7, int(ts))
    struct.pack_into("<B", payload, 21 - 7, int(hr))
    rrs = rr_intervals[:4]
    struct.pack_into("<B", payload, 22 - 7, len(rrs))
    for idx, rr_ms in enumerate(rrs):
        struct.pack_into("<H", payload, 23 - 7 + idx * 2, int(rr_ms))
    struct.pack_into("<2H", payload, 68 - 7, 12000, 13000)
    struct.pack_into("<H", payload, 72 - 7, int(skin_temp_raw))
    struct.pack_into(
        "<3f", payload, 40 - 7, float(gravity[0]), float(gravity[1]), float(gravity[2])
    )
    if spo2_u86 is not None:
        struct.pack_into("<H", payload, 80 - 7, 2817)
        struct.pack_into("<H", payload, 86 - 7, int(spo2_u86))
    return frame_from_payload(bytes(payload), type_byte=47, seq=24, cmd=0)


def _build_raw_frames() -> list[bytes]:
    """Build a nocturnal sequence (sinusoidal 16 bpm RSA, skin temp, SpO2 bursts) + morning."""
    day = date(2026, 12, 11)
    sleep_end_dt = datetime(day.year, day.month, day.day, 6, 30, tzinfo=timezone.utc)
    sleep_end = int(sleep_end_dt.timestamp())
    sleep_start = sleep_end - 190 * 60
    pre_start = sleep_start - 30 * 60
    day_end = int(datetime(day.year, day.month, day.day, 9, 30, tzinfo=timezone.utc).timestamp())

    # Beat-aligned RR stream with sinusoidal RSA at 16 breaths/min during sleep.
    rr_by_sec: dict[int, list[int]] = {}
    base_rr_ms = 60000.0 / 55.0
    t_ms = float(sleep_start * 1000)
    sleep_end_ms = float(sleep_end * 1000)
    while t_ms < sleep_end_ms:
        t_rel_s = (t_ms / 1000.0) - sleep_start
        rr_ms = int(
            round(
                base_rr_ms
                * (1.0 + 0.08 * math.sin(2.0 * math.pi * (16.0 / 60.0) * t_rel_s))
            )
        )
        t_ms += rr_ms
        if t_ms >= sleep_end_ms:
            break
        sec = int(t_ms // 1000)
        rr_by_sec.setdefault(sec, []).append(rr_ms)

    # Six valid SpO2 bursts (5 consecutive readings each, separated by >60 s).
    spo2_seconds: set[int] = set()
    for burst_idx in range(6):
        base = sleep_start + 600 + burst_idx * 1500
        for offset in range(5):
            spo2_seconds.add(base + offset)

    frames: list[bytes] = []
    for ts in range(pre_start, day_end):
        if ts < sleep_start:
            hr = 78
            angle = 0.75 if (ts // 5) % 2 == 0 else -0.75
            gravity = (math.cos(angle), 0.0, math.sin(angle))
            skin_raw = 0
        elif ts < sleep_end:
            hr = 55
            gravity = (1.0, 0.0, 0.0)
            skin_raw = 1000
        else:
            hr = 90
            angle = 0.7 if (ts // 5) % 2 == 0 else -0.7
            gravity = (math.cos(angle), 0.0, math.sin(angle))
            skin_raw = 0
        frames.append(
            _historical_v24_frame(
                ts,
                hr=hr,
                rr_intervals=rr_by_sec.get(ts, []),
                gravity=gravity,
                skin_temp_raw=skin_raw,
                spo2_u86=96 if ts in spo2_seconds else None,
            )
        )
    return frames


def test_wave_b_b1_api_exports_coach_guardrail_and_lab(tmp_path: Path):
    client, store = _make_client(tmp_path)
    day = date(2026, 12, 11)

    # 1. Profile + raw frames + manual strength workout (srpe=None -> 3.8 MET default).
    r_prof = client.post(
        "/v1/profile",
        json={
            "device_id": DEVICE_ID,
            "effective_from": "2026-12-01",
            "birth_date": "1990-01-15",
            "sex": "male",
            "height_cm": 175.0,
            "weight_kg": 70.0,
            "sleep_target_min": 450,
        },
        headers=AUTH_HEADERS,
    )
    assert r_prof.status_code == 200

    frames = _build_raw_frames()
    r_ing = client.post(
        "/v1/ingest/raw",
        json={
            "batch_id": "wave-b-b1-raw",
            "device_id": DEVICE_ID,
            "device_clock_ref": 0,
            "wall_clock_ref": "2026-12-11T09:30:00Z",
            "tz_offset_min": 0,
            "frames_b64": [base64.b64encode(f).decode("ascii") for f in frames],
        },
        headers=AUTH_HEADERS,
    )
    assert r_ing.status_code == 200
    assert r_ing.json()["packet_count"] == len(frames)

    r_wk = client.post(
        "/v1/workouts/manual",
        json={
            "workout_id": "wk-wave-b-strength",
            "device_id": DEVICE_ID,
            "category": "strength",
            "start_ts": "2026-12-11T08:00:00Z",
            "end_ts": "2026-12-11T09:00:00Z",
            "srpe": None,
            "tz_offset_min": 0,
        },
        headers=AUTH_HEADERS,
    )
    assert r_wk.status_code == 200
    assert r_wk.json()["metrics"]["calories_kcal"] == pytest.approx(3.8 * 70.0, rel=1e-3)

    r_rec = client.post(
        "/v1/recompute",
        json={
            "device_id": DEVICE_ID,
            "start_day": day.isoformat(),
            "end_day": day.isoformat(),
            "tz_offset_min": 0,
        },
        headers=AUTH_HEADERS,
    )
    assert r_rec.status_code == 200
    assert r_rec.json()["formula_version"] == FORMULA_VERSION

    # 2. Daily metrics include Wave B fields, workout calories, and provisional partial day.
    r_daily = client.get(
        "/v1/metrics/daily",
        params={
            "device_id": DEVICE_ID,
            "start_day": day.isoformat(),
            "end_day": day.isoformat(),
        },
        headers=AUTH_HEADERS,
    )
    assert r_daily.status_code == 200
    daily_items = r_daily.json()["items"]
    assert len(daily_items) == 1
    item = daily_items[0]
    assert item["provisional"] is True
    assert item["resp_rate_bpm"] == pytest.approx(16.0, abs=0.5)
    assert item["skin_temp_dev_z"] is None  # calibrating cold-start baseline
    assert item["spo2_pct"] == pytest.approx(96.0, abs=0.01)
    assert item["calories_kcal"] is not None
    assert len(item["workouts"]) == 1
    assert item["workouts"][0]["calories_kcal"] == pytest.approx(266.0, rel=1e-3)

    bmr_full_day = compute_bmr_mifflin_st_jeor(
        70.0, 175.0, (day - date(1990, 1, 15)).days / 365.2425, "male"
    )
    assert bmr_full_day is not None
    # Only morning hours are present: partial-day calories are well below full 24h BMR.
    assert item["calories_kcal"] < 0.75 * bmr_full_day

    # 3. Coach brief: includes Wave B metrics but STRICTLY never exposes SpO2.
    r_brief = client.get(
        "/v1/coach/brief",
        params={"device_id": DEVICE_ID, "days": 7, "format": "json"},
        headers=AUTH_HEADERS,
    )
    assert r_brief.status_code == 200
    brief = r_brief.json()
    assert brief["formula_version"] == FORMULA_VERSION
    daily_brief = next(d for d in brief["daily"] if d["day"] == day.isoformat())
    assert daily_brief["resp_rate_bpm"] == pytest.approx(16.0, abs=0.5)
    assert daily_brief["calories_kcal"] is not None
    assert "skin_temp_dev_z" in daily_brief
    assert daily_brief["provisional"] is True
    assert "spo2" not in daily_brief.keys()
    assert all("spo2" not in key.lower() for key in daily_brief.keys())
    assert brief["workouts"][0]["calories_kcal"] == pytest.approx(266.0, rel=1e-3)
    assert "resp_rate" in brief["baselines"]
    assert "skin_temp" in brief["baselines"]
    assert "spo2" not in r_brief.text.lower()

    r_md = client.get(
        "/v1/coach/brief",
        params={"device_id": DEVICE_ID, "days": 7, "format": "markdown"},
        headers=AUTH_HEADERS,
    )
    assert r_md.status_code == 200
    md = r_md.text
    assert "Resp bpm" in md
    assert "Skin Δz" in md
    assert "kcal" in md
    assert "provisional" in md.lower()
    assert "spo2" not in md.lower()

    # 4. Safe data exports DO include observational SpO2 + status.
    r_dj = client.get(
        "/v1/export/daily.json",
        params={"device_id": DEVICE_ID, "start_day": day.isoformat(), "end_day": day.isoformat()},
        headers=AUTH_HEADERS,
    )
    assert r_dj.status_code == 200
    export_item = r_dj.json()["items"][0]
    assert export_item["resp_rate_bpm"] == pytest.approx(16.0, abs=0.5)
    assert export_item["calories_kcal"] is not None
    assert "skin_temp_dev_z" in export_item
    assert export_item["spo2_pct"] == pytest.approx(96.0, abs=0.01)
    assert export_item["spo2_status"] == "observational_unvalidated"

    r_dc = client.get(
        "/v1/export/daily.csv",
        params={"device_id": DEVICE_ID, "start_day": day.isoformat(), "end_day": day.isoformat()},
        headers=AUTH_HEADERS,
    )
    assert r_dc.status_code == 200
    csv_rows = list(csv.DictReader(io.StringIO(r_dc.text)))
    assert len(csv_rows) == 1
    csv_row = csv_rows[0]
    assert csv_row["resp_rate_bpm"] != ""
    assert float(csv_row["resp_rate_bpm"]) == pytest.approx(16.0, abs=0.5)
    assert csv_row["calories_kcal"] != ""
    assert "skin_temp_dev_z" in csv_row
    assert float(csv_row["spo2_pct"]) == pytest.approx(96.0, abs=0.01)
    assert csv_row["spo2_status"] == "observational_unvalidated"

    r_wc = client.get(
        "/v1/export/workouts.csv",
        params={"device_id": DEVICE_ID},
        headers=AUTH_HEADERS,
    )
    assert r_wc.status_code == 200
    wk_rows = list(csv.DictReader(io.StringIO(r_wc.text)))
    assert len(wk_rows) == 1
    assert float(wk_rows[0]["calories_kcal"]) == pytest.approx(266.0, rel=1e-3)

    # 5. Lab dry-run snapshots also expose Wave B fields + SpO2 observational status.
    r_lab = client.post(
        "/v1/lab/simulate",
        json={
            "device_id": DEVICE_ID,
            "start_day": day.isoformat(),
            "end_day": day.isoformat(),
            "tz_offset_min": 0,
        },
        headers=AUTH_HEADERS,
    )
    assert r_lab.status_code == 200
    lab_day = r_lab.json()["days"][0]
    for side in ("production", "candidate"):
        snap = lab_day[side]
        assert snap["resp_rate_bpm"] == pytest.approx(16.0, abs=0.5)
        assert snap["calories_kcal"] is not None
        assert "skin_temp_dev_z" in snap
        assert snap["spo2_pct"] == pytest.approx(96.0, abs=0.01)
        assert snap["spo2_status"] == "observational_unvalidated"
