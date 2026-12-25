"""Append-only immutable raw BLE batch archive on disk."""
from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import uuid

_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass(frozen=True)
class ArchivedBatch:
    file_path: str
    sha256: str
    byte_size: int
    already_existed: bool


def _sanitize(value: str) -> str:
    cleaned = _SAFE_ID_RE.sub("_", value.strip())
    if not cleaned or cleaned in {".", ".."}:
        raise ValueError(f"Invalid archive identifier: {value!r}")
    return cleaned


def write_raw_batch(
    raw_root: Path,
    device_id: str,
    batch_id: str,
    payload: bytes,
    received_at: datetime | None = None,
) -> ArchivedBatch:
    """Persist raw BLE bytes immutably under `<raw_root>/<device_id>/<YYYY-MM-DD>/<batch_id>.bin`.

    If the target file already exists:
    - Returns `already_existed=True` when the SHA-256 matches (idempotent retry).
    - Raises `ValueError` if the existing file has different bytes (immutability guard).
    """
    ts = (received_at or datetime.now(timezone.utc)).astimezone(timezone.utc)
    day_str = ts.strftime("%Y-%m-%d")
    safe_device = _sanitize(device_id)
    safe_batch = _sanitize(batch_id)

    rel_path = Path(safe_device) / day_str / f"{safe_batch}.bin"
    full_path = raw_root / rel_path
    full_path.parent.mkdir(parents=True, exist_ok=True)

    digest = hashlib.sha256(payload).hexdigest()

    # Atomic write via a unique temporary file in the same directory so concurrent
    # uploads of the same batch_id never clobber each other's temp file.
    tmp_path = full_path.with_name(f"{full_path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with open(tmp_path, "wb") as tmp_file:
            tmp_file.write(payload)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())

        # `os.link` is an atomic create-if-absent: never overwrites an existing `.bin`.
        try:
            os.link(tmp_path, full_path)
        except FileExistsError:
            existing_bytes = full_path.read_bytes()
            existing_sha = hashlib.sha256(existing_bytes).hexdigest()
            if existing_sha != digest:
                raise ValueError(
                    f"Immutable batch collision for {batch_id}: "
                    f"existing sha256={existing_sha} != incoming sha256={digest}"
                )
            return ArchivedBatch(
                file_path=str(rel_path),
                sha256=digest,
                byte_size=len(payload),
                already_existed=True,
            )

        return ArchivedBatch(
            file_path=str(rel_path),
            sha256=digest,
            byte_size=len(payload),
            already_existed=False,
        )
    finally:
        try:
            tmp_path.unlink()
        except FileNotFoundError:
            pass
