"""Tests for the numbered SQL migration runner."""
from pathlib import Path
import pytest

from app.migrations import apply_migrations, discover_migrations


class _FakeCursor:
    def __init__(self, applied: dict[str, str], executed: list[str]) -> None:
        self._applied = applied
        self._executed = executed
        self._rows: list[tuple] = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql: str, params=None):
        normalized = " ".join(sql.split())
        if normalized.startswith("SELECT version, sha256 FROM schema_migrations"):
            self._rows = list(self._applied.items())
        elif normalized.startswith("INSERT INTO schema_migrations"):
            version, sha = params
            self._applied[version] = sha
        elif not normalized.startswith("CREATE TABLE IF NOT EXISTS schema_migrations"):
            self._executed.append(sql)

    def fetchall(self):
        return list(self._rows)


class _FakeConn:
    def __init__(self) -> None:
        self.applied: dict[str, str] = {}
        self.executed: list[str] = []
        self.commits = 0

    def cursor(self):
        return _FakeCursor(self.applied, self.executed)

    def commit(self):
        self.commits += 1


def test_real_migrations_dir_contains_initial_schema():
    migrations_dir = Path(__file__).resolve().parents[1] / "migrations"
    discovered = discover_migrations(migrations_dir)
    assert len(discovered) >= 2
    assert discovered[0].version == "001_initial_schema"
    assert "formula_version" in discovered[0].sql
    assert "manual_workouts" in discovered[0].sql
    assert "user_profile_history" in discovered[0].sql
    assert "ios_pedometer_buckets" in discovered[0].sql
    assert "PRIMARY KEY (device_id, ts, seq)" in discovered[0].sql
    assert "birth_date" in discovered[0].sql
    assert "CHECK (end_ts > start_ts)" in discovered[0].sql

    assert discovered[1].version == "002_wave_a_metrics_schema"
    assert "derived_baselines" in discovered[1].sql
    assert "sleep_target_min" in discovered[1].sql
    assert "idx_user_profile_device_effective_uniq" in discovered[1].sql
    assert "recovery_protocol" in discovered[1].sql
    assert "active_duration_s" in discovered[1].sql
    assert "rr_coverage_pct" in discovered[1].sql
    assert "time_above_85_hrmax_s" in discovered[1].sql
    assert "robust_peak_hr" in discovered[1].sql
    assert "ALTER TABLE raw_batches" in discovered[1].sql

    assert len(discovered) >= 3
    assert discovered[2].version == "003_wave_b_metrics_schema"
    assert "skin_temp_dev_z" in discovered[2].sql
    assert "raw_spo2_u86" in discovered[2].sql


def test_apply_migrations_idempotent_and_detects_checksum_drift(tmp_path: Path):
    mig_file = tmp_path / "001_init.sql"
    mig_file.write_text("CREATE TABLE demo (id INT);", encoding="utf-8")

    conn = _FakeConn()
    first = apply_migrations(conn, tmp_path)
    assert first == ["001_init"]
    assert len(conn.executed) == 1

    # Second run must be a no-op
    second = apply_migrations(conn, tmp_path)
    assert second == []
    assert len(conn.executed) == 1

    # Tampering with an already-applied migration must raise
    mig_file.write_text("CREATE TABLE demo (id BIGINT);", encoding="utf-8")
    with pytest.raises(RuntimeError, match="checksum mismatch"):
        apply_migrations(conn, tmp_path)


def test_discover_migrations_skips_hidden_appledouble_files(tmp_path: Path):
    (tmp_path / "001_test.sql").write_text("SELECT 1;", encoding="utf-8")
    (tmp_path / "._001_test.sql").write_bytes(b"\x00\x05\x16\x07\xa3\x00")

    discovered = discover_migrations(tmp_path)

    assert [m.version for m in discovered] == ["001_test"]
