"""Comprehensive tests for Gate 5 Slice 5.2:
- Laboratory dry-run (`POST /v1/lab/simulate`): 90-day cap, validation, warmup baselines,
  parameter overrides & deltas, recovery band flips, strict zero-write proof on both
  InMemoryStore and PostgresStore mock, and selective anti-CSRF.
- AI Coach brief (`GET /v1/coach/brief`): JSON schema/units/QC flags/no 1Hz arrays,
  Markdown rendering (`text/markdown; charset=utf-8`), `days` cap `1..90`.
- Data exports (`GET /v1/export/{daily,workouts}.{json,csv}`): date/category/tag filters,
  `Content-Disposition: attachment` filename sanitization, CSV parsing, formula-injection
  neutralization on `notes`/`tags`/`category`, and intact numeric cells (including negatives).
"""
from __future__ import annotations

import copy
import csv
from datetime import date, datetime, timedelta, timezone
import io
import math
from pathlib import Path
import re
from typing import Any

from fastapi.testclient import TestClient
import pytest

from app.config import Settings
from app.analysis import FORMULA_VERSION
from app.main import create_app
from app.store import InMemoryStore, PostgresStore

BEARER_HEADERS = {"Authorization": "Bearer super-secret-token"}
TS_HEADERS = {"Tailscale-User-Login": "user@example.com"}
SAME_ORIGIN = {"Sec-Fetch-Site": "same-origin"}


def _make_client(
    tmp_path: Path,
    *,
    store: Any | None = None,
    session_cookie_secure: bool = False,
) -> tuple[TestClient, Any]:
    settings = Settings(
        db_host="whoop-db",
        db_port=5432,
        db_name="whoop",
        db_user="whoop",
        db_password="secret",
        api_token="super-secret-token",
        raw_root=tmp_path / "raw",
        migrations_dir=tmp_path / "migrations",
        allow_tailscale_user_header=True,
        allowed_tailscale_user="user@example.com",
        ingest_recompute_debounce_s=0.0,
        session_ttl_s=604800,
        session_cookie_secure=session_cookie_secure,
        web_dist_dir=tmp_path / "no_web_dist",
    )
    active_store = store if store is not None else InMemoryStore()
    app = create_app(
        settings=settings,
        store=active_store,
        run_migrations_on_startup=False,
    )
    return TestClient(app), active_store


def _seed_day_streams(
    store: InMemoryStore,
    device_id: str,
    day_d: date,
    *,
    tz_offset_min: int = 60,
    sleep_min: int = 240,
    hr_sleep: float = 55.0,
    rmssd_ms: float = 65.0,
    daytime_hr: float = 135.0,
    daytime_min: int = 45,
    pre_min: int = 30,
    sleep_motion_deg: float = 0.0,
    rr_duration_min: int | None = None,
) -> tuple[int, int]:
    """Seed compact, realistic 1 Hz HR/gravity and beat-aligned RR streams for one Biometric Day.

    Sleep always ends at 06:30 local so it maps deterministically to `day_d`.
    Returns `(sleep_start_ts, sleep_end_ts)`.
    """
    tz = timezone(timedelta(minutes=tz_offset_min))
    sleep_end = int(datetime(day_d.year, day_d.month, day_d.day, 6, 30, tzinfo=tz).timestamp())
    sleep_start = sleep_end - sleep_min * 60
    pre_start = sleep_start - pre_min * 60
    day_end = sleep_end + daytime_min * 60

    # Awake pre-sleep (active wrist movement)
    for ts in range(pre_start, sleep_start):
        store.hr_samples[(device_id, ts)] = 78.0
        angle = 0.75 if (ts // 5) % 2 == 0 else -0.75
        store.gravity_samples[(device_id, ts)] = (math.cos(angle), 0.0, math.sin(angle))

    # Nocturnal sleep (flat or gently oscillating gravity)
    motion_rad = math.radians(sleep_motion_deg)
    for ts in range(sleep_start, sleep_end):
        store.hr_samples[(device_id, ts)] = hr_sleep
        if sleep_motion_deg > 0.0:
            # Oscillate every 5s block so 30s mean abs diff ~= sleep_motion_deg
            ang = motion_rad / 2.0 if ((ts - sleep_start) // 5) % 2 == 0 else -motion_rad / 2.0
            store.gravity_samples[(device_id, ts)] = (math.cos(ang), 0.0, math.sin(ang))
        else:
            store.gravity_samples[(device_id, ts)] = (1.0, 0.0, 0.0)

    # Beat-aligned RR intervals so cumulative timing matches wall clock with zero dropouts
    mean_rr = 60000.0 / hr_sleep
    half_diff = rmssd_ms / 2.0
    t_ms = float(sleep_start * 1000)
    rr_end_ts = (
        min(sleep_end, sleep_start + rr_duration_min * 60)
        if rr_duration_min is not None
        else sleep_end
    )
    end_ms = float(rr_end_ts * 1000)
    seq_by_sec: dict[int, int] = {}
    beat_idx = 0
    while t_ms < end_ms:
        rr = int(round(mean_rr + (half_diff if beat_idx % 2 == 0 else -half_diff)))
        t_ms += rr
        if t_ms >= end_ms:
            break
        sec = int(t_ms // 1000)
        seq = seq_by_sec.get(sec, 0)
        seq_by_sec[sec] = seq + 1
        store.rr_intervals[(device_id, sec, seq)] = rr
        beat_idx += 1

    # Daytime awake / cardio block
    for ts in range(sleep_end, day_end):
        store.hr_samples[(device_id, ts)] = daytime_hr
        angle = 0.7 if (ts // 5) % 2 == 0 else -0.7
        store.gravity_samples[(device_id, ts)] = (math.cos(angle), 0.0, math.sin(angle))

    return sleep_start, sleep_end


# ── 1. Auth & Validation on All Slice 5.2 Endpoints ───────────────────────────


def test_slice52_endpoints_require_auth(tmp_path: Path):
    client, _ = _make_client(tmp_path)
    assert client.get("/v1/coach/brief", params={"device_id": "DEMO-STRAP-01"}).status_code == 401
    assert client.get("/v1/export/daily.json", params={"device_id": "DEMO-STRAP-01"}).status_code == 401
    assert client.get("/v1/export/daily.csv", params={"device_id": "DEMO-STRAP-01"}).status_code == 401
    assert client.get("/v1/export/workouts.json", params={"device_id": "DEMO-STRAP-01"}).status_code == 401
    assert client.get("/v1/export/workouts.csv", params={"device_id": "DEMO-STRAP-01"}).status_code == 401
    assert (
        client.post(
            "/v1/lab/simulate",
            json={
                "device_id": "DEMO-STRAP-01",
                "start_day": "2026-12-01",
                "end_day": "2026-12-07",
            },
        ).status_code
        == 401
    )


def test_lab_simulate_window_cap_validation_and_csrf(tmp_path: Path):
    client, _ = _make_client(tmp_path)
    base_start = date(2026, 9, 1)

    # 90 days inclusive -> allowed (200)
    end_90 = base_start + timedelta(days=89)
    r_90 = client.post(
        "/v1/lab/simulate",
        json={
            "device_id": "DEMO-STRAP-01",
            "start_day": base_start.isoformat(),
            "end_day": end_90.isoformat(),
        },
        headers=BEARER_HEADERS,
    )
    assert r_90.status_code == 200
    body_90 = r_90.json()
    assert body_90["days_count"] == 90
    assert body_90["warmup_start_day"] == (base_start - timedelta(days=60)).isoformat()
    assert body_90["summary_deltas"]["days_compared"] == 90

    # 91 days inclusive -> strictly 422
    end_91 = base_start + timedelta(days=90)
    r_91 = client.post(
        "/v1/lab/simulate",
        json={
            "device_id": "DEMO-STRAP-01",
            "start_day": base_start.isoformat(),
            "end_day": end_91.isoformat(),
        },
        headers=BEARER_HEADERS,
    )
    assert r_91.status_code == 422

    # Inverted range -> 422
    assert (
        client.post(
            "/v1/lab/simulate",
            json={
                "device_id": "DEMO-STRAP-01",
                "start_day": "2026-12-10",
                "end_day": "2026-12-09",
            },
            headers=BEARER_HEADERS,
        ).status_code
        == 422
    )

    # Out-of-bounds parameter overrides & unknown fields -> 422
    bad_params_cases = [
        {"half_life_nights": 1.0},
        {"half_life_nights": 61.0},
        {"winsor_sigma": 1.0},
        {"winsor_sigma": 6.5},
        {"t_ref": 50.0},
        {"t_ref": 2500.0},
        {"srpe_scale_c": 0.0},
        {"srpe_scale_c": 6.0},
        {"hdcza_p10_multiplier": 2.0},
        {"hdcza_threshold_deg": 0.1},
        {"hdcza_threshold_deg": 12.0},
        {"unknown_param": 123},
        # Invalid recovery weight sum (partial override breaks sum=1.0)
        {"recovery_weight_hrv": 0.70},
        {"recovery_weight_hrv": 0.50, "recovery_weight_rhr": 0.20, "recovery_weight_sleep": 0.20},
    ]
    for bad_params in bad_params_cases:
        resp = client.post(
            "/v1/lab/simulate",
            json={
                "device_id": "DEMO-STRAP-01",
                "start_day": "2026-12-01",
                "end_day": "2026-12-02",
                "params": bad_params,
            },
            headers=BEARER_HEADERS,
        )
        assert resp.status_code == 422, f"Expected 422 for params={bad_params}, got {resp.status_code}"

    # Valid recovery weight triplet within 1e-4 tolerance -> 200
    r_w_ok = client.post(
        "/v1/lab/simulate",
        json={
            "device_id": "DEMO-STRAP-01",
            "start_day": "2026-12-01",
            "end_day": "2026-12-02",
            "params": {
                "recovery_weight_hrv": 0.3333,
                "recovery_weight_rhr": 0.3333,
                "recovery_weight_sleep": 0.3334,
            },
        },
        headers=BEARER_HEADERS,
    )
    assert r_w_ok.status_code == 200

    # Selective anti-CSRF on POST /v1/lab/simulate
    sim_payload = {
        "device_id": "DEMO-STRAP-01",
        "start_day": "2026-12-01",
        "end_day": "2026-12-02",
    }
    # Tailscale auth blocked without Sec-Fetch-Site: same-origin, allowed with it
    assert client.post("/v1/lab/simulate", json=sim_payload, headers=TS_HEADERS).status_code == 403
    assert (
        client.post(
            "/v1/lab/simulate",
            json=sim_payload,
            headers={**TS_HEADERS, "Sec-Fetch-Site": "cross-site"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/v1/lab/simulate",
            json=sim_payload,
            headers={**TS_HEADERS, **SAME_ORIGIN},
        ).status_code
        == 200
    )

    # Cookie auth blocked without Sec-Fetch-Site: same-origin, allowed with it
    assert client.post("/v1/auth/session", json={"token": "super-secret-token"}).status_code == 200
    assert client.post("/v1/lab/simulate", json=sim_payload).status_code == 403
    assert client.post("/v1/lab/simulate", json=sim_payload, headers=SAME_ORIGIN).status_code == 200
    client.cookies.clear()

    # Bearer auth exempt from Sec-Fetch-Site even if cross-site header is sent
    assert (
        client.post(
            "/v1/lab/simulate",
            json=sim_payload,
            headers={**BEARER_HEADERS, "Sec-Fetch-Site": "cross-site"},
        ).status_code
        == 200
    )


# ── 2. Lab Warmup, Parameter Overrides, Deltas & Strict Zero-Write Proof ──────


def test_lab_simulate_warmup_overrides_deltas_and_inmemory_zero_write(tmp_path: Path):
    client, store = _make_client(tmp_path)
    dev = "DEMO-STRAP-01"
    tz = timezone(timedelta(hours=1))

    client.post(
        "/v1/profile",
        json={
            "device_id": dev,
            "effective_from": "2026-11-01",
            "sleep_target_min": 450,
            "hrmax_override": 190.0,
            "height_cm": 175.0,
            "weight_kg": 70.0,
            "sex": "male",
        },
        headers=BEARER_HEADERS,
    )

    # Seed 18 warmup days (Nov 21..Dec 8) + 2 target days (Dec 9..Dec 10)
    # Days 1..14: steady baseline (HRV=60ms, RHR=55bpm, 420m sleep)
    # Days 15..18: higher HRV regime (HRV=78ms) so EWMA half_life_nights (<14 vs >14) diverges!
    # Dec 9: outlier night + normal day
    # Dec 10: high HRV (85ms), low RHR (51bpm), SHORT sleep (210m vs 450m target) ->
    #         shifting weight heavily onto sleep flips recovery band green -> yellow/red!
    start_hist = date(2026, 11, 21)
    for i in range(18):
        d = start_hist + timedelta(days=i)
        if i == 10:
            # One outlier night to exercise winsor_sigma too
            rmssd = 130.0
        elif i >= 14:
            rmssd = 78.0
        else:
            rmssd = 60.0
        # Seed Dec 8 (i == 17) with >= 16h inside Noon-to-Noon [12:00 Dec 7, 12:00 Dec 8)
        # so adaptive HDCZA p10*15 (~1.5 deg) qualifies under the >= 16h completeness gate
        _seed_day_streams(
            store,
            dev,
            d,
            tz_offset_min=60,
            sleep_min=195,
            hr_sleep=55.0,
            rmssd_ms=rmssd,
            daytime_hr=120.0,
            daytime_min=30,
            pre_min=840 if i == 17 else 30,
            sleep_motion_deg=0.1,
            rr_duration_min=45,
        )

    # Target day 1: Dec 9 — mild nocturnal wrist motion (1.0 deg < adaptive ~1.5 deg threshold)
    # so production detects sleep while tighter HDCZA threshold (0.5 deg) or multiplier (6.0) rejects it
    _seed_day_streams(
        store,
        dev,
        date(2026, 12, 9),
        tz_offset_min=60,
        sleep_min=240,
        hr_sleep=54.0,
        rmssd_ms=65.0,
        daytime_hr=145.0,
        daytime_min=45,
        sleep_motion_deg=1.0,
        rr_duration_min=45,
    )
    # Target day 2: Dec 10 — very high HRV + very short sleep (210m vs 450m target) + strength workout with sRPE=9
    _seed_day_streams(
        store,
        dev,
        date(2026, 12, 10),
        tz_offset_min=60,
        sleep_min=210,
        hr_sleep=50.0,
        rmssd_ms=92.0,
        daytime_hr=150.0,
        daytime_min=45,
        sleep_motion_deg=0.1,
        rr_duration_min=45,
    )

    wk_s = datetime(2026, 12, 10, 17, 0, tzinfo=tz)
    wk_e = datetime(2026, 12, 10, 18, 0, tzinfo=tz)
    for ts in range(int(wk_s.timestamp()), int(wk_e.timestamp()) + 1):
        store.hr_samples[(dev, ts)] = 118.0  # low cardio HR (strength), high sRPE=9 -> sRPE dominates hybrid_load
    r_wk = client.post(
        "/v1/workouts/manual",
        json={
            "workout_id": "wk-lab-strength",
            "device_id": dev,
            "category": "strength",
            "start_ts": wk_s.isoformat(),
            "end_ts": wk_e.isoformat(),
            "srpe": 9,
            "tz_offset_min": 60,
        },
        headers=BEARER_HEADERS,
    )
    assert r_wk.status_code == 200

    # Compute production metrics for Dec 9..Dec 10 first so derived tables are populated
    r_rec = client.post(
        "/v1/recompute",
        json={"device_id": dev, "start_day": "2026-12-09", "end_day": "2026-12-10", "tz_offset_min": 60},
        headers=BEARER_HEADERS,
    )
    assert r_rec.status_code == 200

    # Snapshot EVERY table in InMemoryStore before running Lab simulations
    before_snapshot = {
        "devices": copy.deepcopy(store.devices),
        "raw_batches": copy.deepcopy(store.raw_batches),
        "hr_samples": copy.deepcopy(store.hr_samples),
        "rr_intervals": copy.deepcopy(store.rr_intervals),
        "gravity_samples": copy.deepcopy(store.gravity_samples),
        "battery_samples": copy.deepcopy(store.battery_samples),
        "manual_workouts": copy.deepcopy(store.manual_workouts),
        "user_profiles": copy.deepcopy(store.user_profiles),
        "derived_sleep_sessions": copy.deepcopy(store.derived_sleep_sessions),
        "derived_daily_metrics": copy.deepcopy(store.derived_daily_metrics),
        "derived_workout_metrics": copy.deepcopy(store.derived_workout_metrics),
        "derived_baselines": copy.deepcopy(store.derived_baselines),
    }

    # A) Identity run (no overrides) -> 0.0 deltas & warmup baseline active (NOT calibrating!)
    r_ident = client.post(
        "/v1/lab/simulate",
        json={
            "device_id": dev,
            "start_day": "2026-12-09",
            "end_day": "2026-12-10",
            "tz_offset_min": 60,
        },
        headers=BEARER_HEADERS,
    )
    assert r_ident.status_code == 200
    ident = r_ident.json()
    assert ident["days_count"] == 2
    assert ident["warmup_start_day"] == (date(2026, 12, 9) - timedelta(days=60)).isoformat()
    assert ident["production_params"] == ident["candidate_params"]
    assert ident["summary_deltas"]["recovery_band_changes_count"] == 0
    for day_cmp in ident["days"]:
        assert day_cmp["production"]["calibrating"] is False
        assert day_cmp["production"]["recovery"] is not None
        assert day_cmp["recovery_band_changed"] is False
        for k in ("avg_hrv", "resting_hr", "total_sleep_min", "recovery", "strain", "hybrid_load"):
            if day_cmp["deltas"][k] is not None:
                assert day_cmp["deltas"][k] == pytest.approx(0.0, abs=1e-9)

    # B) Multi-parameter candidate run (half_life, winsor, t_ref, srpe_scale_c, recovery weights)
    r_cand = client.post(
        "/v1/lab/simulate",
        json={
            "device_id": dev,
            "start_day": "2026-12-09",
            "end_day": "2026-12-10",
            "tz_offset_min": 60,
            "params": {
                "half_life_nights": 4.0,
                "winsor_sigma": 1.8,
                "t_ref": 250.0,
                "srpe_scale_c": 1.5,
                "recovery_weight_hrv": 0.10,
                "recovery_weight_rhr": 0.10,
                "recovery_weight_sleep": 0.80,
            },
        },
        headers=BEARER_HEADERS,
    )
    assert r_cand.status_code == 200
    cand = r_cand.json()
    assert cand["candidate_params"]["t_ref"] == pytest.approx(250.0)
    assert cand["candidate_params"]["srpe_scale_c"] == pytest.approx(1.5)
    assert cand["candidate_params"]["recovery_weight_sleep"] == pytest.approx(0.80)

    dec10 = next(d for d in cand["days"] if d["day"] == "2026-12-10")
    # Smaller t_ref increases 0..21 strain
    assert dec10["deltas"]["strain"] > 0.0
    # Larger srpe_scale_c increases hybrid_load on strength workout day
    assert dec10["deltas"]["hybrid_load"] > 100.0
    # Heavy sleep weight on a short-sleep / high-HRV night lowers recovery and flips band!
    assert dec10["deltas"]["recovery"] < -15.0
    assert dec10["production"]["recovery_band"] != dec10["candidate"]["recovery_band"]
    assert dec10["recovery_band_changed"] is True
    assert cand["summary_deltas"]["recovery_band_changes_count"] >= 1
    assert cand["summary_deltas"]["recovery"]["max_abs_delta"] > 15.0
    assert cand["summary_deltas"]["strain"]["max_abs_delta"] > 0.0
    assert cand["summary_deltas"]["hybrid_load"]["max_abs_delta"] > 100.0

    # C) Half-life isolation test: only changing half_life_nights (14 -> 3) moves recovery via warmup EWMA
    r_hl = client.post(
        "/v1/lab/simulate",
        json={
            "device_id": dev,
            "start_day": "2026-12-09",
            "end_day": "2026-12-10",
            "tz_offset_min": 60,
            "params": {"half_life_nights": 3.0},
        },
        headers=BEARER_HEADERS,
    )
    assert r_hl.status_code == 200
    hl = r_hl.json()
    assert hl["summary_deltas"]["recovery"]["max_abs_delta"] > 0.01

    # D) HDCZA threshold override test: tight threshold (0.5 deg) rejects Dec 9's 1.2-deg sleep block
    r_hdcza = client.post(
        "/v1/lab/simulate",
        json={
            "device_id": dev,
            "start_day": "2026-12-09",
            "end_day": "2026-12-09",
            "tz_offset_min": 60,
            "params": {"hdcza_threshold_deg": 0.5},
        },
        headers=BEARER_HEADERS,
    )
    assert r_hdcza.status_code == 200
    hdcza_d9 = r_hdcza.json()["days"][0]
    assert hdcza_d9["production"]["total_sleep_min"] is not None
    assert hdcza_d9["candidate"]["total_sleep_min"] is None

    # STRICT ZERO-WRITE PROOF on InMemoryStore: every single table must be byte-for-byte unchanged
    after_snapshot = {
        "devices": store.devices,
        "raw_batches": store.raw_batches,
        "hr_samples": store.hr_samples,
        "rr_intervals": store.rr_intervals,
        "gravity_samples": store.gravity_samples,
        "battery_samples": store.battery_samples,
        "manual_workouts": store.manual_workouts,
        "user_profiles": store.user_profiles,
        "derived_sleep_sessions": store.derived_sleep_sessions,
        "derived_daily_metrics": store.derived_daily_metrics,
        "derived_workout_metrics": store.derived_workout_metrics,
        "derived_baselines": store.derived_baselines,
    }
    assert after_snapshot == before_snapshot


def test_lab_simulate_postgres_store_strict_zero_writes_and_zero_locks(tmp_path: Path):
    executed_sql: list[str] = []
    executemany_calls: list[str] = []
    commits = 0

    t0 = datetime(2026, 12, 10, 6, 0, tzinfo=timezone.utc)
    t1 = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)

    class _ReadOnlyAuditCursor:
        def __init__(self) -> None:
            self._one: Any = None
            self._rows: list[Any] = []

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql: str, params=None):
            norm = " ".join(sql.split())
            executed_sql.append(norm)
            self._one = None
            self._rows = []

            if norm.startswith("SELECT MAX(ts) FROM"):
                self._one = (t1,)
            elif "FROM raw_batches" in norm:
                self._rows = [(int(t0.timestamp()), int(t1.timestamp()), 60)]
            elif "FROM hr_samples" in norm:
                base = int(t0.timestamp())
                self._rows = [(base + i, 130.0) for i in range(600)]
            elif "FROM rr_intervals" in norm:
                self._rows = []
            elif "FROM gravity_samples" in norm:
                self._rows = []
            elif "FROM manual_workouts" in norm:
                self._rows = []
            elif "FROM user_profile_history" in norm:
                self._rows = [(t0, 175.0, 70.0, date(1990, 1, 15), "male", 190.0, 450)]

        def executemany(self, sql: str, params_seq):
            executemany_calls.append(" ".join(sql.split()))

        def fetchone(self):
            return self._one

        def fetchall(self):
            return list(self._rows)

    class _ReadOnlyAuditConn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def cursor(self):
            return _ReadOnlyAuditCursor()

        def commit(self):
            nonlocal commits
            commits += 1

    pg_store = PostgresStore({"host": "localhost"})
    pg_store._connect = lambda: _ReadOnlyAuditConn()  # type: ignore[method-assign]
    client, _ = _make_client(tmp_path, store=pg_store)

    r = client.post(
        "/v1/lab/simulate",
        json={
            "device_id": "DEMO-STRAP-01",
            "start_day": "2026-12-10",
            "end_day": "2026-12-10",
            "params": {"t_ref": 300.0},
        },
        headers=BEARER_HEADERS,
    )
    assert r.status_code == 200
    body = r.json()
    assert body["days_count"] == 1
    assert body["days"][0]["deltas"]["strain"] > 0.0

    # Strict zero-write & zero-advisory-lock assertions
    assert len(executed_sql) >= 5
    forbidden = (
        "INSERT",
        "UPDATE",
        "DELETE",
        "TRUNCATE",
        "CREATE",
        "ALTER",
        "DROP",
        "PG_ADVISORY_XACT_LOCK",
        "PG_ADVISORY_LOCK",
    )
    for sql in executed_sql:
        upper = sql.upper()
        assert upper.startswith("SELECT "), f"Non-SELECT statement executed in Lab: {sql}"
        for kw in forbidden:
            assert kw not in upper, f"Forbidden SQL keyword {kw} in Lab simulation: {sql}"
    assert executemany_calls == []
    assert commits == 0


# ── 3. AI Coach Brief (JSON & Markdown) ───────────────────────────────────────


def test_coach_brief_json_markdown_units_qc_and_days_cap(tmp_path: Path):
    client, store = _make_client(tmp_path)
    dev = "DEMO-STRAP-01"
    tz = timezone(timedelta(hours=1))

    # Validation: days outside 1..90 or bad format -> 422
    assert (
        client.get("/v1/coach/brief", params={"device_id": dev, "days": 0}, headers=BEARER_HEADERS).status_code
        == 422
    )
    assert (
        client.get("/v1/coach/brief", params={"device_id": dev, "days": 91}, headers=BEARER_HEADERS).status_code
        == 422
    )
    assert (
        client.get(
            "/v1/coach/brief",
            params={"device_id": dev, "format": "xml"},
            headers=BEARER_HEADERS,
        ).status_code
        == 422
    )

    # Seed profile, 7 days of streams, and 1 workout with HR + HRR recovery tail
    client.post(
        "/v1/profile",
        json={
            "device_id": dev,
            "effective_from": "2026-12-01",
            "birth_date": "1990-01-15",
            "sex": "male",
            "height_cm": 175.0,
            "weight_kg": 70.0,
            "sleep_target_min": 465,
            "hrmax_override": 190.0,
        },
        headers=BEARER_HEADERS,
    )

    for i in range(7):
        d = date(2026, 12, 4) + timedelta(days=i)
        _seed_day_streams(
            store,
            dev,
            d,
            tz_offset_min=60,
            sleep_min=240,
            hr_sleep=53.0 - (1.0 if i == 6 else 0.0),
            rmssd_ms=64.0 + (10.0 if i == 6 else 0.0),
            daytime_hr=110.0,
            daytime_min=30,
        )

    wk_s = datetime(2026, 12, 10, 18, 0, tzinfo=tz)
    wk_e = datetime(2026, 12, 10, 18, 45, tzinfo=tz)
    for ts in range(int(wk_s.timestamp()), int(wk_e.timestamp()) + 1):
        store.hr_samples[(dev, ts)] = 172.0 if ts >= int(wk_e.timestamp()) - 120 else 152.0
    for ts in range(int(wk_e.timestamp()) + 1, int(wk_e.timestamp()) + 181):
        store.hr_samples[(dev, ts)] = 140.0 if ts <= int(wk_e.timestamp()) + 65 else 124.0

    r_wk = client.post(
        "/v1/workouts/manual",
        json={
            "workout_id": "wk-brief-padel",
            "device_id": dev,
            "category": "padel",
            "start_ts": wk_s.isoformat(),
            "end_ts": wk_e.isoformat(),
            "srpe": 7,
            "recovery_protocol": "passive",
            "tags": ["match", "indoor"],
            "notes": "Strong 3-set match | good legs",
            "tz_offset_min": 60,
        },
        headers=BEARER_HEADERS,
    )
    assert r_wk.status_code == 200

    assert (
        client.post(
            "/v1/recompute",
            json={"device_id": dev, "start_day": "2026-12-04", "end_day": "2026-12-10", "tz_offset_min": 60},
            headers=BEARER_HEADERS,
        ).status_code
        == 200
    )

    # 1. JSON format
    r_json = client.get(
        "/v1/coach/brief",
        params={"device_id": dev, "days": 7, "format": "json"},
        headers=BEARER_HEADERS,
    )
    assert r_json.status_code == 200
    data = r_json.json()
    assert data["device_id"] == dev
    assert data["window_days"] == 7
    assert data["start_day"] == "2026-12-04"
    assert data["end_day"] == "2026-12-10"
    assert data["days_present"] == 7
    assert data["workouts_count"] == 1

    # Profile fields
    prof = data["profile"]
    assert prof["hrmax_override"] == pytest.approx(190.0)
    assert prof["hrmax_used"] == pytest.approx(190.0)
    assert prof["sleep_target_min"] == 465
    assert prof["height_cm"] == pytest.approx(175.0)
    assert prof["weight_kg"] == pytest.approx(70.0)
    assert prof["sex"] == "male"
    assert prof["effective_from"] == "2026-12-01"

    # Baselines for all 3 canonical metrics + deviation vs baseline
    for metric_id in ("ln_rmssd", "rhr", "efficiency_spt"):
        b = data["baselines"][metric_id]
        assert b["ewma_mean"] is not None
        assert b["mad_sigma"] is not None
        assert b["valid_nights"] >= 4
        assert b["confidence"] in {"calibrating", "low", "trusted"}
        assert isinstance(b["stale"], bool)
        assert b["latest_value"] is not None
        assert b["delta"] is not None
        assert b["z_score"] is not None

    # Daily schema, explicit units, QC flags, and NO 1Hz HR / stage arrays
    d0 = data["daily"][0]
    assert d0["day"] == "2026-12-10"
    expected_daily_keys = {
        "day",
        "resting_hr_bpm",
        "avg_hrv_ms",
        "ln_rmssd",
        "recovery_pct",
        "recovery_band",
        "total_sleep_min",
        "sleep_efficiency_pct",
        "deep_sleep_min",
        "rem_sleep_min",
        "light_sleep_min",
        "waso_min",
        "sri",
        "social_jetlag_min",
        "strain",
        "trimp",
        "hybrid_load",
        "srpe_load_au",
        "confidence",
        "calibrating",
        "provisional",
        "baseline_stale",
        "worn_pct",
        "rr_coverage_pct",
        "sleep_coverage_pct",
    }
    assert expected_daily_keys.issubset(set(d0.keys()))
    assert d0["recovery_pct"] is not None
    assert d0["calibrating"] is False

    # Workout schema
    w0 = data["workouts"][0]
    expected_wk_keys = {
        "workout_id",
        "day",
        "category",
        "start_ts",
        "end_ts",
        "active_duration_s",
        "duration_min",
        "avg_hr_bpm",
        "peak_hr_bpm",
        "zone_time_pct",
        "trimp",
        "strain",
        "srpe",
        "srpe_load_au",
        "hybrid_load",
        "hrr_1min_bpm",
        "hrr_2min_bpm",
        "time_above_85_hrmax_s",
        "recovery_protocol",
        "tags",
        "notes",
    }
    assert expected_wk_keys.issubset(set(w0.keys()))
    assert w0["workout_id"] == "wk-brief-padel"
    assert w0["duration_min"] == pytest.approx(45.0)
    assert w0["hrr_1min_bpm"] is not None and w0["hrr_1min_bpm"] > 20.0
    assert w0["time_above_85_hrmax_s"] > 0

    # Ensure zero 1Hz HR / stage arrays anywhere in JSON payload
    raw_json_txt = r_json.text
    for forbidden_key in ('"hr_series_1m"', '"samples"', '"stages"', '"hr_by_sec"'):
        assert forbidden_key not in raw_json_txt

    # 2. Markdown format
    r_md = client.get(
        "/v1/coach/brief",
        params={"device_id": dev, "days": 7, "format": "markdown"},
        headers=BEARER_HEADERS,
    )
    assert r_md.status_code == 200
    assert r_md.headers["content-type"].lower() == "text/markdown; charset=utf-8"
    md = r_md.text
    assert f"# OpenStrap Biometrics Brief — `{dev}`" in md
    assert "## Athlete Profile" in md
    assert "## Personal Baselines (EWMA ± MAD)" in md
    assert "## Daily Summary (Most Recent First)" in md
    assert "## Workouts" in md
    assert "190.0 bpm" in md
    assert "465 min" in md
    assert "padel" in md
    assert "Strong 3-set match \\| good legs" in md  # pipe escaped cleanly for Markdown table


# ── 4. Data Exports (JSON/CSV, Filters, Attachment Headers, CSV Injection) ────


def test_exports_filters_attachment_sanitization_and_csv_formula_neutralization(tmp_path: Path):
    client, store = _make_client(tmp_path)
    fv = FORMULA_VERSION
    dev = "DEMO-STRAP-01"

    # Validation: end_day < start_day -> 422 on all 4 export routes
    for path in (
        "/v1/export/daily.json",
        "/v1/export/daily.csv",
        "/v1/export/workouts.json",
        "/v1/export/workouts.csv",
    ):
        r_bad = client.get(
            path,
            params={"device_id": dev, "start_day": "2026-12-10", "end_day": "2026-12-08"},
            headers=BEARER_HEADERS,
        )
        assert r_bad.status_code == 422

    # Seed workouts FIRST (POST /v1/workouts/manual triggers recompute), then seed derived rows
    injection_cases = [
        ("wk-inj-1", "strength", "2026-12-09T17:00:00Z", "2026-12-09T18:00:00Z", -300, ["=SUM(A1)", "hevy"], "=SUM(A1)"),
        ("wk-inj-2", "padel", "2026-12-10T10:00:00Z", "2026-12-10T11:00:00Z", 60, ["+cmd", "match"], "+cmd"),
        ("wk-inj-3", "hiit", "2026-12-10T14:00:00Z", "2026-12-10T14:30:00Z", 60, ["-1+1"], "-1+1"),
        ("wk-inj-4", "running", "2026-12-10T18:00:00Z", "2026-12-10T18:45:00Z", 60, ["@IMPORT"], "@IMPORT"),
        ("wk-inj-5", "strength", "2026-12-10T20:00:00Z", "2026-12-10T20:30:00Z", 60, [" =SUM(B2)"], "\t=1+1"),
    ]
    for wid, cat, st, en, tz_off, tags, note in injection_cases:
        r_w = client.post(
            "/v1/workouts/manual",
            json={
                "workout_id": wid,
                "device_id": dev,
                "category": cat,
                "start_ts": st,
                "end_ts": en,
                "srpe": 7,
                "tags": tags,
                "notes": note,
                "tz_offset_min": tz_off,
            },
            headers=BEARER_HEADERS,
        )
        assert r_w.status_code == 200

    # Attach derived workout metrics AFTER all POSTs (which trigger recompute) including negative hrr_1min
    for wid, *_ in injection_cases:
        store.derived_workout_metrics[(wid, fv)] = {
            "workout_id": wid,
            "formula_version": fv,
            "avg_hr": 148.5,
            "peak_hr": 176,
            "robust_peak_hr": 174.0,
            "trimp": 92.5,
            "strain": 10.2,
            "srpe_load": 210.0,
            "hybrid_load": 92.5,
            "hrr_1min": -4.5 if wid == "wk-inj-1" else 28.0,
            "hrr_2min": 42.0,
            "time_above_85_hrmax_s": 120,
            "zone_time_pct": {"0": 5.0, "1": 10.0, "2": 20.0, "3": 35.0, "4": 25.0, "5": 5.0},
            "hrmax_used": 190.0,
            "recovery_protocol": "passive",
        }

    # Seed two daily rows (including negative tz_offset_min & negative social_jetlag_min!)
    for d, sjl, tz_off, rec in [
        (date(2026, 12, 9), -18.5, -300, 72.4),
        (date(2026, 12, 10), 12.0, 60, 58.1),
    ]:
        store.derived_daily_metrics[(dev, d, fv)] = {
            "device_id": dev,
            "day": d,
            "formula_version": fv,
            "total_sleep_min": 430.0,
            "efficiency": 92.5,
            "deep_min": 95.0,
            "rem_min": 105.0,
            "light_min": 230.0,
            "disturbances": 2,
            "sleep_consistency": 84.0,
            "resting_hr": 52.0,
            "avg_hrv": 68.5,
            "recovery": rec,
            "strain": 11.4,
            "hybrid_load": 140.0,
            "sleep_start": None,
            "sleep_end": None,
            "metadata": {
                "recovery_band": "green" if rec >= 67 else "yellow",
                "calibrating": False,
                "sleep_target_min": 450,
                "sleep_performance_pct": 95.56,
                "spt_min": 450.0,
                "waso_min": 20.0,
                "hrmax_used": 190.0,
            },
            "provisional": False,
            "confidence": "trusted",
            "baseline_stale": False,
            "rr_coverage_pct": 94.0,
            "sleep_coverage_pct": 99.0,
            "worn_pct": 98.5,
            "ln_rmssd": 4.2268,
            "trimp": 120.0,
            "srpe_load_au": 360.0,
            "sri": 84.0,
            "social_jetlag_min": sjl,
            "tz_offset_min": tz_off,
        }

    # 1. Daily JSON & CSV with range filter + negative numeric checks
    r_dj = client.get(
        "/v1/export/daily.json",
        params={"device_id": dev, "start_day": "2026-12-09", "end_day": "2026-12-09"},
        headers=BEARER_HEADERS,
    )
    assert r_dj.status_code == 200
    assert r_dj.headers["content-type"].startswith("application/json")
    assert r_dj.headers["content-disposition"] == (
        f'attachment; filename="openstrap_daily_{dev}_2026-12-09_2026-12-09.json"'
    )
    dj = r_dj.json()
    assert dj["count"] == 1
    assert dj["items"][0]["day"] == "2026-12-09"
    assert dj["items"][0]["social_jetlag_min"] == pytest.approx(-18.5)

    r_dc = client.get(
        "/v1/export/daily.csv",
        params={"device_id": dev, "start_day": "2026-12-09", "end_day": "2026-12-10"},
        headers=BEARER_HEADERS,
    )
    assert r_dc.status_code == 200
    assert r_dc.headers["content-type"].lower() == "text/csv; charset=utf-8"
    assert r_dc.headers["content-disposition"].startswith("attachment; filename=")
    daily_rows = list(csv.DictReader(io.StringIO(r_dc.text)))
    assert len(daily_rows) == 2
    row_dec9 = next(r for r in daily_rows if r["day"] == "2026-12-09")
    # Negative numeric columns MUST NOT be prefixed with apostrophe
    assert row_dec9["tz_offset_min"] == "-300"
    assert int(row_dec9["tz_offset_min"]) == -300
    assert row_dec9["social_jetlag_min"] == "-18.5"
    assert float(row_dec9["social_jetlag_min"]) == pytest.approx(-18.5)

    # 2. Workouts JSON with category & tag filters
    r_wj = client.get(
        "/v1/export/workouts.json",
        params={"device_id": dev, "category": "padel", "tag": "match"},
        headers=BEARER_HEADERS,
    )
    assert r_wj.status_code == 200
    assert r_wj.headers["content-type"].startswith("application/json")
    assert r_wj.headers["content-disposition"].startswith('attachment; filename="openstrap_workouts_')
    wj = r_wj.json()
    assert wj["count"] == 1
    assert wj["items"][0]["workout_id"] == "wk-inj-2"

    # 3. Workouts CSV: formula injection neutralization + intact negative numerics
    r_wc = client.get(
        "/v1/export/workouts.csv",
        params={"device_id": dev},
        headers=BEARER_HEADERS,
    )
    assert r_wc.status_code == 200
    assert r_wc.headers["content-type"].lower() == "text/csv; charset=utf-8"
    wk_rows = {r["workout_id"]: r for r in csv.DictReader(io.StringIO(r_wc.text))}
    assert len(wk_rows) == 5

    # Dangerous free-text values MUST be neutralized with leading single quote
    assert wk_rows["wk-inj-1"]["notes"] == "'=SUM(A1)"
    assert wk_rows["wk-inj-1"]["tags"] == "'=SUM(A1); hevy"
    assert wk_rows["wk-inj-2"]["notes"] == "'+cmd"
    assert wk_rows["wk-inj-2"]["tags"] == "'+cmd; match"
    assert wk_rows["wk-inj-3"]["notes"] == "'-1+1"
    assert wk_rows["wk-inj-3"]["tags"] == "'-1+1"
    assert wk_rows["wk-inj-4"]["notes"] == "'@IMPORT"
    assert wk_rows["wk-inj-4"]["tags"] == "'@IMPORT"
    assert wk_rows["wk-inj-5"]["notes"] == "'\t=1+1"
    assert wk_rows["wk-inj-5"]["tags"] == "' =SUM(B2)"

    # Numeric columns (including negative tz_offset_min and negative hrr_1min_bpm) stay raw numeric!
    assert wk_rows["wk-inj-1"]["tz_offset_min"] == "-300"
    assert int(wk_rows["wk-inj-1"]["tz_offset_min"]) == -300
    assert wk_rows["wk-inj-1"]["hrr_1min_bpm"] == "-4.5"
    assert float(wk_rows["wk-inj-1"]["hrr_1min_bpm"]) == pytest.approx(-4.5)
    assert float(wk_rows["wk-inj-1"]["z3_pct"]) == pytest.approx(35.0)

    # 4. Attachment filename sanitization against path traversal / header injection & max-len extension retention
    evil_dev = '../bad; filename="pwned.exe"/dev'
    r_san = client.get(
        "/v1/export/daily.csv",
        params={"device_id": evil_dev},
        headers=BEARER_HEADERS,
    )
    assert r_san.status_code == 200
    cd = r_san.headers["content-disposition"]
    match = re.fullmatch(r'attachment; filename="([A-Za-z0-9._-]+)"', cd)
    assert match is not None, f"Unsafe Content-Disposition header: {cd}"
    fname = match.group(1)
    assert ".." not in fname
    assert "/" not in fname
    assert ";" not in fname
    assert fname.endswith(".csv")

    long_dev = "D" * 64
    r_long = client.get(
        "/v1/export/workouts.json",
        params={"device_id": long_dev, "start_day": "2026-12-01", "end_day": "2026-12-10"},
        headers=BEARER_HEADERS,
    )
    assert r_long.status_code == 200
    long_cd = r_long.headers["content-disposition"]
    long_match = re.fullmatch(r'attachment; filename="([A-Za-z0-9._-]+)"', long_cd)
    assert long_match is not None
    assert long_match.group(1).endswith(".json")


def test_csv_neutralization_all_prefixes_and_hdcza_p10_multiplier(tmp_path: Path):
    from app.export import neutralize_csv_text

    # Every dangerous prefix (raw and after leading spaces) is prefixed with `'`
    for raw in ("=SUM(A1)", "+cmd", "-1+1", "@IMPORT", "\t=1+1", "\r=2+2", "  =HYPERLINK()", "  -2+3"):
        assert neutralize_csv_text(raw) == "'" + raw
    # Benign strings stay untouched
    for safe in ("", "padel", "Strong session", "passive", "hevy"):
        assert neutralize_csv_text(safe) == safe
    assert neutralize_csv_text(None) == ""

    # Verify adaptive hdcza_p10_multiplier override shifts sleep detection on 1.0 deg night
    client, store = _make_client(tmp_path)
    dev = "DEMO-STRAP-01"
    # Seed Dec 8 with >= 16h inside Noon-to-Noon [12:00 Dec 7, 12:00 Dec 8) so adaptive
    # p10 * multiplier qualifies under the >= 16h gate; Dec 9 borrows Dec 8's threshold.
    _seed_day_streams(
        store,
        dev,
        date(2026, 12, 8),
        tz_offset_min=60,
        sleep_min=200,
        pre_min=840,
        daytime_min=45,
        sleep_motion_deg=0.1,
        rr_duration_min=0,
    )
    _seed_day_streams(
        store,
        dev,
        date(2026, 12, 9),
        tz_offset_min=60,
        sleep_min=200,
        sleep_motion_deg=1.0,
        rr_duration_min=0,
    )
    # Production multiplier=15.0 -> ~1.5 deg threshold (detects Dec 9 sleep);
    # Candidate multiplier=6.0 -> ~0.6 deg threshold (rejects Dec 9 1.0-deg block)
    r_mult = client.post(
        "/v1/lab/simulate",
        json={
            "device_id": dev,
            "start_day": "2026-12-09",
            "end_day": "2026-12-09",
            "tz_offset_min": 60,
            "params": {"hdcza_p10_multiplier": 6.0},
        },
        headers=BEARER_HEADERS,
    )
    assert r_mult.status_code == 200
    d9 = r_mult.json()["days"][0]
    assert d9["production"]["total_sleep_min"] is not None
    assert d9["candidate"]["total_sleep_min"] is None
