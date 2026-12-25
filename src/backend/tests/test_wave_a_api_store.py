"""Integration, API, backwards-compatibility, and PostgresStore SQL tests for Step 1A."""
from __future__ import annotations

import base64
from datetime import date, datetime, timedelta, timezone
import math
from pathlib import Path
import struct
import time as pytime
from typing import Any
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.models import ManualWorkoutRequest, RawBatchRequest, UserProfileRequest
from app.store import InMemoryStore, PostgresStore
from whoop_protocol import frame_from_payload


AUTH_HEADERS = {"Authorization": "Bearer super-secret-token"}


def _make_client(
    tmp_path: Path,
    debounce_s: float = 0.0,
) -> tuple[TestClient, InMemoryStore]:
    settings = Settings(
        db_host="whoop-db",
        db_port=5432,
        db_name="whoop",
        db_user="whoop",
        db_password="secret",
        api_token="super-secret-token",
        raw_root=tmp_path / "raw",
        migrations_dir=tmp_path / "migrations",
        ingest_recompute_debounce_s=debounce_s,
    )
    store = InMemoryStore()
    app = create_app(
        settings=settings,
        store=store,
        run_migrations_on_startup=False,
    )
    return TestClient(app), store


def _seed_synthetic_day(
    store: InMemoryStore,
    device_id: str,
    day_d: date,
    sleep_start_hour: int = 23,
    sleep_shift_s: int = 0,
    hr_sleep: float = 52.0,
    rmssd_target_ms: float = 65.0,
) -> None:
    """Populate 1 Hz HR, gravity, and RR samples for a realistic night + day."""
    rome = ZoneInfo("Europe/Rome")
    # Night ending on day_d at 07:00 local
    prev_day = day_d - timedelta(days=1)
    sleep_start = int(datetime(prev_day.year, prev_day.month, prev_day.day, sleep_start_hour, 0, tzinfo=rome).timestamp()) + sleep_shift_s
    sleep_end = int(datetime(day_d.year, day_d.month, day_d.day, 7, 0, tzinfo=rome).timestamp())
    day_end = int(datetime(day_d.year, day_d.month, day_d.day, 22, 0, tzinfo=rome).timestamp())

    # Pre-sleep active evening (21:00..sleep_start)
    pre_start = sleep_start - 7200
    for ts in range(pre_start, sleep_start):
        store.hr_samples[(device_id, ts)] = 78.0
        angle = 0.7 if (ts // 5) % 2 == 0 else -0.7
        store.gravity_samples[(device_id, ts)] = (math.cos(angle), 0.0, math.sin(angle))

    # Still sleep (sleep_start..sleep_end)
    rr_even = int(round(60000.0 / hr_sleep + rmssd_target_ms / 2.0))
    rr_odd = int(round(60000.0 / hr_sleep - rmssd_target_ms / 2.0))
    for i, ts in enumerate(range(sleep_start, sleep_end)):
        store.hr_samples[(device_id, ts)] = hr_sleep
        store.gravity_samples[(device_id, ts)] = (1.0, 0.0, 0.0)
        store.rr_intervals[(device_id, ts, 0)] = rr_even if (i % 2 == 0) else rr_odd

    # Awake daytime (sleep_end..day_end)
    for ts in range(sleep_end, day_end):
        store.hr_samples[(device_id, ts)] = 95.0 if (ts - sleep_end) < 3600 else 72.0
        angle = 0.6 if (ts // 5) % 2 == 0 else -0.6
        store.gravity_samples[(device_id, ts)] = (math.cos(angle), 0.0, math.sin(angle))


def test_auth_required_on_all_new_v1_endpoints(tmp_path: Path):
    client, _ = _make_client(tmp_path)

    assert client.post("/v1/recompute", json={"device_id": "DEMO-STRAP-01"}).status_code == 401
    assert client.get("/v1/metrics/daily", params={"device_id": "DEMO-STRAP-01"}).status_code == 401
    assert client.post("/v1/profile", json={"device_id": "DEMO-STRAP-01"}).status_code == 401
    assert client.get("/v1/profile", params={"device_id": "DEMO-STRAP-01"}).status_code == 401
    assert client.delete("/v1/workouts/manual/wk-1").status_code == 401


def test_naive_datetime_returns_422_not_500(tmp_path: Path):
    client, _ = _make_client(tmp_path)

    bad_workout = {
        "workout_id": "wk-naive",
        "device_id": "DEMO-STRAP-01",
        "category": "running",
        "start_ts": "2026-12-10T17:00:00",  # naive
        "end_ts": "2026-12-10T17:45:00Z",
    }
    assert client.post("/v1/workouts/manual", json=bad_workout, headers=AUTH_HEADERS).status_code == 422

    bad_workout_end = {
        **bad_workout,
        "start_ts": "2026-12-10T17:00:00Z",
        "end_ts": "2026-12-10T17:45:00",  # naive
    }
    assert client.post("/v1/workouts/manual", json=bad_workout_end, headers=AUTH_HEADERS).status_code == 422

    bad_ingest = {
        "batch_id": "b-naive",
        "device_id": "DEMO-STRAP-01",
        "device_clock_ref": 1765380000,
        "wall_clock_ref": "2026-12-10T16:00:00",  # naive
        "frames_b64": [],
    }
    assert client.post("/v1/ingest/raw", json=bad_ingest, headers=AUTH_HEADERS).status_code == 422


def test_ios_0706923_backwards_compatibility_and_no_sync_recompute(tmp_path: Path):
    client, store = _make_client(tmp_path, debounce_s=5.0)
    recompute_calls: list[dict[str, Any]] = []
    orig_recompute = store.recompute_device_metrics

    def _spy_recompute(*args, **kwargs):
        recompute_calls.append({"args": args, "kwargs": kwargs})
        return orig_recompute(*args, **kwargs)

    store.recompute_device_metrics = _spy_recompute  # type: ignore[method-assign]

    with client:
        # Exact payload shape sent by iOS build 0706923 (no tz_offset_min)
        frame = frame_from_payload(b"\x01\x02\x03", type_byte=35, seq=1, cmd=14)
        ingest_payload = {
            "batch_id": "ios-batch-0706923",
            "device_id": "DEMO-STRAP-01",
            "device_clock_ref": 1765380000,
            "wall_clock_ref": "2026-12-10T16:00:00Z",
            "frames_b64": [base64.b64encode(frame).decode("ascii")],
            "firmware_version": "41.15.2.0",
            "mac": "AA:BB:CC:DD:EE:FF",
            "device_name": "WHOOP 4.0",
        }
        r_ingest = client.post("/v1/ingest/raw", json=ingest_payload, headers=AUTH_HEADERS)
        assert r_ingest.status_code == 200
        assert r_ingest.json()["duplicate"] is False
        # Must NEVER execute recompute synchronously inside POST /v1/ingest/raw
        assert len(recompute_calls) == 0

        # Exact manual workout payload shape sent by iOS build 0706923
        workout_payload = {
            "workout_id": "7D92C51E-8C22-4B6A-B1B2-5E12C3D4E5F6",
            "device_id": "DEMO-STRAP-01",
            "category": "strength",
            "start_ts": "2026-12-10T17:00:00Z",
            "end_ts": "2026-12-10T17:50:00Z",
            "srpe": 7,
            "tags": ["gym"],
            "notes": "Upper body",
            "hrmax_used": 190.0,
        }
        r_wk = client.post("/v1/workouts/manual", json=workout_payload, headers=AUTH_HEADERS)
        assert r_wk.status_code == 200
        wk_body = r_wk.json()
        assert wk_body["workout_id"] == "7D92C51E-8C22-4B6A-B1B2-5E12C3D4E5F6"
        assert wk_body["status"] == "upserted"
        assert wk_body["recomputed_start_day"] == "2026-12-09"
        assert wk_body["recomputed_end_day"] == "2026-12-10"
        assert wk_body["metrics"]["workout_id"] == "7D92C51E-8C22-4B6A-B1B2-5E12C3D4E5F6"
        assert len(recompute_calls) == 1


def test_profile_crud_idempotent_and_validation(tmp_path: Path):
    client, _ = _make_client(tmp_path)

    assert client.get("/v1/profile", params={"device_id": "DEMO-STRAP-01"}, headers=AUTH_HEADERS).status_code == 404

    p1 = {
        "device_id": "DEMO-STRAP-01",
        "effective_from": "2026-12-01",
        "birth_date": "1990-01-15",
        "sex": "male",
        "height_cm": 175.0,
        "weight_kg": 70.0,
        "sleep_target_min": 465,
        "hrmax_override": 190.0,
    }
    r1 = client.post("/v1/profile", json=p1, headers=AUTH_HEADERS)
    assert r1.status_code == 200
    assert r1.json()["sleep_target_min"] == 465

    # Upsert same effective_from overwrites cleanly
    r1_upd = client.post("/v1/profile", json={**p1, "sleep_target_min": 480}, headers=AUTH_HEADERS)
    assert r1_upd.status_code == 200
    assert r1_upd.json()["sleep_target_min"] == 480

    # Newer effective_from becomes latest, while as_of returns historical
    r2 = client.post(
        "/v1/profile",
        json={**p1, "effective_from": "2026-12-10", "sleep_target_min": 510},
        headers=AUTH_HEADERS,
    )
    assert r2.status_code == 200

    latest = client.get("/v1/profile", params={"device_id": "DEMO-STRAP-01"}, headers=AUTH_HEADERS)
    assert latest.status_code == 200
    assert latest.json()["sleep_target_min"] == 510
    assert latest.json()["effective_from"] == "2026-12-10"

    hist = client.get(
        "/v1/profile",
        params={"device_id": "DEMO-STRAP-01", "as_of": "2026-12-05"},
        headers=AUTH_HEADERS,
    )
    assert hist.status_code == 200
    assert hist.json()["sleep_target_min"] == 480

    # Out-of-CHECK sleep_target_min -> 422
    assert (
        client.post(
            "/v1/profile",
            json={**p1, "sleep_target_min": 120},
            headers=AUTH_HEADERS,
        ).status_code
        == 422
    )


def test_b03_shifted_sleep_start_recompute_leaves_no_orphans(tmp_path: Path):
    client, store = _make_client(tmp_path)
    day_d = date(2026, 12, 10)
    _seed_synthetic_day(store, "DEMO-STRAP-01", day_d, sleep_shift_s=0)

    r1 = client.post(
        "/v1/recompute",
        json={"device_id": "DEMO-STRAP-01", "start_day": "2026-12-10", "end_day": "2026-12-10"},
        headers=AUTH_HEADERS,
    )
    assert r1.status_code == 200
    assert r1.json()["sleep_sessions_written"] == 1
    first_keys = [
        k for k, v in store.derived_sleep_sessions.items() if v["biometric_day"] == day_d
    ]
    assert len(first_keys) == 1
    first_start = first_keys[0][1]

    # Shift sleep start 120s later (previously awake evening moved to sleep start +120s)
    for k in [k for k in store.hr_samples if k[0] == "DEMO-STRAP-01"]:
        del store.hr_samples[k]
    for k in [k for k in store.gravity_samples if k[0] == "DEMO-STRAP-01"]:
        del store.gravity_samples[k]
    for k in [k for k in store.rr_intervals if k[0] == "DEMO-STRAP-01"]:
        del store.rr_intervals[k]

    _seed_synthetic_day(store, "DEMO-STRAP-01", day_d, sleep_shift_s=120)
    r2 = client.post(
        "/v1/recompute",
        json={"device_id": "DEMO-STRAP-01", "start_day": "2026-12-10", "end_day": "2026-12-10"},
        headers=AUTH_HEADERS,
    )
    assert r2.status_code == 200
    second_keys = [
        k for k, v in store.derived_sleep_sessions.items() if v["biometric_day"] == day_d
    ]
    assert len(second_keys) == 1
    assert second_keys[0][1] != first_start

    # GET /v1/metrics/daily exposes exactly 1 main_sleep session
    daily = client.get(
        "/v1/metrics/daily",
        params={"device_id": "DEMO-STRAP-01", "start_day": "2026-12-10", "end_day": "2026-12-10"},
        headers=AUTH_HEADERS,
    )
    assert daily.status_code == 200
    item = daily.json()["items"][0]
    assert len(item["sleep_sessions"]) == 1
    assert item["sleep_sessions"][0]["is_nap"] is False


def test_incremental_recompute_invariance_and_daily_metrics_api(tmp_path: Path):
    client, store = _make_client(tmp_path)
    client.post(
        "/v1/profile",
        json={
            "device_id": "DEMO-STRAP-01",
            "effective_from": "2026-12-01",
            "birth_date": "1995-01-01",
            "sleep_target_min": 450,
            "hrmax_override": 195,
        },
        headers=AUTH_HEADERS,
    )

    days = [date(2026, 12, d) for d in range(4, 11)]  # 7 days (cold-start -> low confidence on day 5+)
    for idx, d in enumerate(days):
        _seed_synthetic_day(
            store,
            "DEMO-STRAP-01",
            d,
            hr_sleep=52.0 - (0.5 if idx == len(days) - 1 else 0.0),
            rmssd_target_ms=65.0 + (8.0 if idx == len(days) - 1 else 0.0),
        )

    # Add workout on last day with active_duration_s > total_s (clamped cleanly)
    wk_start = datetime(2026, 12, 10, 17, 0, tzinfo=timezone.utc)
    wk_end = datetime(2026, 12, 10, 17, 45, tzinfo=timezone.utc)
    r_wk = client.post(
        "/v1/workouts/manual",
        json={
            "workout_id": "wk-inc-1",
            "device_id": "DEMO-STRAP-01",
            "category": "weights",
            "start_ts": wk_start.isoformat(),
            "end_ts": wk_end.isoformat(),
            "srpe": 8,
            "recovery_protocol": "passive",
            "active_duration_s": 99999,  # should clamp to 2700s
        },
        headers=AUTH_HEADERS,
    )
    assert r_wk.status_code == 200
    assert store.manual_workouts["wk-inc-1"].active_duration_s == 2700

    # Full recompute across all days (Dec 3 evening pre-sleep .. Dec 10 = 8 days)
    r_full = client.post(
        "/v1/recompute",
        json={"device_id": "DEMO-STRAP-01"},
        headers=AUTH_HEADERS,
    )
    assert r_full.status_code == 200
    assert r_full.json()["days_recomputed"] == 8

    full_metrics = client.get(
        "/v1/metrics/daily",
        params={"device_id": "DEMO-STRAP-01", "limit": 10},
        headers=AUTH_HEADERS,
    ).json()
    assert full_metrics["count"] == 8
    assert full_metrics["items"][0]["day"] == "2026-12-10"
    full_last = full_metrics["items"][0]

    assert full_last["recovery"] is not None
    assert full_last["recovery_band"] in {"green", "yellow", "red"}
    assert full_last["calibrating"] is False
    assert full_last["sleep_target_min"] == 450
    assert full_last["sleep_performance_pct"] is not None
    assert full_last["sri"] is not None
    assert len(full_last["workouts"]) == 1
    assert full_last["workouts"][0]["srpe_load"] == 8 * 45.0
    assert full_last["workouts"][0]["recovery_protocol"] == "passive"

    # Incremental recompute of only the last day (2026-12-10) must be identical
    del store.derived_daily_metrics[("DEMO-STRAP-01", date(2026, 12, 10), full_last["formula_version"])]
    r_inc = client.post(
        "/v1/recompute",
        json={"device_id": "DEMO-STRAP-01", "start_day": "2026-12-10", "end_day": "2026-12-10"},
        headers=AUTH_HEADERS,
    )
    assert r_inc.status_code == 200
    assert r_inc.json()["days_recomputed"] == 1

    inc_last = client.get(
        "/v1/metrics/daily",
        params={"device_id": "DEMO-STRAP-01", "start_day": "2026-12-10", "end_day": "2026-12-10"},
        headers=AUTH_HEADERS,
    ).json()["items"][0]

    for field in (
        "recovery",
        "recovery_band",
        "resting_hr",
        "avg_hrv",
        "ln_rmssd",
        "strain",
        "trimp",
        "hybrid_load",
        "srpe_load_au",
        "sri",
        "sleep_performance_pct",
        "worn_pct",
    ):
        assert inc_last[field] == full_last[field]

    # Idempotent DELETE /v1/workouts/manual/{id}
    del_1 = client.delete("/v1/workouts/manual/wk-inc-1", headers=AUTH_HEADERS)
    assert del_1.status_code == 200
    assert del_1.json() == {
        "workout_id": "wk-inc-1",
        "deleted": True,
        "recomputed_day": "2026-12-10",
    }

    after_del = client.get(
        "/v1/metrics/daily",
        params={"device_id": "DEMO-STRAP-01", "start_day": "2026-12-10", "end_day": "2026-12-10"},
        headers=AUTH_HEADERS,
    ).json()["items"][0]
    assert after_del["workouts"] == []
    assert after_del["srpe_load_au"] == 0.0

    # Second DELETE is idempotent 200 OK with deleted=False
    del_2 = client.delete("/v1/workouts/manual/wk-inc-1", headers=AUTH_HEADERS)
    assert del_2.status_code == 200
    assert del_2.json() == {
        "workout_id": "wk-inc-1",
        "deleted": False,
        "recomputed_day": None,
    }


def test_debounced_post_ingest_merges_multiple_batches_into_single_recompute(tmp_path: Path):
    client, store = _make_client(tmp_path, debounce_s=0.08)
    recompute_calls: list[tuple[date | None, date | None]] = []
    orig_recompute = store.recompute_device_metrics

    def _spy_recompute(*args, **kwargs):
        recompute_calls.append((kwargs.get("start_day"), kwargs.get("end_day")))
        return orig_recompute(*args, **kwargs)

    store.recompute_device_metrics = _spy_recompute  # type: ignore[method-assign]

    with client:
        for i, wall in enumerate(
            [
                "2026-12-09T10:00:00Z",
                "2026-12-10T10:00:00Z",
                "2026-12-11T10:00:00Z",
            ]
        ):
            dev_ts = 1765274400 + i * 86400
            ts_bytes = struct.pack("<I", dev_ts)
            frame = frame_from_payload(
                ts_bytes[1:] + struct.pack("<HBB", 0, 72, 0),
                type_byte=40,
                seq=i + 1,
                cmd=ts_bytes[0],
            )
            r = client.post(
                "/v1/ingest/raw",
                json={
                    "batch_id": f"deb-{i}",
                    "device_id": "DEMO-STRAP-01",
                    "device_clock_ref": dev_ts,
                    "wall_clock_ref": wall,
                    "frames_b64": [base64.b64encode(frame).decode("ascii")],
                    "tz_offset_min": 60,
                },
                headers=AUTH_HEADERS,
            )
            assert r.status_code == 200
            assert r.json()["duplicate"] is False

        # Immediately after the 3 requests: 0 recomputes have executed synchronously
        assert len(recompute_calls) == 0

        # Wait past debounce window
        deadline = pytime.monotonic() + 2.0
        while len(recompute_calls) == 0 and pytime.monotonic() < deadline:
            pytime.sleep(0.02)

        assert len(recompute_calls) == 1
        assert recompute_calls[0] == (date(2026, 12, 8), date(2026, 12, 11))


def test_postgres_store_sql_transactions_and_b03_order():
    """Verify PostgresStore SQL execution order (advisory lock, B-03 delete before insert, upserts)."""
    executed_sql: list[str] = []

    class _FakeCursor:
        def __init__(self) -> None:
            self._rows: list[Any] = []
            self._one: Any = None

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql: str, params=None):
            norm = " ".join(sql.split())
            executed_sql.append(norm)
            self._one = None
            self._rows = []
            if norm.startswith("SELECT MIN(ts), MAX(ts) FROM"):
                t0 = datetime(2026, 12, 10, 0, 0, tzinfo=timezone.utc)
                t1 = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
                self._one = (t0, t1)
            elif norm.startswith("SELECT MIN(start_ts), MAX(end_ts) FROM manual_workouts"):
                self._one = (None, None)
            elif "FROM user_profile_history" in norm and "RETURNING" not in norm:
                self._rows = []
            elif norm.startswith("INSERT INTO user_profile_history"):
                self._one = (
                    "DEMO-STRAP-01",
                    datetime(2026, 12, 10, 0, 0, tzinfo=timezone.utc),
                    None,
                    "male",
                    175.0,
                    70.0,
                    450,
                    190.0,
                    "initial profile",
                )
            elif norm.startswith("DELETE FROM manual_workouts"):
                self._one = None

        def executemany(self, sql: str, params_seq):
            norm = " ".join(sql.split())
            executed_sql.append(f"MANY:{len(params_seq)}:{norm}")

        def fetchone(self):
            return self._one

        def fetchall(self):
            return list(self._rows)

    class _FakeConn:
        def __init__(self) -> None:
            self.commits = 0

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def cursor(self):
            return _FakeCursor()

        def commit(self):
            self.commits += 1

    fake_conn = _FakeConn()
    pg_store = PostgresStore({"host": "localhost"})
    pg_store._connect = lambda: fake_conn  # type: ignore[method-assign]

    # 1. Profile upsert auto-inserts device and uses ON CONFLICT (device_id, effective_from)
    prof = pg_store.upsert_user_profile(
        UserProfileRequest(device_id="DEMO-STRAP-01", effective_from=date(2026, 12, 10), sex="male")
    )
    assert prof.device_id == "DEMO-STRAP-01"
    assert any("INSERT INTO devices (device_id) VALUES (%s) ON CONFLICT (device_id) DO NOTHING" in s for s in executed_sql)
    assert any("ON CONFLICT (device_id, effective_from) DO UPDATE" in s for s in executed_sql)

    # 2. Idempotent delete returns None when row missing
    assert pg_store.delete_manual_workout("missing-id") is None

    # 3. Recompute uses advisory lock + B-03 DELETE FROM derived_sleep_sessions + daily upsert
    executed_sql.clear()
    res = pg_store.recompute_device_metrics(
        device_id="DEMO-STRAP-01",
        start_day=date(2026, 12, 10),
        end_day=date(2026, 12, 10),
    )
    assert res.days_recomputed == 1
    assert executed_sql[0] == "SELECT pg_advisory_xact_lock(hashtext(%s));"
    del_idx = next(i for i, s in enumerate(executed_sql) if s.startswith("DELETE FROM derived_sleep_sessions"))
    daily_idx = next(i for i, s in enumerate(executed_sql) if "INSERT INTO derived_daily_metrics" in s)
    assert del_idx < daily_idx
    assert fake_conn.commits == 3


def test_postgres_incremental_recompute_skips_60day_raw_scan_when_derived_history_exists():
    """When `derived_daily_metrics` already covers `< start_day` (with `sri_grid_rle`),
    incremental `recompute_device_metrics(Dec 20..Dec 20)` MUST load raw streams ONLY for
    tight boundary `[Dec 19..Dec 21]` and NEVER query raw tables for 60 days back."""
    from app.analysis.streams import encode_sri_grid_rle

    raw_hr_query_windows: list[tuple[datetime, datetime]] = []
    start_hist = date(2026, 11, 1)
    target_day = date(2026, 12, 20)
    sample_rle = encode_sri_grid_rle([1] * 840 + [0] * 2040)

    prior_rows = []
    cur_d = start_hist
    while cur_d < target_day:
        sl_s = datetime(cur_d.year, cur_d.month, cur_d.day, 0, 0, tzinfo=timezone.utc)
        sl_e = datetime(cur_d.year, cur_d.month, cur_d.day, 7, 0, tzinfo=timezone.utc)
        prior_rows.append(
            (
                cur_d,
                4.15,
                52.0,
                95.0,
                sl_s,
                sl_e,
                60,
                {
                    "spt_min": 420.0,
                    "sri_grid_rle": sample_rle,
                    "hdcza_threshold_deg": 0.45,
                    "hdcza_valid_window": True,
                },
            )
        )
        cur_d += timedelta(days=1)

    class _IncrementalCursor:
        def __init__(self) -> None:
            self._one: Any = None
            self._rows: list[Any] = []

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql: str, params=None):
            norm = " ".join(sql.split())
            self._one = None
            self._rows = []
            if norm.startswith("SELECT MIN(ts), MAX(ts) FROM"):
                self._one = (
                    datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc),
                    datetime(2026, 12, 20, 18, 0, tzinfo=timezone.utc),
                )
            elif norm.startswith("SELECT MIN(start_ts), MAX(end_ts) FROM manual_workouts"):
                self._one = (None, None)
            elif "FROM derived_daily_metrics" in norm:
                self._rows = prior_rows
            elif "FROM hr_samples" in norm and params is not None and len(params) >= 3:
                raw_hr_query_windows.append((params[1], params[2]))
                self._rows = []

        def executemany(self, sql: str, params_seq):
            pass

        def fetchone(self):
            return self._one

        def fetchall(self):
            return list(self._rows)

    class _IncrementalConn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def cursor(self):
            return _IncrementalCursor()

        def commit(self):
            pass

    pg = PostgresStore({"host": "localhost"})
    pg._connect = lambda: _IncrementalConn()  # type: ignore[method-assign]

    res = pg.recompute_device_metrics(
        device_id="DEMO-STRAP-01",
        start_day=target_day,
        end_day=target_day,
        tz_offset_min=60,
    )
    assert res.days_recomputed == 1
    assert len(raw_hr_query_windows) > 0
    # Every single raw HR query MUST stay within tight boundary around Dec 20 (never Nov 1..Dec 17!)
    earliest_queried = min(lo for lo, _ in raw_hr_query_windows)
    assert earliest_queried >= datetime(2026, 12, 18, 0, 0, tzinfo=timezone.utc)
    assert len(raw_hr_query_windows) <= 4
