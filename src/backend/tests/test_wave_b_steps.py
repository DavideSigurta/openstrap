"""Unit and API integration tests for Wave B Block B2 (`hybrid_steps` + `/v1/ingest/pedometer`)."""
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

from app.analysis.steps import (
    CADENCE_INTERMITTENT_SPM,
    CADENCE_STEADY_SPM,
    PedometerBucket,
    WorkoutSpanCategory,
    compute_daily_hybrid_steps,
)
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


def _fill_motion_window(
    hr_by_sec: dict[int, float],
    grav_by_sec: dict[int, tuple[float, float, float]],
    start_ts: int,
    duration_s: int,
    *,
    bpm: float,
    dg_step: float,
) -> None:
    """Populate 1 Hz HR and alternating gravity vectors with `||g(t) - g(t-1)|| == dg_step`."""
    for offset in range(duration_s):
        t = start_ts + offset
        hr_by_sec[t] = bpm
        if offset % 2 == 0:
            grav_by_sec[t] = (0.0, 0.0, 1.0)
        else:
            grav_by_sec[t] = (dg_step, 0.0, 1.0)


def _historical_v24_frame(
    ts: int,
    *,
    hr: int,
    gravity: tuple[float, float, float],
) -> bytes:
    payload = bytearray(89)
    struct.pack_into("<L", payload, 11 - 7, int(ts))
    struct.pack_into("<B", payload, 21 - 7, int(hr))
    struct.pack_into("<B", payload, 22 - 7, 0)
    struct.pack_into(
        "<3f", payload, 40 - 7, float(gravity[0]), float(gravity[1]), float(gravity[2])
    )
    return frame_from_payload(bytes(payload), type_byte=47, seq=24, cmd=0)


# ── Pure Unit Tests (docs/ALGORITHMS.md validation criteria) ───────────


def test_zero_double_counting_when_coremotion_steps_positive():
    day_start = int(datetime(2026, 5, 10, 0, 0, tzinfo=timezone.utc).timestamp())
    day_end = day_start + 86400
    b_start = day_start + 10 * 3600
    b_end = b_start + 15 * 60

    hr_by_sec: dict[int, float] = {}
    grav_by_sec: dict[int, tuple[float, float, float]] = {}
    _fill_motion_window(hr_by_sec, grav_by_sec, b_start, 15 * 60, bpm=140.0, dg_step=0.35)

    res = compute_daily_hybrid_steps(
        day_start_ts=day_start,
        day_end_ts=day_end,
        pedometer_buckets=[
            PedometerBucket(start_ts=b_start, end_ts=b_end, steps=450, distance_m=340.0)
        ],
        hr_source=hr_by_sec,
        grav_source=grav_by_sec,
        sleep_intervals=[],
        workouts=[],
        hrmax=190.0,
    )
    assert res.hybrid_steps == 450
    assert res.steps_coremotion == 450
    assert res.steps_whoop_aux == 0
    assert res.distance_m_coremotion == pytest.approx(340.0)
    assert res.pedometer_buckets_count == 1
    assert res.steps_source_mode == "coremotion_only"


def test_explicit_zero_bucket_vs_missing_bucket_padel_fallback():
    day_start = int(datetime(2026, 5, 10, 0, 0, tzinfo=timezone.utc).timestamp())
    day_end = day_start + 86400
    walk_start = day_start + 8 * 3600
    padel_start = day_start + 10 * 3600

    hr_by_sec: dict[int, float] = {}
    grav_by_sec: dict[int, tuple[float, float, float]] = {}
    # 10 consecutive minutes of Padel motion (|dg| = 0.30 g >= 0.20 g, HR = 135 >= 0.50*190)
    _fill_motion_window(hr_by_sec, grav_by_sec, padel_start, 10 * 60, bpm=135.0, dg_step=0.30)

    # Case A: missing bucket at 10:00 -> NO aux steps guessed
    res_missing = compute_daily_hybrid_steps(
        day_start_ts=day_start,
        day_end_ts=day_end,
        pedometer_buckets=[
            PedometerBucket(start_ts=walk_start, end_ts=walk_start + 900, steps=120)
        ],
        hr_source=hr_by_sec,
        grav_source=grav_by_sec,
        sleep_intervals=[],
        workouts=[],
        hrmax=190.0,
    )
    assert res_missing.hybrid_steps == 120
    assert res_missing.steps_whoop_aux == 0
    assert res_missing.steps_source_mode == "coremotion_only"

    # Case B: explicit synced 0-step bucket at 10:00 -> conservative WHOOP aux added
    res_zero = compute_daily_hybrid_steps(
        day_start_ts=day_start,
        day_end_ts=day_end,
        pedometer_buckets=[
            PedometerBucket(start_ts=walk_start, end_ts=walk_start + 900, steps=120),
            PedometerBucket(start_ts=padel_start, end_ts=padel_start + 900, steps=0),
        ],
        hr_source=hr_by_sec,
        grav_source=grav_by_sec,
        sleep_intervals=[],
        workouts=[],
        hrmax=190.0,
    )
    expected_aux = int(round(10 * CADENCE_INTERMITTENT_SPM))
    assert res_zero.steps_coremotion == 120
    assert res_zero.steps_whoop_aux == expected_aux
    assert res_zero.hybrid_steps == 120 + expected_aux
    assert res_zero.steps_source_mode == "hybrid"

    # Case C: steady locomotor workout ("running") uses CADENCE_STEADY_SPM (105 spm)
    res_run = compute_daily_hybrid_steps(
        day_start_ts=day_start,
        day_end_ts=day_end,
        pedometer_buckets=[
            PedometerBucket(start_ts=padel_start, end_ts=padel_start + 900, steps=0),
        ],
        hr_source=hr_by_sec,
        grav_source=grav_by_sec,
        sleep_intervals=[],
        workouts=[WorkoutSpanCategory(category="running", start_ts=padel_start, end_ts=padel_start + 900)],
        hrmax=190.0,
    )
    assert res_run.steps_whoop_aux == int(round(10 * CADENCE_STEADY_SPM))
    assert res_run.steps_source_mode == "hybrid"


def test_cooking_and_driving_rejected_zero_aux():
    day_start = int(datetime(2026, 5, 10, 0, 0, tzinfo=timezone.utc).timestamp())
    day_end = day_start + 86400
    cook_start = day_start + 12 * 3600
    drive_start = day_start + 14 * 3600
    short_burst_start = day_start + 16 * 3600

    hr_by_sec: dict[int, float] = {}
    grav_by_sec: dict[int, tuple[float, float, float]] = {}
    # Cooking: vigorous wrist motion (0.35 g) but low HR (78 bpm < 0.50 * 190 = 95 bpm)
    _fill_motion_window(hr_by_sec, grav_by_sec, cook_start, 15 * 60, bpm=78.0, dg_step=0.35)
    # Driving / tense sitting: elevated HR (125 bpm) but low wrist motion (0.08 g < 0.20 g)
    _fill_motion_window(hr_by_sec, grav_by_sec, drive_start, 15 * 60, bpm=125.0, dg_step=0.08)
    # Short 2-minute burst (< 3 consecutive minutes required)
    _fill_motion_window(hr_by_sec, grav_by_sec, short_burst_start, 2 * 60, bpm=140.0, dg_step=0.35)

    res = compute_daily_hybrid_steps(
        day_start_ts=day_start,
        day_end_ts=day_end,
        pedometer_buckets=[
            PedometerBucket(start_ts=cook_start, end_ts=cook_start + 900, steps=0),
            PedometerBucket(start_ts=drive_start, end_ts=drive_start + 900, steps=0),
            PedometerBucket(start_ts=short_burst_start, end_ts=short_burst_start + 900, steps=0),
        ],
        hr_source=hr_by_sec,
        grav_source=grav_by_sec,
        sleep_intervals=[],
        workouts=[],
        hrmax=190.0,
    )
    assert res.hybrid_steps == 0
    assert res.steps_whoop_aux == 0
    assert res.steps_source_mode == "coremotion_only"


@pytest.mark.parametrize("category", ["strength", "cycling", "mobility"])
def test_non_locomotor_workouts_rejected_zero_aux(category: str):
    day_start = int(datetime(2026, 5, 10, 0, 0, tzinfo=timezone.utc).timestamp())
    day_end = day_start + 86400
    wk_start = day_start + 17 * 3600
    wk_end = wk_start + 15 * 60

    hr_by_sec: dict[int, float] = {}
    grav_by_sec: dict[int, tuple[float, float, float]] = {}
    _fill_motion_window(hr_by_sec, grav_by_sec, wk_start, 15 * 60, bpm=150.0, dg_step=0.40)

    res = compute_daily_hybrid_steps(
        day_start_ts=day_start,
        day_end_ts=day_end,
        pedometer_buckets=[PedometerBucket(start_ts=wk_start, end_ts=wk_end, steps=0)],
        hr_source=hr_by_sec,
        grav_source=grav_by_sec,
        sleep_intervals=[],
        workouts=[WorkoutSpanCategory(category=category, start_ts=wk_start, end_ts=wk_end)],
        hrmax=190.0,
    )
    assert res.hybrid_steps == 0
    assert res.steps_whoop_aux == 0
    assert res.steps_source_mode == "coremotion_only"


def test_zero_pedometer_buckets_returns_none():
    day_start = int(datetime(2026, 5, 10, 0, 0, tzinfo=timezone.utc).timestamp())
    day_end = day_start + 86400
    hr_by_sec: dict[int, float] = {}
    grav_by_sec: dict[int, tuple[float, float, float]] = {}
    _fill_motion_window(hr_by_sec, grav_by_sec, day_start + 36000, 900, bpm=145.0, dg_step=0.35)

    res = compute_daily_hybrid_steps(
        day_start_ts=day_start,
        day_end_ts=day_end,
        pedometer_buckets=[],
        hr_source=hr_by_sec,
        grav_source=grav_by_sec,
        sleep_intervals=[],
        workouts=[],
        hrmax=190.0,
    )
    assert res.hybrid_steps is None
    assert res.pedometer_buckets_count == 0
    assert res.steps_source_mode == "none"


def test_calendar_day_midnight_boundary():
    # Local timezone UTC+2: 2026-05-10 23:45+02:00 belongs to May 10; 2026-05-11 00:00+02:00 to May 11.
    tz = timezone(timedelta(hours=2))
    d1_start = int(datetime(2026, 5, 10, 0, 0, tzinfo=tz).timestamp())
    d1_end = int(datetime(2026, 5, 11, 0, 0, tzinfo=tz).timestamp())
    d2_end = int(datetime(2026, 5, 12, 0, 0, tzinfo=tz).timestamp())

    b_2345 = int(datetime(2026, 5, 10, 23, 45, tzinfo=tz).timestamp())
    b_0000 = int(datetime(2026, 5, 11, 0, 0, tzinfo=tz).timestamp())
    buckets = [
        PedometerBucket(start_ts=b_2345, end_ts=b_2345 + 900, steps=310, distance_m=220.0),
        PedometerBucket(start_ts=b_0000, end_ts=b_0000 + 900, steps=190, distance_m=140.0),
    ]

    res_d1 = compute_daily_hybrid_steps(
        day_start_ts=d1_start,
        day_end_ts=d1_end,
        pedometer_buckets=buckets,
        hr_source={},
        grav_source={},
        sleep_intervals=[],
        workouts=[],
        hrmax=190.0,
    )
    res_d2 = compute_daily_hybrid_steps(
        day_start_ts=d1_end,
        day_end_ts=d2_end,
        pedometer_buckets=buckets,
        hr_source={},
        grav_source={},
        sleep_intervals=[],
        workouts=[],
        hrmax=190.0,
    )
    assert res_d1.hybrid_steps == 310
    assert res_d1.pedometer_buckets_count == 1
    assert res_d2.hybrid_steps == 190
    assert res_d2.pedometer_buckets_count == 1


# ── API Integration Test ──────────────────────────────────────────────────────


def test_pedometer_ingest_monotonic_upsert_and_end_to_end_exports(tmp_path: Path):
    client, _store = _make_client(tmp_path)
    day = date(2026, 12, 12)

    # Unauthenticated request must fail
    r_unauth = client.post(
        "/v1/ingest/pedometer",
        json={"device_id": DEVICE_ID, "buckets": []},
    )
    assert r_unauth.status_code == 401

    # Invalid window (end_ts <= start_ts) must fail validation
    r_bad = client.post(
        "/v1/ingest/pedometer",
        json={
            "device_id": DEVICE_ID,
            "buckets": [
                {
                    "start_ts": "2026-12-12T10:00:00Z",
                    "end_ts": "2026-12-12T10:00:00Z",
                    "steps": 100,
                }
            ],
        },
        headers=AUTH_HEADERS,
    )
    assert r_bad.status_code == 422

    # Ingest 15 min of WHOOP raw HR + motion for a Padel-like session (11:00-11:15 UTC)
    padel_start = int(datetime(2026, 12, 12, 11, 0, tzinfo=timezone.utc).timestamp())
    frames: list[bytes] = []
    for offset in range(15 * 60):
        ts = padel_start + offset
        grav = (0.0, 0.0, 1.0) if offset % 2 == 0 else (0.35, 0.0, 1.0)
        frames.append(_historical_v24_frame(ts, hr=140, gravity=grav))

    r_raw = client.post(
        "/v1/ingest/raw",
        json={
            "batch_id": "wave-b-b2-padel-raw",
            "device_id": DEVICE_ID,
            "device_clock_ref": 0,
            "wall_clock_ref": "2026-12-12T11:15:00Z",
            "tz_offset_min": 0,
            "frames_b64": [base64.b64encode(f).decode("ascii") for f in frames],
        },
        headers=AUTH_HEADERS,
    )
    assert r_raw.status_code == 200

    # 1st pedometer sync: partial bucket at 09:00 (200 steps) + explicit 0-step bucket at 11:00
    r_ped1 = client.post(
        "/v1/ingest/pedometer",
        json={
            "device_id": DEVICE_ID,
            "tz_offset_min": 0,
            "buckets": [
                {
                    "start_ts": "2026-12-12T09:00:00Z",
                    "end_ts": "2026-12-12T09:08:00Z",
                    "steps": 200,
                    "distance_m": 150.0,
                },
                {
                    "start_ts": "2026-12-12T11:00:00Z",
                    "end_ts": "2026-12-12T11:15:00Z",
                    "steps": 0,
                    "distance_m": 0.0,
                },
            ],
        },
        headers=AUTH_HEADERS,
    )
    assert r_ped1.status_code == 200
    assert r_ped1.json() == {"status": "ok", "device_id": DEVICE_ID, "upserted": 2}

    # 2nd pedometer sync: completed bucket at 09:00 (500 steps, 380m)
    r_ped2 = client.post(
        "/v1/ingest/pedometer",
        json={
            "device_id": DEVICE_ID,
            "tz_offset_min": 0,
            "buckets": [
                {
                    "start_ts": "2026-12-12T09:00:00Z",
                    "end_ts": "2026-12-12T09:15:00Z",
                    "steps": 500,
                    "distance_m": 380.0,
                }
            ],
        },
        headers=AUTH_HEADERS,
    )
    assert r_ped2.status_code == 200

    # 3rd pedometer sync: stale retry with LOWER steps/distance must NOT regress monotonic GREATEST
    r_ped3 = client.post(
        "/v1/ingest/pedometer",
        json={
            "device_id": DEVICE_ID,
            "tz_offset_min": 0,
            "buckets": [
                {
                    "start_ts": "2026-12-12T09:00:00Z",
                    "end_ts": "2026-12-12T09:05:00Z",
                    "steps": 100,
                    "distance_m": 75.0,
                }
            ],
        },
        headers=AUTH_HEADERS,
    )
    assert r_ped3.status_code == 200

    # Recompute day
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
    assert r_rec.json()["days_recomputed"] == 1

    expected_aux = int(round(15 * CADENCE_INTERMITTENT_SPM))  # 1350
    expected_total = 500 + expected_aux  # 1850

    # 1. GET /v1/metrics/daily
    r_daily = client.get(
        "/v1/metrics/daily",
        params={"device_id": DEVICE_ID, "start_day": day.isoformat(), "end_day": day.isoformat()},
        headers=AUTH_HEADERS,
    )
    assert r_daily.status_code == 200
    item = r_daily.json()["items"][0]
    assert item["hybrid_steps"] == expected_total
    assert item["metadata"]["steps_coremotion"] == 500
    assert item["metadata"]["steps_whoop_aux"] == expected_aux
    assert item["metadata"]["distance_m_coremotion"] == pytest.approx(380.0)
    assert item["metadata"]["pedometer_buckets_count"] == 2
    assert item["metadata"]["steps_source_mode"] == "hybrid"

    # 2. GET /v1/coach/brief (JSON + Markdown)
    r_brief_json = client.get(
        "/v1/coach/brief",
        params={"device_id": DEVICE_ID, "days": 7, "format": "json"},
        headers=AUTH_HEADERS,
    )
    assert r_brief_json.status_code == 200
    brief_body = r_brief_json.json()
    assert brief_body["units"]["hybrid_steps"] == "steps"
    assert brief_body["daily"][0]["hybrid_steps"] == expected_total

    r_brief_md = client.get(
        "/v1/coach/brief",
        params={"device_id": DEVICE_ID, "days": 7, "format": "markdown"},
        headers=AUTH_HEADERS,
    )
    assert r_brief_md.status_code == 200
    assert "| Steps |" in r_brief_md.text
    assert f"| {expected_total} |" in r_brief_md.text

    # 3. GET /v1/export/daily.json
    r_exp_json = client.get(
        "/v1/export/daily.json",
        params={"device_id": DEVICE_ID, "start_day": day.isoformat(), "end_day": day.isoformat()},
        headers=AUTH_HEADERS,
    )
    assert r_exp_json.status_code == 200
    exp_item = r_exp_json.json()["items"][0]
    assert exp_item["hybrid_steps"] == expected_total
    assert exp_item["steps_coremotion"] == 500
    assert exp_item["steps_whoop_aux"] == expected_aux

    # 4. GET /v1/export/daily.csv
    r_exp_csv = client.get(
        "/v1/export/daily.csv",
        params={"device_id": DEVICE_ID, "start_day": day.isoformat(), "end_day": day.isoformat()},
        headers=AUTH_HEADERS,
    )
    assert r_exp_csv.status_code == 200
    rows = list(csv.DictReader(io.StringIO(r_exp_csv.text)))
    assert len(rows) == 1
    assert rows[0]["hybrid_steps"] == str(expected_total)
    assert rows[0]["steps_coremotion"] == "500"
    assert rows[0]["steps_whoop_aux"] == str(expected_aux)

    # 5. POST /v1/lab/simulate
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
    assert lab_day["production"]["hybrid_steps"] == expected_total
    assert lab_day["candidate"]["hybrid_steps"] == expected_total
