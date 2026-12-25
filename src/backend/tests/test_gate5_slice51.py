"""Comprehensive tests for Gate 5 Slice 5.1:
- Browser auth (Bearer, Tailscale, signed HMAC cookie, expiry, logout) & selective anti-CSRF
- Defensive conditional SPA static mount, cache headers, traversal guard, /v1/* 404 guarantee
- New read/drill-down endpoints (/v1/devices, /v1/metrics/baselines, /v1/sleep/detail,
  /v1/workouts, /v1/workouts/{id}/series, /v1/workouts/hr-preview, /v1/profile/history)
- Upgraded POST /v1/workouts/manual (optional UUID, midnight/edit/HRmax forward recompute)
- PostgresStore SQL contract tests for all new methods
"""
from __future__ import annotations

import base64
from datetime import date, datetime, timedelta, timezone
import math
from pathlib import Path
import time as pytime
from typing import Any
import uuid

from fastapi.testclient import TestClient
import pytest

from app.auth import (
    SESSION_COOKIE_NAME,
    create_session_cookie_value,
    verify_session_cookie_value,
)
from app.analysis import FORMULA_VERSION
from app.config import Settings
from app.main import create_app
from app.models import ManualWorkoutRequest
from app.store import InMemoryStore, PostgresStore
from whoop_protocol import frame_from_payload


BEARER_HEADERS = {"Authorization": "Bearer super-secret-token"}
TS_HEADERS = {"Tailscale-User-Login": "user@example.com"}
SAME_ORIGIN = {"Sec-Fetch-Site": "same-origin"}


def _make_client(
    tmp_path: Path,
    *,
    allow_ts_header: bool = True,
    allowed_ts_user: str = "user@example.com",
    session_ttl_s: int = 604800,
    session_cookie_secure: bool = True,
    web_dist_dir: Path | None = None,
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
        allow_tailscale_user_header=allow_ts_header,
        allowed_tailscale_user=allowed_ts_user,
        ingest_recompute_debounce_s=0.0,
        session_ttl_s=session_ttl_s,
        session_cookie_secure=session_cookie_secure,
        web_dist_dir=web_dist_dir if web_dist_dir is not None else (tmp_path / "no_web_dist"),
    )
    store = InMemoryStore()
    app = create_app(
        settings=settings,
        store=store,
        run_migrations_on_startup=False,
    )
    return TestClient(app), store


# ── 1. Browser Auth, Signed HMAC Session Cookie, Logout & Selective Anti-CSRF ──


def test_auth_bearer_tailscale_cookie_expired_logout_and_no_cors(tmp_path: Path):
    # Default secure=True cookie attributes check
    client_secure, _ = _make_client(tmp_path, session_cookie_secure=True)
    bad = client_secure.post("/v1/auth/session", json={"token": "wrong-token"})
    assert bad.status_code == 401

    cross = client_secure.post(
        "/v1/auth/session",
        json={"token": "super-secret-token"},
        headers={"Sec-Fetch-Site": "cross-site"},
    )
    assert cross.status_code == 403

    login_sec = client_secure.post(
        "/v1/auth/session",
        json={"token": "super-secret-token"},
        headers=SAME_ORIGIN,
    )
    assert login_sec.status_code == 200
    body = login_sec.json()
    assert body["authenticated"] is True
    assert body["auth_method"] == "cookie"
    assert "super-secret-token" not in login_sec.text
    set_cookie_hdr = login_sec.headers.get("set-cookie", "").lower()
    assert f"{SESSION_COOKIE_NAME}=" in set_cookie_hdr
    assert "httponly" in set_cookie_hdr
    assert "secure" in set_cookie_hdr
    assert "samesite=strict" in set_cookie_hdr
    assert "path=/" in set_cookie_hdr

    # Local HTTP dev override (secure=False) so TestClient HTTP jar sends cookie automatically
    client, _ = _make_client(tmp_path, session_cookie_secure=False)
    r_bearer = client.get("/v1/auth/me", headers=BEARER_HEADERS)
    assert r_bearer.status_code == 200
    assert r_bearer.json() == {"authenticated": True, "auth_method": "bearer", "user": None}

    r_ts = client.get("/v1/auth/me", headers=TS_HEADERS)
    assert r_ts.status_code == 200
    assert r_ts.json() == {
        "authenticated": True,
        "auth_method": "tailscale",
        "user": "user@example.com",
    }

    # Verify CORSMiddleware is disabled
    r_origin = client.get(
        "/v1/auth/me",
        headers={**BEARER_HEADERS, "Origin": "https://evil.example"},
    )
    assert r_origin.status_code == 200
    assert "access-control-allow-origin" not in {k.lower() for k in r_origin.headers}

    # Login via cookie (secure=False in local dev)
    login = client.post("/v1/auth/session", json={"token": "super-secret-token"})
    assert login.status_code == 200
    assert "secure" not in login.headers.get("set-cookie", "").lower()

    r_cookie_me = client.get("/v1/auth/me")
    assert r_cookie_me.status_code == 200
    assert r_cookie_me.json() == {"authenticated": True, "auth_method": "cookie", "user": None}

    # Logout without Sec-Fetch-Site is rejected (403) for browser cookie auth
    assert client.post("/v1/auth/logout").status_code == 403
    # Logout with Sec-Fetch-Site: same-origin succeeds and clears cookie
    r_logout = client.post("/v1/auth/logout", headers=SAME_ORIGIN)
    assert r_logout.status_code == 200
    assert r_logout.json() == {"authenticated": False, "status": "logged_out"}
    assert client.get("/v1/auth/me").status_code == 401

    # Expired cookie (exp <= now) and tampered signature are rejected
    now_ts = int(pytime.time())
    expired_val, _ = create_session_cookie_value("super-secret-token", ttl_s=10, now=now_ts - 20)
    assert verify_session_cookie_value(expired_val, "super-secret-token", now=now_ts) is False
    tampered_val = expired_val[:-4] + "0000"
    assert verify_session_cookie_value(tampered_val, "super-secret-token", now=now_ts - 15) is False

    client.cookies.set(SESSION_COOKIE_NAME, expired_val)
    assert client.get("/v1/auth/me").status_code == 401
    client.cookies.set(SESSION_COOKIE_NAME, "v1.9999999999.deadbeef")
    assert client.get("/v1/auth/me").status_code == 401


def test_selective_anti_csrf_browser_vs_bearer(tmp_path: Path):
    client, _ = _make_client(tmp_path, session_cookie_secure=False)
    profile_payload = {
        "device_id": "DEMO-STRAP-01",
        "effective_from": "2026-12-10",
        "sleep_target_min": 460,
    }
    workout_payload = {
        "workout_id": "wk-csrf-1",
        "device_id": "DEMO-STRAP-01",
        "category": "padel",
        "start_ts": "2026-12-10T18:00:00Z",
        "end_ts": "2026-12-10T19:00:00Z",
        "srpe": 7,
    }

    # 1. Tailscale auth: GET allowed without Sec-Fetch-Site; mutations require same-origin
    assert client.get("/v1/status", headers=TS_HEADERS).status_code == 200
    assert client.post("/v1/profile", json=profile_payload, headers=TS_HEADERS).status_code == 403
    assert (
        client.post(
            "/v1/profile",
            json=profile_payload,
            headers={**TS_HEADERS, "Sec-Fetch-Site": "cross-site"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/v1/profile",
            json=profile_payload,
            headers={**TS_HEADERS, "Sec-Fetch-Site": "Same-Origin"},
        ).status_code
        == 200
    )
    assert client.delete("/v1/workouts/manual/wk-csrf-1", headers=TS_HEADERS).status_code == 403
    assert (
        client.delete(
            "/v1/workouts/manual/wk-csrf-1",
            headers={**TS_HEADERS, **SAME_ORIGIN},
        ).status_code
        == 200
    )

    # 2. Cookie auth: GET allowed without Sec-Fetch-Site; mutations require same-origin
    assert client.post("/v1/auth/session", json={"token": "super-secret-token"}).status_code == 200
    assert client.get("/v1/status").status_code == 200
    assert client.post("/v1/workouts/manual", json=workout_payload).status_code == 403
    assert (
        client.post(
            "/v1/workouts/manual",
            json=workout_payload,
            headers={"Sec-Fetch-Site": "cross-site"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/v1/workouts/manual",
            json=workout_payload,
            headers=SAME_ORIGIN,
        ).status_code
        == 200
    )
    assert client.delete("/v1/workouts/manual/wk-csrf-1").status_code == 403
    assert client.delete("/v1/workouts/manual/wk-csrf-1", headers=SAME_ORIGIN).status_code == 200
    client.cookies.clear()

    # 3. Bearer auth: NEVER requires Sec-Fetch-Site (even if cross-site header is present)
    assert client.post("/v1/workouts/manual", json=workout_payload, headers=BEARER_HEADERS).status_code == 200
    assert (
        client.delete(
            "/v1/workouts/manual/wk-csrf-1",
            headers={**BEARER_HEADERS, "Sec-Fetch-Site": "cross-site"},
        ).status_code
        == 200
    )


# ── 2. Defensive Conditional SPA Static Mount & /v1/* 404 Guarantee ───────────


def test_conditional_spa_static_mount_missing_present_traversal_and_v1_404(tmp_path: Path):
    # Case A: web_dist directory does not exist at all
    client_missing, _ = _make_client(tmp_path, web_dist_dir=tmp_path / "does_not_exist")
    assert client_missing.get("/health").status_code == 200
    r_root_missing = client_missing.get("/")
    assert r_root_missing.status_code == 404
    assert r_root_missing.json()["detail"] == "Not found"
    r_api_missing = client_missing.get("/v1/nonexistent")
    assert r_api_missing.status_code == 404
    assert "detail" in r_api_missing.json()

    # Case B: directory exists but lacks index.html
    empty_dist = tmp_path / "empty_dist"
    empty_dist.mkdir()
    client_empty, _ = _make_client(tmp_path, web_dist_dir=empty_dist)
    assert client_empty.get("/health").status_code == 200
    assert client_empty.get("/").status_code == 404

    # Case C: web_dist populated with index.html + hashed assets + outside secret file
    outside_secret = tmp_path / "secret.txt"
    outside_secret.write_text("TOP_SECRET", encoding="utf-8")

    dist_dir = tmp_path / "web_dist"
    assets_dir = dist_dir / "assets"
    assets_dir.mkdir(parents=True)
    (dist_dir / "index.html").write_text("<!doctype html><html><body>WHOOP SPA</body></html>", encoding="utf-8")
    (assets_dir / "app.abc123.js").write_text("console.log('ok');", encoding="utf-8")
    (dist_dir / "favicon.ico").write_bytes(b"\x00\x00\x01\x00")
    escape_link = dist_dir / "escape.txt"
    escape_link.symlink_to(outside_secret)

    client, _ = _make_client(tmp_path, web_dist_dir=dist_dir)

    # SPA routes return index.html with Cache-Control: no-cache
    for route in ("/", "/sleep", "/workouts", "/heart", "/steps", "/lab", "/export"):
        r = client.get(route)
        assert r.status_code == 200, f"Expected 200 on {route}"
        assert "WHOOP SPA" in r.text
        assert r.headers.get("cache-control") == "no-cache"

    # Hashed asset gets immutable cache header
    r_asset = client.get("/assets/app.abc123.js")
    assert r_asset.status_code == 200
    assert "console.log('ok')" in r_asset.text
    assert r_asset.headers.get("cache-control") == "public, max-age=31536000, immutable"

    # Missing asset returns 404 JSON (never index.html)
    r_missing_asset = client.get("/assets/does-not-exist.js")
    assert r_missing_asset.status_code == 404
    assert r_missing_asset.json() == {"detail": "Not found"}

    # Static root file works
    assert client.get("/favicon.ico").status_code == 200

    # Path traversal and symlink escape are blocked (404 JSON, never leaking secret)
    r_trav = client.get("/%2e%2e/secret.txt")
    assert r_trav.status_code == 404
    assert "TOP_SECRET" not in r_trav.text

    r_sym = client.get("/escape.txt")
    assert r_sym.status_code == 404
    assert "TOP_SECRET" not in r_sym.text

    # Hard guarantee: nonexistent /v1/* ALWAYS returns 404 JSON, NEVER index.html
    for api_path in ("/v1/nonexistent", "/v1", "/v1/metrics/unknown"):
        r_api = client.get(api_path)
        assert r_api.status_code == 404
        assert r_api.headers.get("content-type", "").startswith("application/json")
        assert r_api.json() == {"detail": "Not found"}
        assert "WHOOP SPA" not in r_api.text

    r_api_post = client.post("/v1/nonexistent", headers=BEARER_HEADERS)
    assert r_api_post.status_code == 404
    assert r_api_post.headers.get("content-type", "").startswith("application/json")


# ── 3. New Gate 5 Read/Drill-Down Endpoints ───────────────────────────────────


def test_all_new_gate5_endpoints_require_auth(tmp_path: Path):
    client, _ = _make_client(tmp_path)
    assert client.get("/v1/auth/me").status_code == 401
    assert client.post("/v1/auth/logout").status_code == 401
    assert client.get("/v1/devices").status_code == 401
    assert client.get("/v1/metrics/baselines", params={"device_id": "DEMO-STRAP-01"}).status_code == 401
    assert client.get("/v1/sleep/detail", params={"device_id": "DEMO-STRAP-01", "day": "2026-12-10"}).status_code == 401
    assert client.get("/v1/workouts", params={"device_id": "DEMO-STRAP-01"}).status_code == 401
    assert client.get("/v1/workouts/wk-1/series").status_code == 401
    assert (
        client.get(
            "/v1/workouts/hr-preview",
            params={
                "device_id": "DEMO-STRAP-01",
                "start_ts": "2026-12-10T10:00:00Z",
                "end_ts": "2026-12-10T11:00:00Z",
            },
        ).status_code
        == 401
    )
    assert client.get("/v1/profile/history", params={"device_id": "DEMO-STRAP-01"}).status_code == 401


def test_devices_and_profile_history_endpoints(tmp_path: Path):
    client, store = _make_client(tmp_path)
    frame = frame_from_payload(b"\x01\x02\x03", type_byte=35, seq=1, cmd=14)
    r_ing = client.post(
        "/v1/ingest/raw",
        json={
            "batch_id": "b-dev-1",
            "device_id": "DEMO-STRAP-01",
            "device_clock_ref": 1765380000,
            "wall_clock_ref": "2026-12-10T16:00:00Z",
            "frames_b64": [base64.b64encode(frame).decode("ascii")],
            "firmware_version": "41.16.2.0",
            "mac": "AA:BB:CC:DD:EE:FF",
            "device_name": "WHOOP 4.0",
        },
        headers=BEARER_HEADERS,
    )
    assert r_ing.status_code == 200

    # Add two battery samples & HR samples directly
    t_batt1 = datetime(2026, 12, 10, 16, 0, 0, tzinfo=timezone.utc)
    t_batt2 = datetime(2026, 12, 10, 17, 0, 0, tzinfo=timezone.utc)
    t_hr = datetime(2026, 12, 10, 17, 0, 50, tzinfo=timezone.utc)
    store.battery_samples[("DEMO-STRAP-01", int(t_batt1.timestamp()))] = {
        "ts": t_batt1,
        "soc": 70.0,
        "mv": 3950,
        "charging": False,
    }
    store.battery_samples[("DEMO-STRAP-01", int(t_batt2.timestamp()))] = {
        "ts": t_batt2,
        "soc": 84.5,
        "mv": 4050,
        "charging": True,
    }
    store.hr_samples[("DEMO-STRAP-01", int(t_hr.timestamp()))] = 64.0

    client.post(
        "/v1/workouts/manual",
        json={
            "device_id": "DEMO-STRAP-01",
            "category": "padel",
            "start_ts": "2026-12-10T17:00:00Z",
            "end_ts": "2026-12-10T18:00:00Z",
        },
        headers=BEARER_HEADERS,
    )

    r_devs = client.get("/v1/devices", headers=BEARER_HEADERS)
    assert r_devs.status_code == 200
    devs = r_devs.json()
    assert devs["count"] == 1
    d0 = devs["items"][0]
    assert d0["device_id"] == "DEMO-STRAP-01"
    assert d0["firmware_version"] == "41.16.2.0"
    assert d0["raw_batches_count"] == 1
    assert d0["manual_workouts_count"] == 1
    assert d0["latest_batch_received_at"] is not None
    assert d0["latest_hr_ts"] == "2026-12-10T17:00:50Z"
    assert d0["latest_battery"]["soc"] == pytest.approx(84.5)
    assert d0["latest_battery"]["mv"] == 4050
    assert d0["latest_battery"]["charging"] is True

    # Profile history + notes
    for eff, target, note in [
        ("2026-11-01", 450, "baseline profile"),
        ("2026-12-01", 480, "winter block"),
        ("2026-12-10", 495, "exam week"),
    ]:
        r_p = client.post(
            "/v1/profile",
            json={
                "device_id": "DEMO-STRAP-01",
                "effective_from": eff,
                "sleep_target_min": target,
                "notes": note,
            },
            headers=BEARER_HEADERS,
        )
        assert r_p.status_code == 200
        assert r_p.json()["notes"] == note

    r_latest = client.get("/v1/profile", params={"device_id": "DEMO-STRAP-01"}, headers=BEARER_HEADERS)
    assert r_latest.status_code == 200
    assert r_latest.json()["notes"] == "exam week"

    r_hist = client.get(
        "/v1/profile/history",
        params={"device_id": "DEMO-STRAP-01", "limit": 2},
        headers=BEARER_HEADERS,
    )
    assert r_hist.status_code == 200
    hist = r_hist.json()
    assert hist["count"] == 2
    assert [it["effective_from"] for it in hist["items"]] == ["2026-12-10", "2026-12-01"]
    assert [it["notes"] for it in hist["items"]] == ["exam week", "winter block"]


def test_baselines_and_sleep_detail_endpoints(tmp_path: Path):
    client, store = _make_client(tmp_path)
    fv = FORMULA_VERSION

    # Populate derived_baselines across 3 days x 2 metrics
    for idx, d in enumerate([date(2026, 12, 8), date(2026, 12, 9), date(2026, 12, 10)]):
        store.derived_baselines[("DEMO-STRAP-01", d, "ln_rmssd", fv)] = {
            "ewma_mean": 4.1 + idx * 0.05,
            "mad_sigma": 0.12,
            "valid_nights": 10 + idx,
            "days_since_last": 1,
            "confidence": "low",
            "stale": False,
        }
        store.derived_baselines[("DEMO-STRAP-01", d, "rhr", fv)] = {
            "ewma_mean": 52.0 - idx * 0.2,
            "mad_sigma": 1.5,
            "valid_nights": 10 + idx,
            "days_since_last": 1,
            "confidence": "low",
            "stale": False,
        }

    # Validation: end_day < start_day -> 422
    assert (
        client.get(
            "/v1/metrics/baselines",
            params={"device_id": "DEMO-STRAP-01", "start_day": "2026-12-10", "end_day": "2026-12-08"},
            headers=BEARER_HEADERS,
        ).status_code
        == 422
    )

    r_base = client.get(
        "/v1/metrics/baselines",
        params={"device_id": "DEMO-STRAP-01", "limit": 2},
        headers=BEARER_HEADERS,
    )
    assert r_base.status_code == 200
    bdata = r_base.json()
    # 2 most recent days x 2 metrics = 4 items
    assert bdata["count"] == 4
    assert {it["day"] for it in bdata["items"]} == {"2026-12-09", "2026-12-10"}

    # Seed main sleep + nap on biometric_day 2026-12-10 with 30s stages & 1Hz HR
    main_start = datetime(2026, 12, 9, 23, 0, tzinfo=timezone.utc)
    main_end = datetime(2026, 12, 10, 6, 0, tzinfo=timezone.utc)
    main_start_ep = int(main_start.timestamp())
    nap_start = datetime(2026, 12, 10, 14, 0, tzinfo=timezone.utc)
    nap_end = datetime(2026, 12, 10, 14, 30, tzinfo=timezone.utc)
    nap_start_ep = int(nap_start.timestamp())

    store.derived_sleep_sessions[("DEMO-STRAP-01", main_start_ep, fv)] = {
        "device_id": "DEMO-STRAP-01",
        "start_ts": main_start,
        "end_ts": main_end,
        "biometric_day": date(2026, 12, 10),
        "is_nap": False,
        "spt_min": 420.0,
        "tst_min": 400.0,
        "waso_min": 20.0,
        "efficiency": 95.2,
        "unknown_min": 0.0,
        "coverage_pct": 100.0,
        "rr_coverage_pct": 91.0,
        "resting_hr": 51.0,
        "avg_hrv": 68.0,
        "stages": [
            {"ts": main_start_ep, "stage": "light"},
            {"ts": main_start_ep + 30, "stage": "deep"},
            {"ts": main_start_ep + 60, "stage": "rem"},
        ],
        "metadata": {"deep_min": 90.0, "rem_min": 100.0, "light_min": 210.0, "disturbances": 1},
    }
    store.derived_sleep_sessions[("DEMO-STRAP-01", nap_start_ep, fv)] = {
        "device_id": "DEMO-STRAP-01",
        "start_ts": nap_start,
        "end_ts": nap_end,
        "biometric_day": date(2026, 12, 10),
        "is_nap": True,
        "spt_min": 30.0,
        "tst_min": 28.0,
        "waso_min": 2.0,
        "efficiency": 93.3,
        "unknown_min": 0.0,
        "coverage_pct": 100.0,
        "rr_coverage_pct": None,
        "resting_hr": None,
        "avg_hrv": None,
        "stages": [{"ts": nap_start_ep, "stage": "light"}],
        "metadata": {"deep_min": 0.0, "rem_min": 0.0, "light_min": 28.0, "disturbances": 0},
    }

    # Add HR samples in two 1-minute buckets of main sleep + 1 minute of nap
    store.hr_samples[("DEMO-STRAP-01", main_start_ep + 5)] = 50.0
    store.hr_samples[("DEMO-STRAP-01", main_start_ep + 25)] = 54.0
    store.hr_samples[("DEMO-STRAP-01", main_start_ep + 70)] = 48.0
    store.hr_samples[("DEMO-STRAP-01", nap_start_ep + 10)] = 58.0

    # Validation: neither day nor start_ts -> 422
    assert (
        client.get("/v1/sleep/detail", params={"device_id": "DEMO-STRAP-01"}, headers=BEARER_HEADERS).status_code
        == 422
    )
    # Not found -> 404
    assert (
        client.get(
            "/v1/sleep/detail",
            params={"device_id": "DEMO-STRAP-01", "day": "2026-12-01"},
            headers=BEARER_HEADERS,
        ).status_code
        == 404
    )

    # Lookup by day (main sleep + naps when include_naps=True)
    r_day = client.get(
        "/v1/sleep/detail",
        params={"device_id": "DEMO-STRAP-01", "day": "2026-12-10", "include_naps": True},
        headers=BEARER_HEADERS,
    )
    assert r_day.status_code == 200
    s_day = r_day.json()
    assert s_day["is_nap"] is False
    assert len(s_day["stages"]) == 3
    assert s_day["stages"][1] == {"ts": main_start_ep + 30, "stage": "deep"}
    assert len(s_day["hr_series_1m"]) == 2
    assert s_day["hr_series_1m"][0]["avg_bpm"] == pytest.approx(52.0)
    assert s_day["hr_series_1m"][0]["min_bpm"] == pytest.approx(50.0)
    assert s_day["hr_series_1m"][0]["max_bpm"] == pytest.approx(54.0)
    assert len(s_day["naps"]) == 1
    assert s_day["naps"][0]["is_nap"] is True

    # Lookup by exact PK start_ts (selecting the nap directly)
    r_nap = client.get(
        "/v1/sleep/detail",
        params={"device_id": "DEMO-STRAP-01", "start_ts": nap_start.isoformat()},
        headers=BEARER_HEADERS,
    )
    assert r_nap.status_code == 200
    s_nap = r_nap.json()
    assert s_nap["is_nap"] is True
    assert len(s_nap["stages"]) == 1
    assert len(s_nap["hr_series_1m"]) == 1
    assert s_nap["hr_series_1m"][0]["avg_bpm"] == pytest.approx(58.0)


def test_workouts_list_series_and_hr_preview_endpoints(tmp_path: Path):
    client, store = _make_client(tmp_path)

    # Seed 1Hz HR for a 30-min workout (10:00..10:30) + 180s recovery
    w_start = datetime(2026, 12, 10, 10, 0, tzinfo=timezone.utc)
    w_end = w_start + timedelta(minutes=30)
    w_start_ep = int(w_start.timestamp())
    w_end_ep = int(w_end.timestamp())
    for t in range(w_start_ep, w_end_ep + 1):
        store.hr_samples[("DEMO-STRAP-01", t)] = 150.0 if t < w_end_ep - 60 else 175.0
    for t in range(w_end_ep + 1, w_end_ep + 181):
        store.hr_samples[("DEMO-STRAP-01", t)] = 135.0

    # 1. HR preview validation & metrics
    assert (
        client.get(
            "/v1/workouts/hr-preview",
            params={
                "device_id": "DEMO-STRAP-01",
                "start_ts": w_end.isoformat(),
                "end_ts": w_start.isoformat(),
            },
            headers=BEARER_HEADERS,
        ).status_code
        == 422
    )
    assert (
        client.get(
            "/v1/workouts/hr-preview",
            params={
                "device_id": "DEMO-STRAP-01",
                "start_ts": w_start.isoformat(),
                "end_ts": (w_start + timedelta(hours=25)).isoformat(),
            },
            headers=BEARER_HEADERS,
        ).status_code
        == 422
    )

    r_prev = client.get(
        "/v1/workouts/hr-preview",
        params={
            "device_id": "DEMO-STRAP-01",
            "start_ts": w_start.isoformat(),
            "end_ts": w_end.isoformat(),
        },
        headers=BEARER_HEADERS,
    )
    assert r_prev.status_code == 200
    prev = r_prev.json()
    assert prev["has_hr_data"] is True
    assert prev["duration_s"] == 1800
    assert prev["expected_samples"] == 1800
    assert prev["sample_count"] == 1801
    assert prev["coverage_pct"] == pytest.approx(100.0)
    assert prev["peak_hr"] == 175
    assert prev["min_hr"] == 150
    assert prev["avg_hr"] is not None

    r_prev_empty = client.get(
        "/v1/workouts/hr-preview",
        params={
            "device_id": "DEMO-STRAP-01",
            "start_ts": "2026-12-01T10:00:00Z",
            "end_ts": "2026-12-01T10:30:00Z",
        },
        headers=BEARER_HEADERS,
    )
    assert r_prev_empty.status_code == 200
    assert r_prev_empty.json()["has_hr_data"] is False
    assert r_prev_empty.json()["sample_count"] == 0
    assert r_prev_empty.json()["coverage_pct"] == 0.0
    assert r_prev_empty.json()["avg_hr"] is None

    # Create two workouts (strength + padel)
    r1 = client.post(
        "/v1/workouts/manual",
        json={
            "workout_id": "wk-hevy-1",
            "device_id": "DEMO-STRAP-01",
            "category": "strength",
            "start_ts": w_start.isoformat(),
            "end_ts": w_end.isoformat(),
            "srpe": 8,
            "tags": ["hevy", "upper"],
            "recovery_protocol": "passive",
        },
        headers=BEARER_HEADERS,
    )
    assert r1.status_code == 200
    r2 = client.post(
        "/v1/workouts/manual",
        json={
            "workout_id": "wk-padel-2",
            "device_id": "DEMO-STRAP-01",
            "category": "padel",
            "start_ts": "2026-12-11T18:00:00Z",
            "end_ts": "2026-12-11T19:30:00Z",
            "srpe": 7,
            "tags": ["match"],
        },
        headers=BEARER_HEADERS,
    )
    assert r2.status_code == 200

    # 2. GET /v1/workouts ordering & filters
    r_all = client.get("/v1/workouts", params={"device_id": "DEMO-STRAP-01"}, headers=BEARER_HEADERS)
    assert r_all.status_code == 200
    assert [w["workout_id"] for w in r_all.json()["items"]] == ["wk-padel-2", "wk-hevy-1"]

    r_cat = client.get(
        "/v1/workouts",
        params={"device_id": "DEMO-STRAP-01", "category": "strength", "tag": "hevy"},
        headers=BEARER_HEADERS,
    )
    assert r_cat.status_code == 200
    assert [w["workout_id"] for w in r_cat.json()["items"]] == ["wk-hevy-1"]
    assert r_cat.json()["items"][0]["peak_hr"] == 175

    # 3. GET /v1/workouts/{workout_id}/series
    r_ser = client.get(
        "/v1/workouts/wk-hevy-1/series",
        params={"device_id": "DEMO-STRAP-01", "post_window_s": 120},
        headers=BEARER_HEADERS,
    )
    assert r_ser.status_code == 200
    ser = r_ser.json()
    assert ser["workout"]["workout_id"] == "wk-hevy-1"
    assert ser["post_window_s"] == 120
    assert ser["sample_count"] == 1801 + 120
    assert ser["samples"][0]["phase"] == "workout"
    assert ser["samples"][0]["elapsed_s"] == 0
    assert ser["samples"][1800]["phase"] == "workout"
    assert ser["samples"][1801]["phase"] == "recovery"
    assert ser["samples"][-1]["phase"] == "recovery"
    assert ser["samples"][-1]["elapsed_s"] == 1920

    assert client.get("/v1/workouts/missing-wk/series", headers=BEARER_HEADERS).status_code == 404
    assert (
        client.get(
            "/v1/workouts/wk-hevy-1/series",
            params={"device_id": "OTHER"},
            headers=BEARER_HEADERS,
        ).status_code
        == 404
    )


# ── 4. Upgraded POST /v1/workouts/manual (UUID, Midnight, Edit, HRmax) ────────


def test_manual_workout_upgrade_uuid_midnight_edit_and_hrmax_propagation(tmp_path: Path):
    client, store = _make_client(tmp_path)
    tz = timezone(timedelta(hours=1))  # CET (+60 min)

    # Set profile with hrmax_override = 190.0
    client.post(
        "/v1/profile",
        json={
            "device_id": "DEMO-STRAP-01",
            "effective_from": "2026-12-01",
            "hrmax_override": 190.0,
            "sleep_target_min": 450,
        },
        headers=BEARER_HEADERS,
    )

    # Seed 3 clean days (Dec 1, Dec 2, Dec 3) with sleep 01:30..07:30 CET
    # so a workout at 00:30 CET on Dec 2 falls BEFORE Dec 2's sleep -> belongs to Biometric Day Dec 1!
    for d in [date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 3)]:
        sleep_s = int(datetime(d.year, d.month, d.day, 1, 30, tzinfo=tz).timestamp())
        sleep_e = int(datetime(d.year, d.month, d.day, 7, 30, tzinfo=tz).timestamp())
        day_e = int(datetime(d.year, d.month, d.day, 23, 59, tzinfo=tz).timestamp())
        for t in range(sleep_s, sleep_e):
            store.hr_samples[("DEMO-STRAP-01", t)] = 52.0
            store.gravity_samples[("DEMO-STRAP-01", t)] = (0.985, 0.0, 0.174)
        for t in range(sleep_e, day_e):
            store.hr_samples[("DEMO-STRAP-01", t)] = 75.0
            a = 0.8 * math.sin(t / 3.0)
            store.gravity_samples[("DEMO-STRAP-01", t)] = (math.cos(a), 0.0, math.sin(a))
        # Awake midnight-to-sleep window (00:00..01:30)
        mid_s = int(datetime(d.year, d.month, d.day, 0, 0, tzinfo=tz).timestamp())
        for t in range(mid_s, sleep_s):
            store.hr_samples[("DEMO-STRAP-01", t)] = 82.0
            a = 0.8 * math.sin(t / 3.0)
            store.gravity_samples[("DEMO-STRAP-01", t)] = (math.cos(a), 0.0, math.sin(a))

    # Peak 1 on Dec 1 (14:00..14:20): robust peak 198 bpm (single peak -> HRmax stays 190)
    w1_s = datetime(2026, 12, 1, 14, 0, tzinfo=tz)
    w1_e = datetime(2026, 12, 1, 14, 20, tzinfo=tz)
    for t in range(int(w1_s.timestamp()), int(w1_e.timestamp()) + 1):
        store.hr_samples[("DEMO-STRAP-01", t)] = 198.0 if t >= int(w1_e.timestamp()) - 60 else 160.0

    r_w1 = client.post(
        "/v1/workouts/manual",
        json={
            "workout_id": "wk-peak-1",
            "device_id": "DEMO-STRAP-01",
            "category": "hiit",
            "start_ts": w1_s.isoformat(),
            "end_ts": w1_e.isoformat(),
            "srpe": 9,
            "tz_offset_min": 60,
        },
        headers=BEARER_HEADERS,
    )
    assert r_w1.status_code == 200

    # Recompute full range Dec 1..Dec 3 -> all 3 days initially at HRmax = 190.0
    r_rec = client.post(
        "/v1/recompute",
        json={"device_id": "DEMO-STRAP-01", "start_day": "2026-12-01", "end_day": "2026-12-03", "tz_offset_min": 60},
        headers=BEARER_HEADERS,
    )
    assert r_rec.status_code == 200
    dec3_before = client.get(
        "/v1/metrics/daily",
        params={"device_id": "DEMO-STRAP-01", "start_day": "2026-12-03", "end_day": "2026-12-03"},
        headers=BEARER_HEADERS,
    ).json()["items"][0]
    assert dec3_before["metadata"]["hrmax_used"] == pytest.approx(190.0)

    # 1. Midnight/pre-sleep retroactive workout WITHOUT workout_id (Dec 2 00:30..01:00 CET)
    # Must generate UUID, recompute [Dec 1, Dec 2], and attach to Biometric Day Dec 1!
    mid_wk_s = datetime(2026, 12, 2, 0, 30, tzinfo=tz)
    mid_wk_e = datetime(2026, 12, 2, 1, 0, tzinfo=tz)
    for t in range(int(mid_wk_s.timestamp()), int(mid_wk_e.timestamp()) + 1):
        store.hr_samples[("DEMO-STRAP-01", t)] = 140.0

    r_mid = client.post(
        "/v1/workouts/manual",
        json={
            "device_id": "DEMO-STRAP-01",
            "category": "strength",
            "start_ts": mid_wk_s.isoformat(),
            "end_ts": mid_wk_e.isoformat(),
            "srpe": 7,
            "tz_offset_min": 60,
        },
        headers=BEARER_HEADERS,
    )
    assert r_mid.status_code == 200
    mid_body = r_mid.json()
    generated_id = mid_body["workout_id"]
    assert str(uuid.UUID(generated_id)) == generated_id
    assert mid_body["status"] == "upserted"
    assert mid_body["recomputed_start_day"] == "2026-12-01"
    assert mid_body["recomputed_end_day"] == "2026-12-02"
    assert mid_body["metrics"] is not None
    assert mid_body["metrics"]["avg_hr"] == pytest.approx(140.0, abs=1.0)
    assert mid_body["metrics"]["srpe_load"] == pytest.approx(210.0)

    # Confirm midnight workout is attached to Biometric Day Dec 1
    dec1 = client.get(
        "/v1/metrics/daily",
        params={"device_id": "DEMO-STRAP-01", "start_day": "2026-12-01", "end_day": "2026-12-01"},
        headers=BEARER_HEADERS,
    ).json()["items"][0]
    assert generated_id in [w["workout_id"] for w in dec1["workouts"]]

    # 2. Edit the generated workout moving its date from Dec 2 -> Dec 3 (11:00..11:30 CET)
    moved_s = datetime(2026, 12, 3, 11, 0, tzinfo=tz)
    moved_e = datetime(2026, 12, 3, 11, 30, tzinfo=tz)
    r_edit = client.post(
        "/v1/workouts/manual",
        json={
            "workout_id": generated_id,
            "device_id": "DEMO-STRAP-01",
            "category": "strength",
            "start_ts": moved_s.isoformat(),
            "end_ts": moved_e.isoformat(),
            "srpe": 6,
            "tz_offset_min": 60,
        },
        headers=BEARER_HEADERS,
    )
    assert r_edit.status_code == 200
    edit_body = r_edit.json()
    assert edit_body["workout_id"] == generated_id
    assert edit_body["recomputed_start_day"] == "2026-12-01"
    assert edit_body["recomputed_end_day"] == "2026-12-03"
    # Dec 1 no longer has the moved workout; Dec 3 now has it
    dec1_after = client.get(
        "/v1/metrics/daily",
        params={"device_id": "DEMO-STRAP-01", "start_day": "2026-12-01", "end_day": "2026-12-01"},
        headers=BEARER_HEADERS,
    ).json()["items"][0]
    assert generated_id not in [w["workout_id"] for w in dec1_after["workouts"]]
    dec3_moved = client.get(
        "/v1/metrics/daily",
        params={"device_id": "DEMO-STRAP-01", "start_day": "2026-12-03", "end_day": "2026-12-03"},
        headers=BEARER_HEADERS,
    ).json()["items"][0]
    assert generated_id in [w["workout_id"] for w in dec3_moved["workouts"]]

    # 3. Retroactive high-peak workout on Dec 2 raises HRmax 190 -> 196 and MUST propagate to Dec 3!
    w2_s = datetime(2026, 12, 2, 14, 0, tzinfo=tz)
    w2_e = datetime(2026, 12, 2, 14, 20, tzinfo=tz)
    for t in range(int(w2_s.timestamp()), int(w2_e.timestamp()) + 1):
        store.hr_samples[("DEMO-STRAP-01", t)] = 196.0 if t >= int(w2_e.timestamp()) - 60 else 160.0

    r_w2 = client.post(
        "/v1/workouts/manual",
        json={
            "device_id": "DEMO-STRAP-01",
            "category": "hiit",
            "start_ts": w2_s.isoformat(),
            "end_ts": w2_e.isoformat(),
            "srpe": 9,
            "tz_offset_min": 60,
        },
        headers=BEARER_HEADERS,
    )
    assert r_w2.status_code == 200
    w2_body = r_w2.json()
    assert w2_body["recomputed_start_day"] == "2026-12-01"
    assert w2_body["recomputed_end_day"] == "2026-12-03"  # Extended forward due to HRmax jump!
    assert w2_body["metrics"]["hrmax_used"] == pytest.approx(196.0)

    dec3_after_hrmax = client.get(
        "/v1/metrics/daily",
        params={"device_id": "DEMO-STRAP-01", "start_day": "2026-12-03", "end_day": "2026-12-03"},
        headers=BEARER_HEADERS,
    ).json()["items"][0]
    assert dec3_after_hrmax["metadata"]["hrmax_used"] == pytest.approx(196.0)


# ── 5. PostgresStore SQL Contract Tests for Gate 5 Methods ────────────────────


def test_postgres_store_gate5_sql_methods():
    executed_sql: list[str] = []
    t0 = datetime(2026, 12, 10, 10, 0, tzinfo=timezone.utc)
    t1 = datetime(2026, 12, 10, 10, 30, tzinfo=timezone.utc)
    t_rec = datetime(2026, 12, 10, 10, 31, tzinfo=timezone.utc)

    wk_row = (
        "wk-pg-1", "padel", t0, t1, 7, "passive", 1800, 60, ["match"], "good",
        152.0, 178, 176.0, 75.0, 11.2, 210.0, 75.0, 32.0, 50.0, 180, {"z3": 50.0}, 190.0,
        420.0,
    )
    sleep_row = (
        t0, t1, date(2026, 12, 10), False, 420.0, 400.0, 20.0, 95.2,
        0.0, 100.0, 92.0, 51.0, 68.0,
        {"deep_min": 90.0, "rem_min": 100.0, "light_min": 210.0, "disturbances": 1},
        [{"ts": int(t0.timestamp()), "stage": "deep"}],
    )

    class _FakeCursor:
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

            if "FROM devices d LEFT JOIN LATERAL" in norm:
                self._rows = [
                    ("DEMO-STRAP-01", "AA:BB", "WHOOP 4.0", "41.16.2.0", t0, t1, t1, 88.0, 4050, False, t1, 4, t1, 2)
                ]
            elif "FROM derived_baselines b JOIN recent_days" in norm:
                self._rows = [(date(2026, 12, 10), "ln_rmssd", 4.1, 0.12, 14, 1, "trusted", False, FORMULA_VERSION)]
            elif "FROM derived_sleep_sessions WHERE device_id = %s AND biometric_day = %s" in norm:
                self._rows = [sleep_row]
            elif "SELECT date_trunc('minute', ts) AS bucket_ts" in norm:
                self._rows = [(t0, 52.0, 50, 54)]
            elif "SELECT COUNT(*)::int, AVG(bpm)::double precision" in norm:
                self._one = (1800, 152.5, 178, 120)
            elif "mw.device_id FROM manual_workouts mw" in norm:
                self._one = wk_row + ("DEMO-STRAP-01",)
            elif "SELECT ts, bpm FROM hr_samples" in norm:
                self._rows = [(t0, 150), (t_rec, 125)]
            elif "FROM manual_workouts mw LEFT JOIN derived_workout_metrics" in norm:
                self._one = wk_row
                self._rows = [wk_row]
            elif "SELECT device_id, start_ts, end_ts, tz_offset_min FROM manual_workouts" in norm:
                self._one = ("DEMO-STRAP-01", t0, t1, 60)
            elif "MAX(day) AS latest_day" in norm:
                self._one = (date(2026, 12, 10), 190.0, 190.0)
            elif "FROM user_profile_history WHERE device_id = %s ORDER BY effective_from DESC" in norm:
                self._rows = [
                    ("DEMO-STRAP-01", t0, date(1990, 1, 15), "male", 175.0, 70.0, 465, 190.0, "spring note")
                ]

        def fetchone(self):
            return self._one

        def fetchall(self):
            return list(self._rows)

    class _FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def cursor(self):
            return _FakeCursor()

        def commit(self):
            pass

    pg = PostgresStore({"host": "localhost"})
    pg._connect = lambda: _FakeConn()  # type: ignore[method-assign]

    devs = pg.list_devices()
    assert devs.count == 1 and devs.items[0].latest_battery is not None and devs.items[0].latest_battery.soc == 88.0

    bases = pg.get_baselines("DEMO-STRAP-01", start_day=date(2026, 12, 1), end_day=date(2026, 12, 10))
    assert bases.count == 1 and bases.items[0].confidence == "trusted"

    sdet = pg.get_sleep_detail("DEMO-STRAP-01", day=date(2026, 12, 10), include_naps=True)
    assert sdet is not None and len(sdet.stages) == 1 and len(sdet.hr_series_1m) == 1

    wks = pg.list_workouts("DEMO-STRAP-01", category="padel", tag="match")
    assert wks.count == 1 and wks.items[0].workout_id == "wk-pg-1"

    ser = pg.get_workout_series("wk-pg-1", device_id="DEMO-STRAP-01", post_window_s=180)
    assert ser is not None and [s.phase for s in ser.samples] == ["workout", "recovery"]

    prev = pg.get_workout_hr_preview("DEMO-STRAP-01", t0, t1)
    assert prev.has_hr_data is True and prev.coverage_pct == pytest.approx(100.0)

    phist = pg.get_user_profile_history("DEMO-STRAP-01", limit=10)
    assert phist.count == 1 and phist.items[0].notes == "spring note"

    meta = pg.get_manual_workout_meta("wk-pg-1")
    assert meta is not None and meta["device_id"] == "DEMO-STRAP-01"

    summ = pg.get_workout_summary("wk-pg-1")
    assert summ is not None and summ.trimp == 75.0

    hstate = pg.get_device_hrmax_state("DEMO-STRAP-01", date(2026, 12, 10))
    assert hstate["latest_computed_day"] == date(2026, 12, 10)
    assert hstate["max_hrmax_upto_day"] == 190.0


def test_sleep_detail_nap_only_coherence_inmemory_and_postgres(tmp_path: Path):
    """On a nap-only day (no main sleep):
    - `day=` query MUST return 404 / None (NEVER silently promote `day_rows[0]`!).
    - `start_ts=` query MUST still return 200 with `is_nap=True`.
    Tested on both InMemoryStore (API) and PostgresStore mock.
    """
    client, store = _make_client(tmp_path)
    fv = FORMULA_VERSION
    nap_day = date(2026, 12, 11)
    nap_start = datetime(2026, 12, 11, 14, 0, tzinfo=timezone.utc)
    nap_end = datetime(2026, 12, 11, 14, 35, tzinfo=timezone.utc)
    nap_start_ep = int(nap_start.timestamp())

    store.derived_sleep_sessions[("DEMO-STRAP-01", nap_start_ep, fv)] = {
        "device_id": "DEMO-STRAP-01",
        "start_ts": nap_start,
        "end_ts": nap_end,
        "biometric_day": nap_day,
        "is_nap": True,
        "spt_min": 35.0,
        "tst_min": 32.0,
        "waso_min": 3.0,
        "efficiency": 91.4,
        "unknown_min": 0.0,
        "coverage_pct": 100.0,
        "rr_coverage_pct": None,
        "resting_hr": None,
        "avg_hrv": None,
        "stages": [{"ts": nap_start_ep, "stage": "light"}],
        "metadata": {"deep_min": 0.0, "rem_min": 0.0, "light_min": 32.0, "disturbances": 0},
    }
    store.hr_samples[("DEMO-STRAP-01", nap_start_ep + 10)] = 57.0

    # 1. InMemoryStore via API: day= on nap-only day -> 404 (not promoted!)
    r_day = client.get(
        "/v1/sleep/detail",
        params={"device_id": "DEMO-STRAP-01", "day": nap_day.isoformat(), "include_naps": True},
        headers=BEARER_HEADERS,
    )
    assert r_day.status_code == 404

    # InMemoryStore via API: explicit start_ts= -> 200 with is_nap=True
    r_ts = client.get(
        "/v1/sleep/detail",
        params={"device_id": "DEMO-STRAP-01", "start_ts": nap_start.isoformat()},
        headers=BEARER_HEADERS,
    )
    assert r_ts.status_code == 200
    body = r_ts.json()
    assert body["is_nap"] is True
    assert body["biometric_day"] == nap_day.isoformat()
    assert len(body["stages"]) == 1

    # 2. PostgresStore mock: nap-only day returns None for day=, valid detail for start_ts=
    nap_row = (
        nap_start, nap_end, nap_day, True, 35.0, 32.0, 3.0, 91.4,
        0.0, 100.0, None, None, None,
        {"deep_min": 0.0, "rem_min": 0.0, "light_min": 32.0, "disturbances": 0},
        [{"ts": nap_start_ep, "stage": "light"}],
    )

    class _NapOnlyCursor:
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
            if "FROM derived_sleep_sessions WHERE device_id = %s AND start_ts = %s" in norm:
                self._one = nap_row
            elif "FROM derived_sleep_sessions WHERE device_id = %s AND biometric_day = %s" in norm:
                self._rows = [nap_row]
            elif "SELECT date_trunc('minute', ts) AS bucket_ts" in norm:
                self._rows = [(nap_start, 57.0, 56, 58)]

        def fetchone(self):
            return self._one

        def fetchall(self):
            return list(self._rows)

    class _NapOnlyConn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def cursor(self):
            return _NapOnlyCursor()

    pg = PostgresStore({"host": "localhost"})
    pg._connect = lambda: _NapOnlyConn()  # type: ignore[method-assign]

    assert pg.get_sleep_detail("DEMO-STRAP-01", day=nap_day, include_naps=True) is None
    pg_nap = pg.get_sleep_detail("DEMO-STRAP-01", start_ts=nap_start)
    assert pg_nap is not None
    assert pg_nap.is_nap is True
    assert pg_nap.biometric_day == nap_day
    assert len(pg_nap.hr_series_1m) == 1
