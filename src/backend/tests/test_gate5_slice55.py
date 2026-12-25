"""Comprehensive tests for Gate 5 Slice 5.5 (Local Phase):
- GET /v1/metrics/hr-intraday (timezone window precedence, DST safety, non-60m offset alignment,
  partial/empty day coverage, validation, and PostgresStore SQL contract)
- scripts/coach_cli.py (arg validation, token resolution chain, 0600 vs 0644 guard,
  ambient Tailscale mode, mocked brief & workout-id series summaries, device auto-discovery,
  and secret redaction on errors)
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any
import urllib.error
import urllib.parse
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
import pytest

from app.analysis import FORMULA_VERSION
from app.config import Settings
from app.main import create_app
from app.store import InMemoryStore, PostgresStore

BEARER_HEADERS = {"Authorization": "Bearer super-secret-token"}
TS_HEADERS = {"Tailscale-User-Login": "user@example.com"}

REPO_ROOT = Path(__file__).resolve().parents[3]
CLI_PATH = REPO_ROOT / "scripts" / "coach_cli.py"


def _load_cli_module():
    spec = importlib.util.spec_from_file_location("coach_cli", CLI_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["coach_cli"] = mod
    spec.loader.exec_module(mod)
    return mod


def _make_client(tmp_path: Path) -> tuple[TestClient, InMemoryStore]:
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
        web_dist_dir=tmp_path / "no_web_dist",
    )
    store = InMemoryStore()
    app = create_app(
        settings=settings,
        store=store,
        run_migrations_on_startup=False,
    )
    return TestClient(app), store


# ── 1. Backend: GET /v1/metrics/hr-intraday ───────────────────────────────────


def test_hr_intraday_auth_validation_and_empty_day(tmp_path: Path):
    client, _ = _make_client(tmp_path)

    # Protected by verify_api_auth
    unauth = client.get(
        "/v1/metrics/hr-intraday",
        params={"device_id": "dev-1", "day": "2026-12-10"},
    )
    assert unauth.status_code == 401

    # Invalid bucket_min & tz_offset_min -> 422
    for bad_params in (
        {"device_id": "dev-1", "day": "2026-12-10", "bucket_min": 0},
        {"device_id": "dev-1", "day": "2026-12-10", "bucket_min": 61},
        {"device_id": "dev-1", "day": "2026-12-10", "bucket_min": -5},
        {"device_id": "dev-1", "day": "2026-12-10", "tz_offset_min": 900},
        {"device_id": "dev-1", "day": "2026-12-10", "tz_offset_min": -900},
    ):
        r_bad = client.get("/v1/metrics/hr-intraday", params=bad_params, headers=BEARER_HEADERS)
        assert r_bad.status_code == 422

    # Empty day always returns 200 with empty points and null stats (also works with Tailscale GET)
    r_empty = client.get(
        "/v1/metrics/hr-intraday",
        params={"device_id": "dev-1", "day": "2026-12-10"},
        headers=TS_HEADERS,
    )
    assert r_empty.status_code == 200
    body = r_empty.json()
    assert body["device_id"] == "dev-1"
    assert body["day"] == "2026-12-10"
    assert body["tz_offset_min"] == 60  # Europe/Rome winter CET
    assert body["bucket_min"] == 5
    assert body["window_start_ts"] == "2026-12-10T00:00:00+01:00"
    assert body["window_end_ts"] == "2026-12-11T00:00:00+01:00"
    assert body["sample_count"] == 0
    assert body["coverage_pct"] == 0.0
    assert body["min_bpm"] is None
    assert body["avg_bpm"] is None
    assert body["max_bpm"] is None
    assert body["points"] == []


def test_hr_intraday_europe_rome_fallback_midnight_boundary_and_dst(tmp_path: Path):
    client, store = _make_client(tmp_path)

    # Sample at 23:30 UTC on Dec 10 == 00:30 CET (+01:00) on Dec 11!
    # Must belong to Dec 11, NEVER Dec 10!
    ts_dec11_cet = int(datetime(2026, 12, 10, 23, 30, 15, tzinfo=timezone.utc).timestamp())
    ts_dec11_cet_2 = int(datetime(2026, 12, 10, 23, 34, 59, tzinfo=timezone.utc).timestamp())
    # Exact boundary 00:00:00 CET on Dec 12 == 23:00:00 UTC on Dec 11 -> excluded from Dec 11!
    ts_dec12_cet = int(datetime(2026, 12, 11, 23, 0, 0, tzinfo=timezone.utc).timestamp())

    store.hr_samples[("dev-1", ts_dec11_cet)] = 60.0
    store.hr_samples[("dev-1", ts_dec11_cet_2)] = 70.0
    store.hr_samples[("dev-1", ts_dec12_cet)] = 99.0

    r_dec10 = client.get(
        "/v1/metrics/hr-intraday",
        params={"device_id": "dev-1", "day": "2026-12-10"},
        headers=BEARER_HEADERS,
    )
    assert r_dec10.status_code == 200
    b10 = r_dec10.json()
    assert b10["sample_count"] == 0
    assert b10["points"] == []

    r_dec11 = client.get(
        "/v1/metrics/hr-intraday",
        params={"device_id": "dev-1", "day": "2026-12-11", "bucket_min": 5},
        headers=BEARER_HEADERS,
    )
    assert r_dec11.status_code == 200
    b11 = r_dec11.json()
    assert b11["tz_offset_min"] == 60
    assert b11["window_start_ts"] == "2026-12-11T00:00:00+01:00"
    assert b11["window_end_ts"] == "2026-12-12T00:00:00+01:00"
    assert b11["sample_count"] == 2
    assert b11["min_bpm"] == 60
    assert b11["max_bpm"] == 70
    assert b11["avg_bpm"] == pytest.approx(65.0)
    assert len(b11["points"]) == 1
    assert b11["points"][0] == {
        "ts": "2026-12-11T00:30:00+01:00",
        "avg_bpm": pytest.approx(65.0),
        "min_bpm": 60,
        "max_bpm": 70,
        "sample_count": 2,
    }

    # DST check: Europe/Rome spring-forward day (2026-03-29 is 23h = 82800s)
    # 00:00+01:00 -> 00:00+02:00 next day
    ts_spring = int(datetime(2026, 3, 29, 12, 0, 0, tzinfo=ZoneInfo("Europe/Rome")).timestamp())
    store.hr_samples[("dev-1", ts_spring)] = 72.0
    r_spring = client.get(
        "/v1/metrics/hr-intraday",
        params={"device_id": "dev-1", "day": "2026-03-29", "bucket_min": 15},
        headers=BEARER_HEADERS,
    )
    assert r_spring.status_code == 200
    bs = r_spring.json()
    assert bs["tz_offset_min"] == 60
    assert bs["window_start_ts"] == "2026-03-29T00:00:00+01:00"
    assert bs["window_end_ts"] == "2026-03-30T00:00:00+02:00"
    assert bs["points"][0]["ts"] == "2026-03-29T12:00:00+02:00"

    # Summer CEST day (2026-07-15) -> tz_offset_min == 120
    r_summer = client.get(
        "/v1/metrics/hr-intraday",
        params={"device_id": "dev-1", "day": "2026-07-15"},
        headers=BEARER_HEADERS,
    )
    assert r_summer.status_code == 200
    assert r_summer.json()["tz_offset_min"] == 120
    assert r_summer.json()["window_start_ts"] == "2026-07-15T00:00:00+02:00"


def test_hr_intraday_derived_tz_precedence_override_and_non_60m_alignment(tmp_path: Path):
    client, store = _make_client(tmp_path)
    day_target = date(2026, 12, 5)

    # Seed derived_daily_metrics with non-60m offset +05:30 (+330 min)
    store.derived_daily_metrics[("dev-1", day_target, FORMULA_VERSION)] = {
        "device_id": "dev-1",
        "day": day_target,
        "formula_version": FORMULA_VERSION,
        "tz_offset_min": 330,
    }
    tz_ist = timezone(timedelta(minutes=330))
    # 00:02:00+05:30 and 00:07:30+05:30 (with bucket_min=5 -> 00:00+05:30 and 00:05+05:30)
    t_a = int(datetime(2026, 12, 5, 0, 2, 0, tzinfo=tz_ist).timestamp())
    t_b = int(datetime(2026, 12, 5, 0, 7, 30, tzinfo=tz_ist).timestamp())
    store.hr_samples[("dev-1", t_a)] = 58.0
    store.hr_samples[("dev-1", t_b)] = 64.0

    # 1. Uses derived_daily_metrics.tz_offset_min = 330 automatically
    r_derived = client.get(
        "/v1/metrics/hr-intraday",
        params={"device_id": "dev-1", "day": "2026-12-05", "bucket_min": 5},
        headers=BEARER_HEADERS,
    )
    assert r_derived.status_code == 200
    bd = r_derived.json()
    assert bd["tz_offset_min"] == 330
    assert bd["window_start_ts"] == "2026-12-05T00:00:00+05:30"
    assert bd["window_end_ts"] == "2026-12-06T00:00:00+05:30"
    assert [p["ts"] for p in bd["points"]] == [
        "2026-12-05T00:00:00+05:30",
        "2026-12-05T00:05:00+05:30",
    ]
    assert bd["sample_count"] == 2
    assert bd["min_bpm"] == 58
    assert bd["max_bpm"] == 64
    assert bd["avg_bpm"] == pytest.approx(61.0)

    # 2. Explicit tz_offset_min overrides derived_daily_metrics (e.g. -300 = EST)
    # 00:02+05:30 is 18:32 UTC on Dec 4 -> 13:32-05:00 on Dec 4 (so NOT on Dec 5 in -05:00!)
    r_override = client.get(
        "/v1/metrics/hr-intraday",
        params={"device_id": "dev-1", "day": "2026-12-05", "tz_offset_min": -300},
        headers=BEARER_HEADERS,
    )
    assert r_override.status_code == 200
    bo = r_override.json()
    assert bo["tz_offset_min"] == -300
    assert bo["window_start_ts"] == "2026-12-05T00:00:00-05:00"
    assert bo["window_end_ts"] == "2026-12-06T00:00:00-05:00"
    assert bo["sample_count"] == 0
    assert bo["points"] == []


def test_hr_intraday_partial_vs_completed_day_coverage(tmp_path: Path):
    client, store = _make_client(tmp_path)
    day_target = date(2026, 12, 11)
    tz_cet = timezone(timedelta(minutes=60))
    start_dt = datetime(2026, 12, 11, 0, 0, 0, tzinfo=tz_cet)
    start_ep = int(start_dt.timestamp())

    # Insert 1800 samples (30 minutes of 1 Hz data) in the first hour
    for i in range(1800):
        store.hr_samples[("dev-1", start_ep + i)] = 62.0

    # Partial day: 1 hour elapsed (3600s) -> 1800 / 3600 = 50.0%
    partial_now = start_dt + timedelta(hours=1)
    res_partial = store.get_hr_intraday(
        "dev-1",
        day_target,
        bucket_min=15,
        tz_offset_min=60,
        now_utc=partial_now.astimezone(timezone.utc),
    )
    assert res_partial.sample_count == 1800
    assert res_partial.coverage_pct == pytest.approx(50.0)
    assert len(res_partial.points) == 2

    # Partial day clamping when samples > elapsed_s (e.g. 10 minutes elapsed -> clamped at 100.0%)
    res_clamped = store.get_hr_intraday(
        "dev-1",
        day_target,
        bucket_min=15,
        tz_offset_min=60,
        now_utc=(start_dt + timedelta(minutes=10)).astimezone(timezone.utc),
    )
    assert res_clamped.coverage_pct == pytest.approx(100.0)

    # Completed past day: 1800 / 86400 * 100 = 2.0833...%
    completed_now = start_dt + timedelta(days=2)
    res_done = store.get_hr_intraday(
        "dev-1",
        day_target,
        bucket_min=15,
        tz_offset_min=60,
        now_utc=completed_now.astimezone(timezone.utc),
    )
    assert res_done.coverage_pct == pytest.approx(100.0 * 1800 / 86400)

    # Also verify HTTP endpoint on today's local date uses elapsed seconds (coverage > full-day ratio)
    today_rome = datetime.now(ZoneInfo("Europe/Rome")).date()
    today_start = datetime(
        today_rome.year, today_rome.month, today_rome.day, 0, 0, 0, tzinfo=ZoneInfo("Europe/Rome")
    )
    today_start_ep = int(today_start.timestamp())
    for i in range(60):
        store.hr_samples[("dev-today", today_start_ep + i)] = 65.0
    r_today = client.get(
        "/v1/metrics/hr-intraday",
        params={"device_id": "dev-today", "day": today_rome.isoformat(), "bucket_min": 5},
        headers=BEARER_HEADERS,
    )
    assert r_today.status_code == 200
    bt = r_today.json()
    assert bt["sample_count"] == 60
    assert 0.0 < bt["coverage_pct"] <= 100.0


def test_postgres_store_get_hr_intraday_sql_contract():
    executed: list[tuple[str, Any]] = []
    day_target = date(2026, 12, 11)
    tz_120 = timezone(timedelta(minutes=120))
    b0_ep = int(datetime(2026, 12, 11, 0, 0, 0, tzinfo=tz_120).timestamp())
    b1_ep = int(datetime(2026, 12, 11, 0, 5, 0, tzinfo=tz_120).timestamp())

    scenario = {"tz_row": (120,), "bucket_rows": [(b0_ep, 60.0, 58, 62, 10), (b1_ep, 80.0, 75, 85, 30)]}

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
            executed.append((norm, params))
            self._one = None
            self._rows = []
            if "FROM derived_daily_metrics" in norm:
                self._one = scenario["tz_row"]
            elif "FROM hr_samples" in norm:
                self._rows = list(scenario["bucket_rows"])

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

    pg = PostgresStore({"host": "localhost"})
    pg._connect = lambda: _FakeConn()  # type: ignore[method-assign]

    # Case 1: tz_offset_min=None -> queries derived_daily_metrics, then bucketed hr_samples
    res = pg.get_hr_intraday(
        "DEMO-STRAP-01",
        day_target,
        bucket_min=5,
        tz_offset_min=None,
        now_utc=datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc),
    )
    assert len(executed) == 2
    assert "SELECT tz_offset_min FROM derived_daily_metrics" in executed[0][0]
    assert "FROM hr_samples WHERE device_id = %s AND ts >= %s AND ts < %s GROUP BY bucket_epoch ORDER BY bucket_epoch ASC" in executed[1][0]
    assert res.tz_offset_min == 120
    assert res.window_start_ts.isoformat() == "2026-12-11T00:00:00+02:00"
    assert res.window_end_ts.isoformat() == "2026-12-12T00:00:00+02:00"
    assert res.sample_count == 40
    assert res.min_bpm == 58
    assert res.max_bpm == 85
    # Weighted avg: (60*10 + 80*30) / 40 = 3000 / 40 = 75.0
    assert res.avg_bpm == pytest.approx(75.0)
    assert [p.ts.isoformat() for p in res.points] == [
        "2026-12-11T00:00:00+02:00",
        "2026-12-11T00:05:00+02:00",
    ]

    # Case 2: explicit tz_offset_min skips derived_daily_metrics lookup & empty rows handled cleanly
    executed.clear()
    scenario["bucket_rows"] = []
    res_empty = pg.get_hr_intraday("DEMO-STRAP-01", day_target, bucket_min=10, tz_offset_min=60)
    assert len(executed) == 1
    assert "FROM hr_samples" in executed[0][0]
    assert res_empty.tz_offset_min == 60
    assert res_empty.sample_count == 0
    assert res_empty.coverage_pct == 0.0
    assert res_empty.min_bpm is None and res_empty.avg_bpm is None and res_empty.max_bpm is None
    assert res_empty.points == []


# ── 2. Read-Only PT CLI: scripts/coach_cli.py ─────────────────────────────────


def test_coach_cli_help_and_arg_validation():
    proc = subprocess.run(
        [sys.executable, str(CLI_PATH), "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    for flag in (
        "--base-url",
        "--device-id",
        "--days",
        "--format",
        "--workout-id",
        "--post-window-s",
        "--ambient-tailscale",
        "--timeout",
    ):
        assert flag in proc.stdout

    cli = _load_cli_module()
    for bad_argv in (
        ["--days", "0"],
        ["--days", "91"],
        ["--post-window-s", "-1"],
        ["--post-window-s", "601"],
        ["--format", "csv"],
        ["--timeout", "0"],
    ):
        with pytest.raises(SystemExit) as exc_info:
            cli.build_parser(env={}).parse_args(bad_argv)
        assert exc_info.value.code != 0


def test_coach_cli_token_resolution_and_permissions(tmp_path: Path):
    cli = _load_cli_module()

    token_file = tmp_path / "token"
    token_file.write_text("file-token-secret-xyz\n", encoding="utf-8")
    os.chmod(token_file, 0o600)

    def _no_keychain(*args, **kwargs):
        return subprocess.CompletedProcess(args=args[0], returncode=44, stdout="", stderr="not found")

    def _ok_keychain(*args, **kwargs):
        return subprocess.CompletedProcess(args=args[0], returncode=0, stdout="keychain-token-abc\n", stderr="")

    # 1. WHOOP_API_TOKEN overrides Keychain and file
    tok = cli.resolve_token(
        env={"WHOOP_API_TOKEN": "env-token-123", "WHOOP_TOKEN_FILE": str(token_file)},
        platform="darwin",
        keychain_runner=_ok_keychain,
    )
    assert tok == "env-token-123"

    # 2. macOS Keychain used when env var is absent
    tok_kc = cli.resolve_token(
        env={"WHOOP_TOKEN_FILE": str(token_file)},
        platform="darwin",
        keychain_runner=_ok_keychain,
    )
    assert tok_kc == "keychain-token-abc"

    # 3. 0600 token file used when env + Keychain unavailable
    tok_file = cli.resolve_token(
        env={"WHOOP_TOKEN_FILE": str(token_file)},
        platform="darwin",
        keychain_runner=_no_keychain,
    )
    assert tok_file == "file-token-secret-xyz"

    # 4. 0644 token file MUST be rejected without leaking file contents!
    os.chmod(token_file, 0o644)
    with pytest.raises(cli.TokenPermissionError) as perm_err:
        cli.resolve_token(
            env={"WHOOP_TOKEN_FILE": str(token_file)},
            platform="linux",
            keychain_runner=_no_keychain,
        )
    err_txt = str(perm_err.value)
    assert "chmod 600" in err_txt
    assert "file-token-secret-xyz" not in err_txt

    # 5. Missing token without --ambient-tailscale raises with setup instructions
    missing_file = tmp_path / "does-not-exist"
    with pytest.raises(cli.TokenNotFoundError) as nf_err:
        cli.resolve_token(
            ambient_tailscale=False,
            env={"WHOOP_TOKEN_FILE": str(missing_file)},
            platform="darwin",
            keychain_runner=_no_keychain,
        )
    assert "whoop-api-token" in str(nf_err.value)
    assert "chmod 600 ~/.config/whoop/token" in str(nf_err.value)

    # 6. Missing token WITH --ambient-tailscale returns None (no Bearer header)
    tok_amb = cli.resolve_token(
        ambient_tailscale=True,
        env={"WHOOP_TOKEN_FILE": str(missing_file)},
        platform="darwin",
        keychain_runner=_no_keychain,
    )
    assert tok_amb is None


class _FakeHttpResponse:
    def __init__(self, body: str, content_type: str = "application/json") -> None:
        self._body = body.encode("utf-8")
        self.headers = {"Content-Type": content_type}

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_coach_cli_brief_device_discovery_and_ambient_tailscale(capsys, tmp_path: Path):
    cli = _load_cli_module()
    requests_seen: list[tuple[str, str, dict[str, str]]] = []

    def _fake_opener(req, timeout=15.0):
        hdrs = {k.lower(): v for k, v in req.header_items()}
        requests_seen.append((req.get_method(), req.full_url, hdrs))
        parsed = urllib.parse.urlsplit(req.full_url)
        qs = urllib.parse.parse_qs(parsed.query)
        if parsed.path == "/v1/devices":
            return _FakeHttpResponse(json.dumps({"count": 1, "items": [{"device_id": "dev-auto-1"}]}))
        if parsed.path == "/v1/coach/brief":
            if qs.get("format") == ["json"]:
                return _FakeHttpResponse(json.dumps({"device_id": "dev-auto-1", "days_present": 5}))
            return _FakeHttpResponse("# OpenStrap Biometrics Brief — `dev-auto-1`\n", "text/markdown")
        raise AssertionError(f"Unexpected URL: {req.full_url}")

    # 0. Missing --base-url and WHOOP_API_BASE_URL fails cleanly
    rc_missing = cli.main(
        ["--device-id", "dev-auto-1"],
        env={"WHOOP_API_TOKEN": "tok-live-999"},
        opener=_fake_opener,
    )
    assert rc_missing != 0
    err_missing = capsys.readouterr().err
    assert "--base-url" in err_missing
    assert "tok-live-999" not in err_missing

    # 1. Markdown brief with device auto-discovery + Bearer token
    rc = cli.main(
        ["--base-url", "https://example.ts.net:8443", "--days", "14", "--format", "markdown"],
        env={"WHOOP_API_TOKEN": "tok-live-999"},
        opener=_fake_opener,
    )
    assert rc == 0
    out = capsys.readouterr()
    assert "# OpenStrap Biometrics Brief — `dev-auto-1`" in out.out
    assert out.err == ""
    assert len(requests_seen) == 2
    assert requests_seen[0][0] == "GET" and requests_seen[0][1].endswith("/v1/devices")
    assert requests_seen[0][2]["authorization"] == "Bearer tok-live-999"
    assert requests_seen[1][0] == "GET"
    assert "device_id=dev-auto-1" in requests_seen[1][1]
    assert "days=14" in requests_seen[1][1]
    assert "format=markdown" in requests_seen[1][1]

    # 2. JSON brief with explicit --device-id and --ambient-tailscale (no Bearer header!)
    requests_seen.clear()
    rc2 = cli.main(
        [
            "--base-url",
            "https://example.ts.net:8443",
            "--device-id",
            "dev-explicit",
            "--days",
            "7",
            "--format",
            "json",
            "--ambient-tailscale",
        ],
        env={"WHOOP_TOKEN_FILE": str(tmp_path / "missing")},
        opener=_fake_opener,
        platform="linux",
    )
    assert rc2 == 0
    out2 = capsys.readouterr()
    parsed_json = json.loads(out2.out)
    assert parsed_json["days_present"] == 5
    assert len(requests_seen) == 1
    assert "authorization" not in requests_seen[0][2]

    # 3. Multiple devices during auto-discovery -> fails cleanly listing device IDs
    def _multi_dev_opener(req, timeout=15.0):
        return _FakeHttpResponse(
            json.dumps({"count": 2, "items": [{"device_id": "dev-A"}, {"device_id": "dev-B"}]})
        )

    rc_multi = cli.main(
        ["--base-url", "https://example.ts.net:8443"],
        env={"WHOOP_API_TOKEN": "tok-live-999"},
        opener=_multi_dev_opener,
    )
    assert rc_multi != 0
    err_multi = capsys.readouterr().err
    assert "dev-A" in err_multi and "dev-B" in err_multi
    assert "tok-live-999" not in err_multi


def test_coach_cli_workout_id_summary_json_and_markdown(capsys):
    cli = _load_cli_module()
    t0 = datetime(2026, 12, 10, 18, 0, 0, tzinfo=timezone.utc)
    samples: list[dict[str, Any]] = []
    # 600s (10 min) workout + 180s recovery
    for sec in range(0, 601):
        bpm = 130.0 if sec < 300 else 170.0
        samples.append(
            {
                "ts": (t0 + timedelta(seconds=sec)).isoformat(),
                "elapsed_s": sec,
                "bpm": bpm,
                "phase": "workout",
            }
        )
    for post in range(1, 181):
        # Smooth linear drop from 170 -> 110 over 180s
        bpm = 170.0 - (post / 3.0)
        samples.append(
            {
                "ts": (t0 + timedelta(seconds=600 + post)).isoformat(),
                "elapsed_s": 600 + post,
                "bpm": round(bpm, 1),
                "phase": "recovery",
            }
        )

    series_payload = {
        "workout": {
            "workout_id": "wk-padel-42",
            "category": "padel",
            "start_ts": t0.isoformat(),
            "end_ts": (t0 + timedelta(seconds=600)).isoformat(),
            "srpe": 7,
            "recovery_protocol": "passive",
            "active_duration_s": 600,
            "tags": ["match", "evening"],
            "notes": "solid doubles match",
            "avg_hr": 150.0,
            "peak_hr": 170,
            "robust_peak_hr": 170.0,
            "trimp": 32.5,
            "strain": 7.8,
            "srpe_load": 70.0,
            "hybrid_load": 32.5,
            "hrr_1min": 20.0,
            "hrr_2min": 40.0,
            "time_above_85_hrmax_s": 240,
            "zone_time_pct": {"0": 0.0, "1": 10.0, "2": 20.0, "3": 30.0, "4": 35.0, "5": 5.0},
            "hrmax_used": 190.0,
        },
        "device_id": "dev-1",
        "formula_version": FORMULA_VERSION,
        "post_window_s": 180,
        "sample_count": len(samples),
        "samples": samples,
    }

    seen_urls: list[str] = []

    def _series_opener(req, timeout=15.0):
        seen_urls.append(req.full_url)
        return _FakeHttpResponse(json.dumps(series_payload))

    # 1. JSON compact summary (must NOT dump raw 1 Hz samples array)
    rc_json = cli.main(
        [
            "--base-url",
            "https://example.ts.net:8443",
            "--workout-id",
            "wk-padel-42",
            "--post-window-s",
            "180",
            "--format",
            "json",
        ],
        env={"WHOOP_API_TOKEN": "tok-series-1"},
        opener=_series_opener,
    )
    assert rc_json == 0
    assert "/v1/workouts/wk-padel-42/series?post_window_s=180" in seen_urls[0]
    summary = json.loads(capsys.readouterr().out)
    assert "samples" not in summary
    assert summary["workout_id"] == "wk-padel-42"
    assert summary["hr_stats"]["min_hr_bpm"] == 130
    assert summary["hr_stats"]["peak_hr_bpm"] == 170
    assert summary["zone_time_pct"]["Z4"] == pytest.approx(35.0)
    assert summary["recovery_curve"]["hrr_1min_bpm"] == pytest.approx(20.0)
    assert summary["recovery_curve"]["hrr_2min_bpm"] == pytest.approx(40.0)
    cp_by_off = {cp["offset_s"]: cp for cp in summary["recovery_curve"]["checkpoints"]}
    assert set(cp_by_off.keys()) == {30, 60, 90, 120, 180}
    assert cp_by_off[60]["drop_from_end_bpm"] == pytest.approx(20.0, abs=0.5)
    assert cp_by_off[120]["drop_from_end_bpm"] == pytest.approx(40.0, abs=0.5)

    # 2. Markdown deep-dive
    rc_md = cli.main(
        [
            "--base-url",
            "https://example.ts.net:8443",
            "--workout-id",
            "wk-padel-42",
            "--format",
            "markdown",
        ],
        env={"WHOOP_API_TOKEN": "tok-series-1"},
        opener=_series_opener,
    )
    assert rc_md == 0
    md_out = capsys.readouterr().out
    assert "# OpenStrap Workout Deep-Dive" in md_out
    assert "## HR Zones (%HRmax)" in md_out
    assert "## Post-Workout Recovery Curve" in md_out
    assert "+60s" in md_out and "+120s" in md_out


def test_coach_cli_never_leaks_token_in_http_error_stderr(capsys):
    cli = _load_cli_module()
    secret_token = "ultra-secret-bearer-token-do-not-leak"

    def _echoing_error_opener(req, timeout=15.0):
        # Simulate a buggy upstream echoing the token in an HTTP 401 response body
        fp = io.BytesIO(f"Unauthorized for token {secret_token}".encode("utf-8"))
        raise urllib.error.HTTPError(
            req.full_url,
            401,
            "Unauthorized",
            hdrs={},
            fp=fp,
        )

    rc = cli.main(
        ["--base-url", "https://example.ts.net:8443", "--device-id", "dev-1"],
        env={"WHOOP_API_TOKEN": secret_token},
        opener=_echoing_error_opener,
    )
    assert rc != 0
    captured = capsys.readouterr()
    assert secret_token not in captured.err
    assert secret_token not in captured.out
    assert "[REDACTED]" in captured.err
    assert "401" in captured.err
