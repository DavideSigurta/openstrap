"""Tests for Wave B Block B2 Slice B2.2 (Fast Sync Performance Package):
- POST /v1/ingest/raw-bulk (happy path, idempotent duplicates, gzip, zip-bomb 413, bad gzip 400, poison-pill isolation)
- PostgresStore ConnectionPool lifecycle & SET LOCAL synchronous_commit = off
- Explicit POST /v1/recompute immediate cancellation of pending debounced recompute
- Settings defaults and pool size clamping
"""
from __future__ import annotations

import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import gzip
import json
from pathlib import Path
import struct
import threading
import time as pytime
from typing import Any
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app.archive import ArchivedBatch
from app.config import Settings
from app.main import create_app
from app.models import RawBatchRequest
from app.store import BatchConflictError, InMemoryStore, PostgresStore
from whoop_protocol import frame_from_payload


AUTH_HEADERS = {"Authorization": "Bearer super-secret-token"}


def _historical_hr_frame(unix_ts: int, bpm: int = 72) -> bytes:
    """Build a valid WHOOP 4.0 historical v24 frame containing HR and SpO2 samples."""
    payload = bytearray(96 - 7)
    struct.pack_into("<L", payload, 11 - 7, unix_ts)
    struct.pack_into("<B", payload, 21 - 7, bpm)
    struct.pack_into("<H", payload, 68 - 7, 12000)
    struct.pack_into("<H", payload, 70 - 7, 13000)
    struct.pack_into("<H", payload, 80 - 7, 2817)
    struct.pack_into("<H", payload, 86 - 7, 1234)
    return frame_from_payload(bytes(payload), type_byte=47, seq=24, cmd=0)


def _make_batch_dict(
    batch_id: str,
    unix_ts: int = 1765380000,
    bpm: int = 72,
    device_id: str = "DEMO-STRAP-01",
    tz_offset_min: int | None = 60,
) -> dict[str, Any]:
    frame = _historical_hr_frame(unix_ts=unix_ts, bpm=bpm)
    return {
        "batch_id": batch_id,
        "device_id": device_id,
        "device_clock_ref": unix_ts,
        "wall_clock_ref": "2026-12-10T16:00:00Z",
        "frames_b64": [base64.b64encode(frame).decode("ascii")],
        "tz_offset_min": tz_offset_min,
    }


def _make_client(
    tmp_path: Path,
    *,
    debounce_s: float = 0.0,
    max_batches: int = 100,
    max_decompressed_bytes: int = 10 * 1024 * 1024,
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
        raw_bulk_max_batches=max_batches,
        raw_bulk_max_decompressed_bytes=max_decompressed_bytes,
    )
    store = InMemoryStore()
    app = create_app(
        settings=settings,
        store=store,
        run_migrations_on_startup=False,
    )
    return TestClient(app), store


def test_settings_defaults_and_pool_clamping(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("WHOOP_INGEST_RECOMPUTE_DEBOUNCE_S", raising=False)
    monkeypatch.delenv("WHOOP_DB_POOL_MIN", raising=False)
    monkeypatch.delenv("WHOOP_DB_POOL_MAX", raising=False)
    monkeypatch.delenv("WHOOP_RAW_BULK_MAX_BATCHES", raising=False)
    monkeypatch.delenv("WHOOP_RAW_BULK_MAX_DECOMPRESSED_BYTES", raising=False)

    cfg = Settings.from_env()
    assert cfg.ingest_recompute_debounce_s == 8.0
    assert cfg.db_pool_min_size == 1
    assert cfg.db_pool_max_size == 4
    assert cfg.raw_bulk_max_batches == 100
    assert cfg.raw_bulk_max_decompressed_bytes == 10 * 1024 * 1024

    # Clamp min >= 1 and max >= min
    monkeypatch.setenv("WHOOP_DB_POOL_MIN", "0")
    monkeypatch.setenv("WHOOP_DB_POOL_MAX", "0")
    clamped_low = Settings.from_env()
    assert clamped_low.db_pool_min_size == 1
    assert clamped_low.db_pool_max_size == 1

    monkeypatch.setenv("WHOOP_DB_POOL_MIN", "5")
    monkeypatch.setenv("WHOOP_DB_POOL_MAX", "2")
    clamped_inv = Settings.from_env()
    assert clamped_inv.db_pool_min_size == 5
    assert clamped_inv.db_pool_max_size == 5


def test_raw_bulk_happy_path_and_idempotent_duplicates(tmp_path: Path):
    client, store = _make_client(tmp_path)
    payload = {
        "batches": [
            _make_batch_dict("bulk-001", unix_ts=1765380000, bpm=68),
            _make_batch_dict("bulk-002", unix_ts=1765380060, bpm=74),
        ]
    }

    r1 = client.post("/v1/ingest/raw-bulk", json=payload, headers=AUTH_HEADERS)
    assert r1.status_code == 200
    body1 = r1.json()
    assert body1["status"] == "ok"
    assert body1["accepted"] == 2
    assert body1["duplicates"] == 0
    assert body1["errors"] == 0
    assert len(body1["results"]) == 2
    assert body1["results"][0]["batch_id"] == "bulk-001"
    assert body1["results"][0]["status"] == "ok"
    assert body1["results"][0]["frames_received"] == 1
    assert body1["results"][0]["streams_written"] >= 1
    assert body1["results"][1]["batch_id"] == "bulk-002"
    assert body1["results"][1]["status"] == "ok"
    assert ("DEMO-STRAP-01", 1765380000) in store.hr_samples
    assert ("DEMO-STRAP-01", 1765380060) in store.hr_samples

    # Exact retry -> idempotent duplicate detection
    r2 = client.post("/v1/ingest/raw-bulk", json=payload, headers=AUTH_HEADERS)
    assert r2.status_code == 200
    body2 = r2.json()
    assert body2["accepted"] == 0
    assert body2["duplicates"] == 2
    assert body2["errors"] == 0
    assert [res["status"] for res in body2["results"]] == ["duplicate", "duplicate"]
    assert [res["streams_written"] for res in body2["results"]] == [0, 0]


def test_raw_bulk_gzip_corrupt_and_oversized_zip_bomb(tmp_path: Path):
    client, store = _make_client(tmp_path, max_decompressed_bytes=4096)

    # 1. Valid gzip-compressed bulk upload
    payload = {
        "batches": [
            _make_batch_dict("gz-001", unix_ts=1765381000, bpm=65),
            _make_batch_dict("gz-002", unix_ts=1765381060, bpm=70),
        ]
    }
    gz_bytes = gzip.compress(json.dumps(payload).encode("utf-8"))
    headers = {
        **AUTH_HEADERS,
        "Content-Type": "application/json",
        "Content-Encoding": "gzip",
    }
    r_ok = client.post("/v1/ingest/raw-bulk", content=gz_bytes, headers=headers)
    assert r_ok.status_code == 200
    assert r_ok.json()["accepted"] == 2
    assert ("DEMO-STRAP-01", 1765381000) in store.hr_samples
    assert ("DEMO-STRAP-01", 1765381060) in store.hr_samples

    # 2. Corrupt gzip payload -> 400
    r_bad_gz = client.post(
        "/v1/ingest/raw-bulk",
        content=b"not-a-valid-gzip-stream",
        headers=headers,
    )
    assert r_bad_gz.status_code == 400

    # 3. Oversized decompressed payload (zip-bomb protection) -> 413
    huge_raw = b'{"batches": [' + (b" " * 8192) + b"]}"
    huge_gz = gzip.compress(huge_raw)
    assert len(huge_gz) < 4096  # compressed size is tiny, decompressed exceeds limit
    r_bomb = client.post("/v1/ingest/raw-bulk", content=huge_gz, headers=headers)
    assert r_bomb.status_code == 413


def test_raw_bulk_envelope_validation_and_auth(tmp_path: Path):
    client, _ = _make_client(tmp_path, max_batches=2)

    # Unauthenticated -> 401
    assert client.post("/v1/ingest/raw-bulk", json={"batches": []}).status_code == 401

    # Empty batches -> 422
    assert (
        client.post(
            "/v1/ingest/raw-bulk", json={"batches": []}, headers=AUTH_HEADERS
        ).status_code
        == 422
    )

    # Too many batches -> 422
    too_many = {
        "batches": [
            _make_batch_dict("b1", unix_ts=1765382000),
            _make_batch_dict("b2", unix_ts=1765382060),
            _make_batch_dict("b3", unix_ts=1765382120),
        ]
    }
    assert (
        client.post(
            "/v1/ingest/raw-bulk", json=too_many, headers=AUTH_HEADERS
        ).status_code
        == 422
    )

    # Invalid JSON -> 400
    assert (
        client.post(
            "/v1/ingest/raw-bulk",
            content=b"{invalid json",
            headers={**AUTH_HEADERS, "Content-Type": "application/json"},
        ).status_code
        == 400
    )


def test_raw_bulk_poison_pill_isolation(tmp_path: Path):
    client, store = _make_client(tmp_path)

    valid_1 = _make_batch_dict("good-001", unix_ts=1765383000, bpm=64)
    poison = {
        "batch_id": "bad-002",
        "device_id": "DEMO-STRAP-01",
        "device_clock_ref": 1765383060,
        "wall_clock_ref": "2026-12-10T16:00:00Z",
        "frames_b64": ["!!!not-valid-base64!!!"],
    }
    valid_3 = _make_batch_dict("good-003", unix_ts=1765383120, bpm=79)

    resp = client.post(
        "/v1/ingest/raw-bulk",
        json={"batches": [valid_1, poison, valid_3]},
        headers=AUTH_HEADERS,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["accepted"] == 2
    assert body["duplicates"] == 0
    assert body["errors"] == 1
    assert [r["status"] for r in body["results"]] == ["ok", "error", "ok"]
    assert body["results"][1]["batch_id"] == "bad-002"
    assert body["results"][1]["error"] is not None

    # Valid batches are persisted; poison batch is not
    assert "good-001" in store.raw_batches
    assert "bad-002" not in store.raw_batches
    assert "good-003" in store.raw_batches
    assert ("DEMO-STRAP-01", 1765383000) in store.hr_samples
    assert ("DEMO-STRAP-01", 1765383120) in store.hr_samples


def test_raw_bulk_permanent_errors_return_error_status(tmp_path: Path, caplog):
    client, store = _make_client(tmp_path)

    # 1. Validation/permanent error (invalid base64 -> ValueError)
    poison = {
        "batch_id": "perm-bad-b64",
        "device_id": "DEMO-STRAP-01",
        "device_clock_ref": 1765383060,
        "wall_clock_ref": "2026-12-10T16:00:00Z",
        "frames_b64": ["!!!not-valid-base64!!!"],
    }
    resp = client.post(
        "/v1/ingest/raw-bulk",
        json={"batches": [poison]},
        headers=AUTH_HEADERS,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["errors"] == 1
    assert body["results"][0]["status"] == "error"
    assert body["results"][0]["error"] is not None

    # 2. BatchConflictError raised by the store -> permanent status="error"
    def raise_conflict(*args, **kwargs):
        raise BatchConflictError("batch_id=conflict-001 already exists")

    store.record_raw_batch = raise_conflict  # type: ignore[method-assign]
    conflict_batch = _make_batch_dict("conflict-001", unix_ts=1765383300)
    resp2 = client.post(
        "/v1/ingest/raw-bulk",
        json={"batches": [conflict_batch]},
        headers=AUTH_HEADERS,
    )
    assert resp2.status_code == 200
    body2 = resp2.json()
    assert body2["errors"] == 1
    assert body2["accepted"] == 0
    assert body2["results"][0]["batch_id"] == "conflict-001"
    assert body2["results"][0]["status"] == "error"
    assert "already exists" in body2["results"][0]["error"]


@pytest.mark.parametrize("exc_type", [OSError, RuntimeError])
def test_raw_bulk_transient_error_returns_transient_error_status(
    tmp_path: Path, exc_type: type[Exception]
):
    client, store = _make_client(tmp_path)

    def raise_transient(*args, **kwargs):
        raise exc_type("simulated transient DB failure")

    store.record_raw_batch = raise_transient  # type: ignore[method-assign]
    batch = _make_batch_dict("transient-001", unix_ts=1765383400)
    resp = client.post(
        "/v1/ingest/raw-bulk",
        json={"batches": [batch]},
        headers=AUTH_HEADERS,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["accepted"] == 0
    assert body["errors"] == 1
    assert body["results"][0]["batch_id"] == "transient-001"
    assert body["results"][0]["status"] == "transient_error"
    assert body["results"][0]["error"] == "Transient server error"
    assert "simulated transient" not in body["results"][0]["error"]


def test_inmemory_record_raw_batch_concurrent_same_sha_is_idempotent():
    store = InMemoryStore()
    req = RawBatchRequest(
        batch_id="concurrent-inmem",
        device_id="DEMO-STRAP-01",
        device_clock_ref=1765380000,
        wall_clock_ref=datetime(2026, 12, 10, 16, 0, tzinfo=timezone.utc),
    )
    archived = ArchivedBatch(
        file_path="DEMO-STRAP-01/2026-12-10/concurrent-inmem.bin",
        sha256="same-sha256",
        byte_size=12,
        already_existed=False,
    )
    streams: dict[str, list[dict[str, Any]]] = {
        "hr": [{"ts": 1765380000, "bpm": 70}],
        "rr": [],
        "spo2": [],
        "skin_temp": [],
        "resp": [],
        "gravity": [],
        "events": [],
        "battery": [],
    }
    workers = 10
    barrier = threading.Barrier(workers)

    def _record():
        barrier.wait()
        return store.record_raw_batch(req, archived, streams, packet_count=1)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_record) for _ in range(workers)]
        results = [f.result() for f in futures]

    assert results.count(False) == 1
    assert results.count(True) == workers - 1
    assert list(store.raw_batches.keys()) == ["concurrent-inmem"]


def test_postgres_record_raw_batch_concurrent_conflict_is_idempotent_or_raises():
    created_sql: list[str] = []

    class FakeCursor:
        def __init__(self, existing_sha: str) -> None:
            self._existing_sha = existing_sha
            self._select_count = 0
            self._rows: list[tuple] = []
            self.rowcount = 1

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql: str, params=None):
            normalized = " ".join(sql.split())
            created_sql.append(normalized)
            if normalized.startswith("SELECT sha256 FROM raw_batches"):
                self._select_count += 1
                if self._select_count == 1:
                    self._rows = []
                else:
                    self._rows = [(self._existing_sha,)]
            elif "INSERT INTO raw_batches" in normalized:
                # Simulate losing the ON CONFLICT DO NOTHING race.
                self.rowcount = 0
            else:
                self.rowcount = 1

        def executemany(self, sql: str, rows):
            created_sql.append(" ".join(sql.split()))

        def fetchone(self):
            return self._rows.pop(0) if self._rows else None

    class FakeConn:
        def __init__(self, existing_sha: str) -> None:
            self._existing_sha = existing_sha
            self.committed = False

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def cursor(self):
            return FakeCursor(self._existing_sha)

        def commit(self):
            self.committed = True

    req = RawBatchRequest(
        batch_id="pg-race-1",
        device_id="DEMO-STRAP-01",
        device_clock_ref=1765380000,
        wall_clock_ref=datetime(2026, 12, 10, 16, 0, tzinfo=timezone.utc),
    )
    streams: dict[str, list[dict[str, Any]]] = {
        "hr": [{"ts": 1765380000, "bpm": 72}],
        "rr": [],
        "spo2": [],
        "skin_temp": [],
        "resp": [],
        "gravity": [],
        "events": [],
        "battery": [],
    }

    # Same sha256 after losing the insert race -> duplicate=True, no stream writes
    archived_same = ArchivedBatch(
        file_path="DEMO-STRAP-01/2026-12-10/pg-race-1.bin",
        sha256="same-sha",
        byte_size=16,
        already_existed=False,
    )
    pg = PostgresStore({"host": "localhost"})
    conn_same = FakeConn("same-sha")

    @contextmanager
    def connect_same():
        yield conn_same

    pg._connect = connect_same  # type: ignore[method-assign]
    created_sql.clear()
    assert pg.record_raw_batch(req, archived_same, streams, packet_count=1) is True
    assert conn_same.committed is True
    assert not any("INSERT INTO hr_samples" in q for q in created_sql)

    # Different sha256 -> BatchConflictError, no stream writes
    archived_diff = ArchivedBatch(
        file_path="DEMO-STRAP-01/2026-12-10/pg-race-1.bin",
        sha256="different-sha",
        byte_size=16,
        already_existed=False,
    )
    conn_diff = FakeConn("same-sha")

    @contextmanager
    def connect_diff():
        yield conn_diff

    pg._connect = connect_diff  # type: ignore[method-assign]
    created_sql.clear()
    with pytest.raises(BatchConflictError):
        pg.record_raw_batch(req, archived_diff, streams, packet_count=1)
    assert not any("INSERT INTO hr_samples" in q for q in created_sql)


def test_postgres_record_raw_batch_synchronous_commit_off():
    executed_sql: list[str] = []

    class FakeCursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql: str, params=None):
            executed_sql.append(sql.strip())

        def executemany(self, sql: str, rows):
            executed_sql.append(sql.strip())

        def fetchone(self):
            return None

    class FakeConn:
        def __init__(self):
            self.committed = False

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def cursor(self):
            return FakeCursor()

        def commit(self):
            self.committed = True

    pg = PostgresStore({"host": "localhost"}, pool_min_size=1, pool_max_size=4)
    assert pg._pool.closed is True

    fake_conn = FakeConn()

    @contextmanager
    def fake_connect():
        yield fake_conn

    pg._connect = fake_connect  # type: ignore[method-assign]

    req = RawBatchRequest(
        batch_id="pg-sync-off-1",
        device_id="DEMO-STRAP-01",
        device_clock_ref=1765380000,
        wall_clock_ref=datetime(2026, 12, 10, 16, 0, tzinfo=timezone.utc),
    )
    archived = ArchivedBatch(
        file_path="DEMO-STRAP-01/2026-12-10/pg-sync-off-1.bin",
        sha256="deadbeef",
        byte_size=16,
        already_existed=False,
    )
    streams: dict[str, list[dict[str, Any]]] = {
        "hr": [{"ts": 1765380000, "bpm": 72}],
        "rr": [],
        "spo2": [],
        "skin_temp": [],
        "resp": [],
        "gravity": [],
        "events": [],
        "battery": [],
    }

    # Default synchronous_commit_off=False must NOT emit SET LOCAL synchronous_commit = off
    executed_sql.clear()
    dup = pg.record_raw_batch(req, archived, streams, packet_count=1)
    assert dup is False
    assert fake_conn.committed is True
    assert not any("synchronous_commit" in q for q in executed_sql)

    # synchronous_commit_off=True MUST emit SET LOCAL synchronous_commit = off before writes
    executed_sql.clear()
    fake_conn.committed = False
    dup2 = pg.record_raw_batch(
        req, archived, streams, packet_count=1, synchronous_commit_off=True
    )
    assert dup2 is False
    assert fake_conn.committed is True
    sync_off_indices = [
        i for i, q in enumerate(executed_sql) if "SET LOCAL synchronous_commit = off" in q
    ]
    insert_indices = [
        i for i, q in enumerate(executed_sql) if "INSERT INTO devices" in q
    ]
    assert len(sync_off_indices) == 1
    assert len(insert_indices) == 1
    assert sync_off_indices[0] < insert_indices[0]


def test_explicit_recompute_cancels_pending_debounced_recompute(tmp_path: Path):
    settings = Settings(
        db_host="whoop-db",
        db_port=5432,
        db_name="whoop",
        db_user="whoop",
        db_password="secret",
        api_token="super-secret-token",
        raw_root=tmp_path / "raw",
        migrations_dir=tmp_path / "migrations",
        ingest_recompute_debounce_s=0.4,
    )
    store = InMemoryStore()
    recompute_calls: list[dict[str, Any]] = []
    orig_recompute = store.recompute_device_metrics

    def spy_recompute(*args, **kwargs):
        recompute_calls.append({"args": args, "kwargs": kwargs})
        return orig_recompute(*args, **kwargs)

    store.recompute_device_metrics = spy_recompute  # type: ignore[method-assign]

    app = create_app(
        settings=settings,
        store=store,
        run_migrations_on_startup=False,
    )

    with TestClient(app) as client:
        # 1. Bulk ingest schedules a single debounced recompute (0.4s timer)
        payload = {
            "batches": [
                _make_batch_dict("deb-001", unix_ts=1765384000, bpm=66),
                _make_batch_dict("deb-002", unix_ts=1765384060, bpm=71),
            ]
        }
        r_bulk = client.post("/v1/ingest/raw-bulk", json=payload, headers=AUTH_HEADERS)
        assert r_bulk.status_code == 200
        assert "DEMO-STRAP-01" in app.state.pending_recomputes
        scheduled_task = app.state.pending_recomputes["DEMO-STRAP-01"].task
        assert scheduled_task is not None
        assert not scheduled_task.done()

        # 2. Explicit POST /v1/recompute immediately cancels the pending debounced task
        t0 = pytime.monotonic()
        r_rec = client.post(
            "/v1/recompute",
            json={"device_id": "DEMO-STRAP-01"},
            headers=AUTH_HEADERS,
        )
        elapsed = pytime.monotonic() - t0
        assert r_rec.status_code == 200
        assert elapsed < 0.35  # did not wait for the debounce timer
        assert "DEMO-STRAP-01" not in app.state.pending_recomputes
        assert len(recompute_calls) == 1

        # 3. Wait past the original debounce window -> must NOT fire a second time
        pytime.sleep(0.55)
        assert len(recompute_calls) == 1


def _battery_ctrl_frame(pct_tenths: int = 815, seq: int = 1) -> bytes:
    """Build a valid COMMAND_RESPONSE (GET_BATTERY_LEVEL, cmd=26) frame with 0 physiological samples."""
    payload = struct.pack("<HH", 0, pct_tenths)
    return frame_from_payload(payload, type_byte=36, seq=seq, cmd=26)


def test_ctrl_battery_batches_skip_recompute_and_do_not_advance_device_sync_ts(
    tmp_path: Path,
):
    settings = Settings(
        db_host="whoop-db",
        db_port=5432,
        db_name="whoop",
        db_user="whoop",
        db_password="secret",
        api_token="super-secret-token",
        raw_root=tmp_path / "raw",
        migrations_dir=tmp_path / "migrations",
        ingest_recompute_debounce_s=0.05,
    )
    store = InMemoryStore()
    recompute_calls: list[dict[str, Any]] = []
    orig_recompute = store.recompute_device_metrics

    def spy_recompute(*args, **kwargs):
        recompute_calls.append({"args": args, "kwargs": kwargs})
        return orig_recompute(*args, **kwargs)

    store.recompute_device_metrics = spy_recompute  # type: ignore[method-assign]

    app = create_app(
        settings=settings,
        store=store,
        run_migrations_on_startup=False,
    )

    with TestClient(app) as client:
        # 1a. Single POST /v1/ingest/raw with ctrl-... battery-only frame
        ctrl_1 = {
            "batch_id": "ctrl-batt-001",
            "device_id": "DEMO-STRAP-01",
            "device_clock_ref": 1765380000,
            "wall_clock_ref": "2026-12-10T16:00:00Z",
            "frames_b64": [base64.b64encode(_battery_ctrl_frame(815, seq=1)).decode("ascii")],
            "tz_offset_min": 60,
        }
        r_ctrl1 = client.post("/v1/ingest/raw", json=ctrl_1, headers=AUTH_HEADERS)
        assert r_ctrl1.status_code == 200
        assert "DEMO-STRAP-01" not in app.state.pending_recomputes

        # 1b. Bulk POST /v1/ingest/raw-bulk with ctrl-... battery-only frame
        ctrl_2 = {
            "batch_id": "ctrl-batt-002",
            "device_id": "DEMO-STRAP-01",
            "device_clock_ref": 1765380300,
            "wall_clock_ref": "2026-12-10T16:05:00Z",
            "frames_b64": [base64.b64encode(_battery_ctrl_frame(820, seq=2)).decode("ascii")],
            "tz_offset_min": 60,
        }
        r_ctrl2 = client.post(
            "/v1/ingest/raw-bulk", json={"batches": [ctrl_2]}, headers=AUTH_HEADERS
        )
        assert r_ctrl2.status_code == 200
        assert r_ctrl2.json()["accepted"] == 1
        assert "DEMO-STRAP-01" not in app.state.pending_recomputes

        pytime.sleep(0.1)
        assert len(recompute_calls) == 0

        devs_after_ctrl = client.get("/v1/devices", headers=AUTH_HEADERS).json()["items"]
        assert len(devs_after_ctrl) == 1
        assert devs_after_ctrl[0]["latest_battery"]["soc"] == 82.0
        assert devs_after_ctrl[0]["latest_hr_ts"] is None
        assert devs_after_ctrl[0]["latest_batch_received_at"] is None
        assert devs_after_ctrl[0]["raw_batches_count"] == 2

        # 2a. POST /v1/ingest/raw with hist-... physiological HR batch -> schedules recompute & updates timestamps
        hist_1 = _make_batch_dict("hist-001", unix_ts=1765380600, bpm=70)
        r_hist1 = client.post("/v1/ingest/raw", json=hist_1, headers=AUTH_HEADERS)
        assert r_hist1.status_code == 200
        assert "DEMO-STRAP-01" in app.state.pending_recomputes

        deadline = pytime.monotonic() + 1.0
        while len(recompute_calls) < 1 and pytime.monotonic() < deadline:
            pytime.sleep(0.02)
        assert len(recompute_calls) == 1

        dev_after_hist1 = client.get("/v1/devices", headers=AUTH_HEADERS).json()["items"][0]
        hist1_received_at = dev_after_hist1["latest_batch_received_at"]
        assert hist1_received_at is not None
        assert dev_after_hist1["latest_hr_ts"] == "2025-12-10T15:30:00Z"

        # 2b. Later ctrl-... batches (both /raw and /raw-bulk) must NOT schedule recompute or advance timestamps
        pytime.sleep(0.01)
        ctrl_3 = {
            "batch_id": "ctrl-batt-003",
            "device_id": "DEMO-STRAP-01",
            "device_clock_ref": 1765380900,
            "wall_clock_ref": "2026-12-10T16:15:00Z",
            "frames_b64": [base64.b64encode(_battery_ctrl_frame(790, seq=3)).decode("ascii")],
            "tz_offset_min": 60,
        }
        ctrl_4 = {
            "batch_id": "ctrl-batt-004",
            "device_id": "DEMO-STRAP-01",
            "device_clock_ref": 1765381200,
            "wall_clock_ref": "2026-12-10T16:20:00Z",
            "frames_b64": [base64.b64encode(_battery_ctrl_frame(785, seq=4)).decode("ascii")],
            "tz_offset_min": 60,
        }
        assert client.post("/v1/ingest/raw", json=ctrl_3, headers=AUTH_HEADERS).status_code == 200
        assert "DEMO-STRAP-01" not in app.state.pending_recomputes
        assert (
            client.post(
                "/v1/ingest/raw-bulk", json={"batches": [ctrl_4]}, headers=AUTH_HEADERS
            ).status_code
            == 200
        )
        assert "DEMO-STRAP-01" not in app.state.pending_recomputes

        pytime.sleep(0.1)
        assert len(recompute_calls) == 1

        dev_after_ctrl_later = client.get("/v1/devices", headers=AUTH_HEADERS).json()["items"][0]
        assert dev_after_ctrl_later["latest_battery"]["soc"] == 78.5
        assert dev_after_ctrl_later["latest_batch_received_at"] == hist1_received_at
        assert dev_after_ctrl_later["latest_hr_ts"] == "2025-12-10T15:30:00Z"

        # 2c. Bulk POST /v1/ingest/raw-bulk with hist-... physiological HR batch -> schedules recompute & advances both
        pytime.sleep(0.01)
        hist_2 = _make_batch_dict("hist-002", unix_ts=1765383600, bpm=74)
        r_hist2 = client.post(
            "/v1/ingest/raw-bulk", json={"batches": [hist_2]}, headers=AUTH_HEADERS
        )
        assert r_hist2.status_code == 200
        assert "DEMO-STRAP-01" in app.state.pending_recomputes

        deadline = pytime.monotonic() + 1.0
        while len(recompute_calls) < 2 and pytime.monotonic() < deadline:
            pytime.sleep(0.02)
        assert len(recompute_calls) == 2

        dev_after_hist2 = client.get("/v1/devices", headers=AUTH_HEADERS).json()["items"][0]
        assert dev_after_hist2["latest_batch_received_at"] > hist1_received_at
        assert dev_after_hist2["latest_hr_ts"] == "2025-12-10T16:20:00Z"


def test_postgres_list_devices_filters_ctrl_batches_from_latest_received_at():
    executed_sql: list[str] = []
    t0 = datetime(2026, 12, 10, 10, 0, tzinfo=timezone.utc)
    t_hr = datetime(2026, 12, 10, 15, 30, tzinfo=timezone.utc)

    class FakeCursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql: str, params=None):
            executed_sql.append(" ".join(sql.split()))

        def fetchall(self):
            return [
                (
                    "DEMO-STRAP-01",
                    "AA:BB",
                    "WHOOP 4.0",
                    "41.16.2.0",
                    t0,
                    t_hr,
                    t_hr,
                    80.0,
                    4010,
                    False,
                    None,
                    3,
                    t_hr,
                    1,
                )
            ]

    class FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def cursor(self):
            return FakeCursor()

    pg = PostgresStore({"host": "localhost"})

    @contextmanager
    def fake_connect():
        yield FakeConn()

    pg._connect = fake_connect  # type: ignore[method-assign]

    res = pg.list_devices()
    assert res.count == 1
    assert res.items[0].latest_batch_received_at is None
    assert res.items[0].latest_hr_ts == t_hr
    assert res.items[0].raw_batches_count == 3
    assert len(executed_sql) == 1
    assert "FILTER (WHERE batch_id NOT LIKE 'ctrl-%')" in executed_sql[0]
    assert "SELECT MAX(ts) AS latest_hr_ts FROM hr_samples WHERE device_id = d.device_id" in executed_sql[0]
