"""Tests for FastAPI auth, idempotent raw ingest, and manual workout endpoints."""
import base64
from pathlib import Path
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.store import InMemoryStore
from whoop_protocol import frame_from_payload


def _make_client(
    tmp_path: Path,
    allow_ts_header: bool = False,
    allowed_ts_user: str = "user@example.com",
) -> tuple[TestClient, InMemoryStore]:
    settings = Settings(
        db_host="whoop-db",
        db_port=5432,
        db_name="whoop",
        db_user="whoop",
        db_password="p@ss:w/rd?#%",
        api_token="super-secret-token",
        raw_root=tmp_path / "raw",
        migrations_dir=tmp_path / "migrations",
        allow_tailscale_user_header=allow_ts_header,
        allowed_tailscale_user=allowed_ts_user,
    )
    store = InMemoryStore()
    app = create_app(
        settings=settings,
        store=store,
        run_migrations_on_startup=False,
    )
    return TestClient(app), store


def test_db_connect_kwargs_preserves_special_password_chars(tmp_path: Path):
    settings = Settings(
        db_host="whoop-db",
        db_port=5432,
        db_name="whoop",
        db_user="whoop",
        db_password="p@ss:w/rd?#%",
        api_token="tok",
        raw_root=tmp_path,
        migrations_dir=tmp_path,
    )
    kwargs = settings.db_connect_kwargs()
    assert kwargs == {
        "host": "whoop-db",
        "port": 5432,
        "dbname": "whoop",
        "user": "whoop",
        "password": "p@ss:w/rd?#%",
    }


def test_health_open_and_api_requires_auth(tmp_path: Path):
    client, _ = _make_client(tmp_path)

    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "db": True}

    assert client.get("/v1/status").status_code == 401
    assert (
        client.get("/v1/status", headers={"Authorization": "Bearer wrong"}).status_code
        == 401
    )

    ok = client.get("/v1/status", headers={"Authorization": "Bearer super-secret-token"})
    assert ok.status_code == 200
    assert ok.json()["raw_batches"] == 0


def test_tailscale_identity_header_auth_for_web_ui(tmp_path: Path):
    client, _ = _make_client(tmp_path, allow_ts_header=True)
    ok = client.get("/v1/status", headers={"Tailscale-User-Login": "user@example.com"})
    assert ok.status_code == 200

    bad = client.get("/v1/status", headers={"Tailscale-User-Login": "other@example.com"})
    assert bad.status_code == 401

    # Must fail closed when allowed_tailscale_user is empty or whitespace
    empty_client, _ = _make_client(tmp_path, allow_ts_header=True, allowed_ts_user="   ")
    assert (
        empty_client.get(
            "/v1/status", headers={"Tailscale-User-Login": "user@example.com"}
        ).status_code
        == 401
    )


def test_ingest_raw_is_idempotent_and_rejects_mutations(tmp_path: Path):
    client, _ = _make_client(tmp_path)
    headers = {"Authorization": "Bearer super-secret-token"}

    frame = frame_from_payload(b"\x01\x02\x03", type_byte=35, seq=1, cmd=14)
    body = {
        "batch_id": "hist-DEMO-STRAP-01-0001",
        "device_id": "DEMO-STRAP-01",
        "device_clock_ref": 1765380000,
        "wall_clock_ref": "2026-12-10T16:00:00Z",
        "frames_b64": [base64.b64encode(frame).decode("ascii")],
    }

    r1 = client.post("/v1/ingest/raw", json=body, headers=headers)
    assert r1.status_code == 200
    assert r1.json()["duplicate"] is False
    assert r1.json()["packet_count"] == 1

    # Exact retry → idempotent duplicate=True
    r2 = client.post("/v1/ingest/raw", json=body, headers=headers)
    assert r2.status_code == 200
    assert r2.json()["duplicate"] is True
    assert r2.json()["sha256"] == r1.json()["sha256"]

    # Mutated payload with same batch_id → 409 Conflict
    mutated_body = {
        **body,
        "frames_b64": [base64.b64encode(b"different").decode("ascii")],
    }
    r3 = client.post("/v1/ingest/raw", json=mutated_body, headers=headers)
    assert r3.status_code == 409


def test_manual_workout_upsert_and_validation(tmp_path: Path):
    client, _ = _make_client(tmp_path)
    headers = {"Authorization": "Bearer super-secret-token"}

    valid = {
        "workout_id": "wk-2026-12-10-01",
        "device_id": "DEMO-STRAP-01",
        "category": "running",
        "start_ts": "2026-12-10T17:00:00Z",
        "end_ts": "2026-12-10T17:45:00Z",
        "srpe": 7,
        "tags": ["zone2", "outdoor"],
        "notes": "Felt steady",
        "hrmax_used": 190.0,
    }
    r = client.post("/v1/workouts/manual", json=valid, headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body["workout_id"] == "wk-2026-12-10-01"
    assert body["status"] == "upserted"
    assert body["recomputed_start_day"] == "2026-12-09"
    assert body["recomputed_end_day"] == "2026-12-10"
    assert body["metrics"]["workout_id"] == "wk-2026-12-10-01"
    assert body["metrics"]["srpe_load"] == 7 * 45.0

    # Invalid window (end <= start) must return 422
    invalid = {**valid, "end_ts": "2026-12-10T16:59:00Z"}
    assert client.post("/v1/workouts/manual", json=invalid, headers=headers).status_code == 422

    # Excessive workout duration (> 48h) must return 422
    too_long = {**valid, "end_ts": "2026-12-13T17:00:00Z"}
    assert client.post("/v1/workouts/manual", json=too_long, headers=headers).status_code == 422


def test_security_hardening_auth_headers_bounds_and_docs_disabled(tmp_path: Path):
    client, _ = _make_client(tmp_path)
    headers = {"Authorization": "Bearer super-secret-token"}

    # 1. OpenAPI / Swagger endpoints are disabled by default
    assert client.get("/docs").status_code == 404
    assert client.get("/redoc").status_code == 404
    assert client.get("/openapi.json").status_code == 404

    # 2. HTTP security headers present on API responses
    h = client.get("/health")
    assert h.headers.get("X-Content-Type-Options") == "nosniff"
    assert h.headers.get("X-Frame-Options") == "DENY"
    assert h.headers.get("Referrer-Policy") == "no-referrer"
    assert "default-src 'self'" in (h.headers.get("Content-Security-Policy") or "")

    # 3. Non-ASCII UTF-8 token returns 401 (never TypeError 500)
    non_ascii = client.post("/v1/auth/session", json={"token": "tòken-utf8-€"})
    assert non_ascii.status_code == 401

    # 4. Recompute date span > 366 days rejected with 422
    wide_recompute = client.post(
        "/v1/recompute",
        json={
            "device_id": "DEMO-STRAP-01",
            "start_day": "2020-01-01",
            "end_day": "2026-12-25",
        },
        headers=headers,
    )
    assert wide_recompute.status_code == 422

    # 5. Auth session login rate limiting kicks in with 429 after repeated failures
    rl_settings = Settings(
        db_host="whoop-db",
        db_port=5432,
        db_name="whoop",
        db_user="whoop",
        db_password="pw",
        api_token="super-secret-token",
        raw_root=tmp_path / "raw2",
        migrations_dir=tmp_path / "migrations",
        auth_login_rate_limit_max_failures=3,
        auth_login_rate_limit_window_s=60,
    )
    rl_client = TestClient(
        create_app(settings=rl_settings, store=InMemoryStore(), run_migrations_on_startup=False)
    )
    for _ in range(3):
        assert rl_client.post("/v1/auth/session", json={"token": "bad"}).status_code == 401
    assert rl_client.post("/v1/auth/session", json={"token": "bad"}).status_code == 429
