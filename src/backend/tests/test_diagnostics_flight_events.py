"""Tests for POST /v1/ingest/diagnostics, flight events retention, and migration 004."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import gzip
import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.migrations import discover_migrations
from app.models import DiagnosticsIngestRequest
from app.store import InMemoryStore, PostgresStore


AUTH_HEADERS = {"Authorization": "Bearer super-secret-token"}


def _make_client(
    tmp_path: Path,
    *,
    debounce_s: float = 1.0,
) -> tuple[TestClient, InMemoryStore, Any]:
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
    return TestClient(app), store, app


def _event(
    client_event_id: int,
    *,
    ts: float | int | str | None = None,
    session_id: str = "sess-1",
    ring: str = "outbox",
    level: str = "info",
    event: str = "enqueue",
) -> dict[str, Any]:
    if ts is None:
        ts = datetime.now(timezone.utc).timestamp() + client_event_id
    return {
        "session_id": session_id,
        "client_event_id": client_event_id,
        "ts": ts,
        "ring": ring,
        "level": level,
        "event": event,
        "detail": "sample detail",
        "state_json": {"pending": client_event_id},
    }


def test_diagnostics_ingest_json_gzip_idempotent_and_isolated(tmp_path: Path):
    client, store, app = _make_client(tmp_path)
    recompute_calls: list[dict[str, Any]] = []

    def spy_recompute(*args, **kwargs):
        recompute_calls.append({"args": args, "kwargs": kwargs})
        raise AssertionError("diagnostics must never trigger recompute")

    store.recompute_device_metrics = spy_recompute  # type: ignore[method-assign]

    with client:
        # Unauthenticated -> 401
        assert (
            client.post(
                "/v1/ingest/diagnostics",
                json={"device_id": "dev-1", "events": []},
            ).status_code
            == 401
        )

        payload = {
            "device_id": "dev-1",
            "events": [
                _event(1),
                _event(
                    2,
                    ts=datetime.now(timezone.utc).isoformat(),
                    ring="ble",
                    level="warn",
                ),
            ],
        }
        resp = client.post("/v1/ingest/diagnostics", json=payload, headers=AUTH_HEADERS)
        assert resp.status_code == 200
        assert resp.json() == {"accepted": 2, "duplicates": 0, "pruned": 0}
        assert len(store.flight_events) == 2
        assert all(row["ts"].tzinfo is not None for row in store.flight_events.values())

        # Idempotent resend of same (device_id, session_id, client_event_id)
        resp2 = client.post("/v1/ingest/diagnostics", json=payload, headers=AUTH_HEADERS)
        assert resp2.status_code == 200
        assert resp2.json() == {"accepted": 0, "duplicates": 2, "pruned": 0}
        assert len(store.flight_events) == 2

        # Gzip-compressed request
        gz_payload = {"device_id": "dev-1", "events": [_event(3)]}
        gz_bytes = gzip.compress(json.dumps(gz_payload).encode("utf-8"))
        gz_headers = {
            **AUTH_HEADERS,
            "Content-Type": "application/json",
            "Content-Encoding": "gzip",
        }
        resp3 = client.post(
            "/v1/ingest/diagnostics", content=gz_bytes, headers=gz_headers
        )
        assert resp3.status_code == 200
        assert resp3.json() == {"accepted": 1, "duplicates": 0, "pruned": 0}
        assert len(store.flight_events) == 3

        # Invalid gzip and invalid payload validation
        bad_gz = client.post(
            "/v1/ingest/diagnostics",
            content=b"not-a-gzip-stream",
            headers=gz_headers,
        )
        assert bad_gz.status_code == 400
        too_many = {
            "device_id": "dev-1",
            "events": [_event(i, session_id="sess-big") for i in range(501)],
        }
        assert (
            client.post(
                "/v1/ingest/diagnostics", json=too_many, headers=AUTH_HEADERS
            ).status_code
            == 422
        )

        # No raw ingest side effects, no recompute scheduling, no devices change
        assert store.raw_batches == {}
        assert store.hr_samples == {}
        assert store.devices == {}
        assert app.state.pending_recomputes == {}
        assert recompute_calls == []
        devices = client.get("/v1/devices", headers=AUTH_HEADERS)
        assert devices.status_code == 200
        assert devices.json() == {"count": 0, "items": []}


def test_diagnostics_retention_default_30_days_prunes_old_events(tmp_path: Path):
    client, store, _app = _make_client(tmp_path)
    now = datetime.now(timezone.utc)
    old_ts = (now - timedelta(days=45)).timestamp()
    recent_ts = (now - timedelta(days=2)).timestamp()

    with client:
        payload = {
            "device_id": "dev-retention",
            "events": [
                _event(10, ts=old_ts, session_id="old"),
                _event(11, ts=recent_ts, session_id="recent"),
            ],
        }
        resp = client.post("/v1/ingest/diagnostics", json=payload, headers=AUTH_HEADERS)
        assert resp.status_code == 200
        assert resp.json() == {"accepted": 2, "duplicates": 0, "pruned": 1}

        keys = set(store.flight_events.keys())
        assert keys == {("dev-retention", "recent", 11)}

        # A subsequent recent-only ingest preserves fresh data
        payload2 = {
            "device_id": "dev-retention",
            "events": [_event(12, ts=recent_ts + 10, session_id="recent")],
        }
        resp2 = client.post("/v1/ingest/diagnostics", json=payload2, headers=AUTH_HEADERS)
        assert resp2.json() == {"accepted": 1, "duplicates": 0, "pruned": 0}
        assert len(store.flight_events) == 2

    # Store-level retention_days override
    req = DiagnosticsIngestRequest.model_validate(
        {
            "device_id": "dev-retention-2",
            "events": [_event(1, ts=(now - timedelta(days=6)).timestamp())],
        }
    )
    result = store.ingest_flight_events(req, retention_days=5)
    assert result.accepted == 1
    assert result.pruned == 1
    assert ("dev-retention-2", "sess-1", 1) not in store.flight_events
    assert ("dev-retention", "recent", 11) in store.flight_events


def test_migration_004_client_flight_events_contract(tmp_path: Path):
    migrations_dir = Path(__file__).resolve().parents[1] / "migrations"
    discovered = discover_migrations(migrations_dir)
    versions = [m.version for m in discovered]
    assert "004_client_flight_events" in versions

    sql = (migrations_dir / "004_client_flight_events.sql").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS client_flight_events" in sql
    assert "id              BIGSERIAL PRIMARY KEY" in sql
    assert "device_id       TEXT NOT NULL" in sql
    assert "session_id      TEXT NOT NULL" in sql
    assert "client_event_id BIGINT NOT NULL" in sql
    assert "UNIQUE (device_id, session_id, client_event_id)" in sql
    assert "idx_client_flight_events_device_ts" in sql
    assert "ON client_flight_events (device_id, ts DESC)" in sql
    assert "idx_client_flight_events_ts" in sql
    assert "ON client_flight_events (ts)" in sql


def test_postgres_ingest_flight_events_upsert_and_prune_sql():
    executed: list[tuple[str, Any]] = []
    rowcounts = [1, 0, 7]

    class FakeCursor:
        rowcount = 1

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql: str, params=None):
            normalized = " ".join(sql.split())
            executed.append((normalized, params))
            self.rowcount = rowcounts.pop(0) if rowcounts else 1

    class FakeConn:
        committed = False

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def cursor(self):
            return FakeCursor()

        def commit(self):
            self.committed = True

    pg = PostgresStore({"host": "localhost"})
    fake_conn = FakeConn()

    @contextmanager
    def fake_connect():
        yield fake_conn

    pg._connect = fake_connect  # type: ignore[method-assign]

    req = DiagnosticsIngestRequest.model_validate(
        {
            "device_id": "dev-pg",
            "events": [_event(1), _event(2)],
        }
    )
    result = pg.ingest_flight_events(req)
    assert result.accepted == 1
    assert result.duplicates == 1
    assert result.pruned == 7
    assert fake_conn.committed is True
    assert len(executed) == 3
    assert "ON CONFLICT (device_id, session_id, client_event_id) DO NOTHING" in executed[0][0]
    assert "make_interval(days => %s)" in executed[-1][0]
    assert executed[-1][1] == (30,)
    assert not any("raw_batches" in sql for sql, _ in executed)
    assert not any("hr_samples" in sql for sql, _ in executed)
