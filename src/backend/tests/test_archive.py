"""Tests for the append-only immutable raw batch archive."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import threading
import pytest

from app.archive import write_raw_batch


def test_raw_batch_write_is_idempotent_and_immutable(tmp_path: Path):
    ts = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    payload = b"\xaa\x0b\x00\x00test-frame"

    first = write_raw_batch(tmp_path, "DEMO-STRAP-01", "batch-001", payload, received_at=ts)
    assert first.already_existed is False
    assert first.byte_size == len(payload)
    assert (tmp_path / first.file_path).read_bytes() == payload

    # Identical retry succeeds cleanly
    retry = write_raw_batch(tmp_path, "DEMO-STRAP-01", "batch-001", payload, received_at=ts)
    assert retry.already_existed is True
    assert retry.sha256 == first.sha256

    # Different payload under the same batch_id must fail
    with pytest.raises(ValueError, match="Immutable batch collision"):
        write_raw_batch(tmp_path, "DEMO-STRAP-01", "batch-001", b"mutated", received_at=ts)


def test_concurrent_same_batch_id_same_payload_is_safe(tmp_path: Path):
    ts = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    payload = b"\xaa\x0b\x00\x00concurrent-frame" * 64
    workers = 12
    barrier = threading.Barrier(workers)

    def _write():
        barrier.wait()
        return write_raw_batch(
            tmp_path, "DEMO-STRAP-01", "batch-concurrent", payload, received_at=ts
        )

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_write) for _ in range(workers)]
        results = [f.result() for f in futures]

    assert sum(1 for r in results if not r.already_existed) == 1
    assert sum(1 for r in results if r.already_existed) == workers - 1
    assert len({r.sha256 for r in results}) == 1
    target = tmp_path / results[0].file_path
    assert target.read_bytes() == payload
    # Unique temp files are always cleaned up
    assert list(target.parent.glob("*.tmp")) == []


def test_concurrent_same_batch_id_different_payload_never_corrupts_existing(
    tmp_path: Path,
):
    ts = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    original = b"original-immutable-payload"
    first = write_raw_batch(
        tmp_path, "DEMO-STRAP-01", "batch-conflict", original, received_at=ts
    )

    workers = 8
    barrier = threading.Barrier(workers)

    def _write_conflicting(i: int):
        barrier.wait()
        return write_raw_batch(
            tmp_path,
            "DEMO-STRAP-01",
            "batch-conflict",
            f"mutated-payload-{i}".encode(),
            received_at=ts,
        )

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_write_conflicting, i) for i in range(workers)]
        errors = []
        for future in futures:
            try:
                future.result()
            except ValueError as exc:
                errors.append(exc)

    assert len(errors) == workers
    assert all("Immutable batch collision" in str(exc) for exc in errors)
    target = tmp_path / first.file_path
    assert target.read_bytes() == original
    assert list(target.parent.glob("*.tmp")) == []
