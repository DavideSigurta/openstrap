"""Lightweight, idempotent numbered SQL migration runner.

Tracks applied migrations in `schema_migrations(version, sha256, applied_at)` and
verifies checksums so already-applied migration files are never silently altered.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class MigrationFile:
    version: str
    path: Path
    sql: str
    sha256: str


def discover_migrations(migrations_dir: Path) -> list[MigrationFile]:
    """Return sorted numbered `.sql` migration files."""
    if not migrations_dir.is_dir():
        return []
    files: list[MigrationFile] = []
    for path in sorted(migrations_dir.glob("*.sql")):
        if path.name.startswith("."):
            continue
        sql = path.read_text(encoding="utf-8")
        digest = hashlib.sha256(sql.encode("utf-8")).hexdigest()
        files.append(MigrationFile(version=path.stem, path=path, sql=sql, sha256=digest))
    return files


def apply_migrations(conn: Any, migrations_dir: Path) -> list[str]:
    """Apply all pending SQL migrations idempotently inside per-file transactions.

    Returns the list of newly applied migration versions.
    """
    migrations = discover_migrations(migrations_dir)
    newly_applied: list[str] = []

    with conn.cursor() as cur:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version    TEXT PRIMARY KEY,
                sha256     TEXT NOT NULL,
                applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
            );
            """
        )
    conn.commit()

    with conn.cursor() as cur:
        cur.execute("SELECT version, sha256 FROM schema_migrations;")
        applied: dict[str, str] = {row[0]: row[1] for row in cur.fetchall()}

    for mig in migrations:
        existing_sha = applied.get(mig.version)
        if existing_sha is not None:
            if existing_sha != mig.sha256:
                raise RuntimeError(
                    f"Migration checksum mismatch for {mig.version}: "
                    f"db={existing_sha} disk={mig.sha256}"
                )
            continue

        with conn.cursor() as cur:
            cur.execute(mig.sql)
            cur.execute(
                "INSERT INTO schema_migrations (version, sha256) VALUES (%s, %s);",
                (mig.version, mig.sha256),
            )
        conn.commit()
        newly_applied.append(mig.version)

    return newly_applied
