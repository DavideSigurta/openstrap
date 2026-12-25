#!/usr/bin/env python3
"""Read-only Personal Trainer CLI for querying the OpenStrap biometrics backend API.

Uses Python 3 stdlib only, performs strictly HTTP GET requests, and resolves
credentials outside the repository (env var -> macOS Keychain -> chmod 600 file).
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import stat
import statistics
import subprocess
import sys
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_TOKEN_FILE = "~/.config/whoop/token"
KEYCHAIN_SERVICE = "whoop-api-token"
USER_AGENT = "openstrap-coach-cli/1.0"


class CliError(Exception):
    """Base user-facing CLI error."""


class TokenPermissionError(CliError):
    """Raised when the local token file has overly permissive POSIX permissions."""


class TokenNotFoundError(CliError):
    """Raised when no API token is found and --ambient-tailscale is not enabled."""


class ApiRequestError(CliError):
    """Raised when an HTTP GET request fails or returns a non-2xx response."""


def redact_secret(text: str, token: str | None) -> str:
    """Ensure the bearer token never leaks into stdout or stderr."""
    if not token:
        return text
    return text.replace(token, "[REDACTED]")


def _read_keychain_token(
    *,
    service: str = KEYCHAIN_SERVICE,
    platform: str | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> str | None:
    active_platform = sys.platform if platform is None else platform
    if active_platform != "darwin":
        return None
    try:
        proc = runner(
            ["security", "find-generic-password", "-s", service, "-w"],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    token = (proc.stdout or "").strip()
    return token or None


def _read_token_file(path: Path) -> str | None:
    if not path.exists() and not path.is_symlink():
        return None
    try:
        st = path.stat()
    except OSError as exc:
        raise CliError(f"Cannot inspect token file '{path}': {exc}") from exc
    if not stat.S_ISREG(st.st_mode):
        raise CliError(f"Token path '{path}' is not a regular file.")
    mode = stat.S_IMODE(st.st_mode)
    if (mode & 0o077) != 0:
        raise TokenPermissionError(
            f"Refusing to read token file '{path}' with insecure permissions "
            f"(mode 0o{mode:03o}). Restrict permissions first: chmod 600 {path}"
        )
    try:
        token = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise CliError(f"Cannot read token file '{path}': {exc}") from exc
    return token or None


def resolve_token(
    *,
    ambient_tailscale: bool = False,
    env: dict[str, str] | None = None,
    platform: str | None = None,
    keychain_runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> str | None:
    """Resolve API token: WHOOP_API_TOKEN -> macOS Keychain -> chmod 600 token file."""
    environ = os.environ if env is None else env

    env_token = (environ.get("WHOOP_API_TOKEN") or "").strip()
    if env_token:
        return env_token

    keychain_token = _read_keychain_token(platform=platform, runner=keychain_runner)
    if keychain_token:
        return keychain_token

    token_file_raw = (environ.get("WHOOP_TOKEN_FILE") or "").strip() or DEFAULT_TOKEN_FILE
    token_path = Path(token_file_raw).expanduser()
    file_token = _read_token_file(token_path)
    if file_token:
        return file_token

    if ambient_tailscale:
        return None

    raise TokenNotFoundError(
        "No API token found. Configure one of:\n"
        f"  1. macOS Keychain: security add-generic-password -U -a \"$USER\" -s {KEYCHAIN_SERVICE} -w\n"
        "  2. Token file (0600): mkdir -p ~/.config/whoop && chmod 700 ~/.config/whoop "
        "&& chmod 600 ~/.config/whoop/token\n"
        "  3. Environment: export WHOOP_API_TOKEN=<token>\n"
        "  Or pass --ambient-tailscale when relying on Tailscale ambient auth on the tailnet."
    )


def _validate_base_url(base_url: str | None) -> str:
    if not base_url or not base_url.strip():
        raise CliError(
            "No backend URL configured. Pass --base-url or set WHOOP_API_BASE_URL."
        )
    cleaned = base_url.strip().rstrip("/")
    parsed = urllib.parse.urlsplit(cleaned)
    if parsed.scheme not in ("https", "http") or not parsed.netloc:
        raise CliError(
            f"Invalid --base-url '{base_url}': expected an http:// or https:// URL."
        )
    return cleaned


def http_get(
    url: str,
    *,
    token: str | None,
    accept: str,
    timeout: float,
    opener: Callable[..., Any] = urllib.request.urlopen,
) -> tuple[str, str]:
    """Perform a strictly read-only HTTP GET and return `(body_text, content_type)`."""
    headers = {
        "Accept": accept,
        "User-Agent": USER_AGENT,
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with opener(req, timeout=timeout) as resp:
            raw_bytes = resp.read()
            content_type = resp.headers.get("Content-Type", "") if resp.headers else ""
            return raw_bytes.decode("utf-8", errors="replace"), content_type
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            err_bytes = exc.read()
            if err_bytes:
                detail = err_bytes.decode("utf-8", errors="replace").strip()[:300]
        except Exception:
            detail = ""
        hint = ""
        if exc.code in (401, 403):
            hint = " (check token or Tailscale ambient auth)"
        msg = f"HTTP {exc.code} {exc.reason} for GET {url}{hint}"
        if detail:
            msg = f"{msg}: {detail}"
        raise ApiRequestError(redact_secret(msg, token)) from None
    except urllib.error.URLError as exc:
        msg = (
            f"Network error for GET {url}: {exc.reason} "
            "(verify Tailscale is connected and backend is reachable)"
        )
        raise ApiRequestError(redact_secret(msg, token)) from None
    except (TimeoutError, OSError) as exc:
        msg = f"Request failed for GET {url}: {exc}"
        raise ApiRequestError(redact_secret(msg, token)) from None


def _get_json(
    url: str,
    *,
    token: str | None,
    timeout: float,
    opener: Callable[..., Any] = urllib.request.urlopen,
) -> dict[str, Any]:
    body, _ = http_get(
        url,
        token=token,
        accept="application/json",
        timeout=timeout,
        opener=opener,
    )
    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        raise ApiRequestError(
            redact_secret(f"Invalid JSON response from GET {url}: {exc}", token)
        ) from None
    if not isinstance(data, dict):
        raise ApiRequestError(f"Unexpected non-object JSON payload from GET {url}.")
    return data


def discover_device_id(
    base_url: str,
    *,
    token: str | None,
    timeout: float,
    opener: Callable[..., Any] = urllib.request.urlopen,
) -> str:
    """Auto-discover device_id via GET /v1/devices when exactly 1 device exists."""
    url = f"{base_url}/v1/devices"
    payload = _get_json(url, token=token, timeout=timeout, opener=opener)
    items = payload.get("items")
    if not isinstance(items, list) or not items:
        raise CliError(
            "No devices registered on the backend. Ingest data first or pass --device-id."
        )
    device_ids = [
        str(item["device_id"])
        for item in items
        if isinstance(item, dict) and item.get("device_id")
    ]
    if len(device_ids) == 1:
        return device_ids[0]
    if not device_ids:
        raise CliError("GET /v1/devices returned items without a valid device_id.")
    listing = ", ".join(device_ids)
    raise CliError(
        f"Multiple devices registered ({len(device_ids)}): {listing}. "
        "Specify --device-id or set WHOOP_DEVICE_ID."
    )


def fetch_coach_brief(
    base_url: str,
    *,
    device_id: str,
    days: int,
    output_format: str,
    token: str | None,
    timeout: float,
    opener: Callable[..., Any] = urllib.request.urlopen,
) -> str:
    """Fetch GET /v1/coach/brief in markdown or json format."""
    query = urllib.parse.urlencode(
        {"device_id": device_id, "days": days, "format": output_format}
    )
    url = f"{base_url}/v1/coach/brief?{query}"
    if output_format == "json":
        data = _get_json(url, token=token, timeout=timeout, opener=opener)
        return json.dumps(data, indent=2)
    body, _ = http_get(
        url,
        token=token,
        accept="text/markdown, text/plain",
        timeout=timeout,
        opener=opener,
    )
    return body


def _parse_iso_dt(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _round_opt(value: float | int | None, ndigits: int = 1) -> float | None:
    if value is None:
        return None
    return round(float(value), ndigits)


def _normalize_zones(raw_zones: Any) -> dict[str, float]:
    if not isinstance(raw_zones, dict):
        return {}
    out: dict[str, float] = {}
    for idx in range(6):
        for key in (str(idx), f"z{idx}", f"Z{idx}"):
            if key in raw_zones and raw_zones[key] is not None:
                out[f"Z{idx}"] = round(float(raw_zones[key]), 2)
                break
    return out


def summarize_workout_series(payload: dict[str, Any]) -> dict[str, Any]:
    """Compress raw 1 Hz workout series into a token-efficient coaching summary."""
    wk = payload.get("workout") if isinstance(payload.get("workout"), dict) else {}
    samples = payload.get("samples") if isinstance(payload.get("samples"), list) else []

    workout_samples = [
        s
        for s in samples
        if isinstance(s, dict) and s.get("phase") == "workout" and s.get("bpm") is not None
    ]
    recovery_samples = [
        s
        for s in samples
        if isinstance(s, dict) and s.get("phase") == "recovery" and s.get("bpm") is not None
    ]

    start_dt = _parse_iso_dt(wk.get("start_ts"))
    end_dt = _parse_iso_dt(wk.get("end_ts"))
    wall_duration_s = (
        max(0, int((end_dt - start_dt).total_seconds()))
        if start_dt is not None and end_dt is not None
        else 0
    )
    active_duration_s = wk.get("active_duration_s")
    if isinstance(active_duration_s, int) and active_duration_s > 0:
        eff_duration_s = (
            min(active_duration_s, wall_duration_s)
            if wall_duration_s > 0
            else active_duration_s
        )
    else:
        eff_duration_s = wall_duration_s

    wk_bpms = [float(s["bpm"]) for s in workout_samples]
    rec_bpms = [float(s["bpm"]) for s in recovery_samples]

    avg_hr = wk.get("avg_hr")
    if avg_hr is None and wk_bpms:
        avg_hr = sum(wk_bpms) / len(wk_bpms)
    peak_hr = wk.get("peak_hr")
    if peak_hr is None and wk_bpms:
        peak_hr = int(round(max(wk_bpms)))
    min_hr = int(round(min(wk_bpms))) if wk_bpms else None
    hr_coverage_pct = (
        round(min(100.0, 100.0 * len(wk_bpms) / max(1, wall_duration_s)), 1)
        if wall_duration_s > 0
        else None
    )

    end_elapsed_s = (
        wall_duration_s
        if wall_duration_s > 0
        else max((int(s.get("elapsed_s", 0)) for s in workout_samples), default=0)
    )
    end_window_bpms = [
        float(s["bpm"])
        for s in workout_samples
        if s.get("elapsed_s") is not None
        and end_elapsed_s - 10 <= int(s["elapsed_s"]) <= end_elapsed_s
    ]
    end_hr_bpm = round(statistics.median(end_window_bpms), 1) if end_window_bpms else None

    post_window_s = int(payload.get("post_window_s") or 0)
    checkpoints: list[dict[str, Any]] = []
    for offset_s in (30, 60, 90, 120, 180):
        if offset_s > post_window_s:
            continue
        target_elapsed = end_elapsed_s + offset_s
        win_bpms = [
            float(s["bpm"])
            for s in recovery_samples
            if s.get("elapsed_s") is not None
            and abs(int(s["elapsed_s"]) - target_elapsed) <= 5
        ]
        if win_bpms:
            med_bpm = round(statistics.median(win_bpms), 1)
            delta_drop = round(end_hr_bpm - med_bpm, 1) if end_hr_bpm is not None else None
            checkpoints.append(
                {
                    "offset_s": offset_s,
                    "bpm": med_bpm,
                    "drop_from_end_bpm": delta_drop,
                    "samples_in_window": len(win_bpms),
                }
            )

    return {
        "workout_id": wk.get("workout_id"),
        "device_id": payload.get("device_id"),
        "formula_version": payload.get("formula_version"),
        "category": wk.get("category"),
        "start_ts": wk.get("start_ts"),
        "end_ts": wk.get("end_ts"),
        "duration_min": round(eff_duration_s / 60.0, 2) if eff_duration_s > 0 else 0.0,
        "active_duration_s": active_duration_s,
        "recovery_protocol": wk.get("recovery_protocol", "unknown"),
        "tags": list(wk.get("tags") or []),
        "notes": wk.get("notes"),
        "hr_stats": {
            "avg_hr_bpm": _round_opt(avg_hr, 1),
            "min_hr_bpm": min_hr,
            "peak_hr_bpm": int(peak_hr) if peak_hr is not None else None,
            "robust_peak_hr_bpm": _round_opt(wk.get("robust_peak_hr"), 1),
            "hrmax_used_bpm": _round_opt(wk.get("hrmax_used"), 1),
            "workout_sample_count": len(workout_samples),
            "recovery_sample_count": len(recovery_samples),
            "total_sample_count": int(payload.get("sample_count") or len(samples)),
            "hr_coverage_pct": hr_coverage_pct,
        },
        "load": {
            "strain": _round_opt(wk.get("strain"), 2),
            "trimp": _round_opt(wk.get("trimp"), 1),
            "srpe": wk.get("srpe"),
            "srpe_load_au": _round_opt(wk.get("srpe_load"), 1),
            "hybrid_load": _round_opt(wk.get("hybrid_load"), 1),
            "time_above_85_hrmax_s": wk.get("time_above_85_hrmax_s"),
        },
        "zone_time_pct": _normalize_zones(wk.get("zone_time_pct")),
        "recovery_curve": {
            "post_window_s": post_window_s,
            "end_hr_bpm": end_hr_bpm,
            "hrr_1min_bpm": _round_opt(wk.get("hrr_1min"), 1),
            "hrr_2min_bpm": _round_opt(wk.get("hrr_2min"), 1),
            "min_recovery_hr_bpm": round(min(rec_bpms), 1) if rec_bpms else None,
            "max_recovery_hr_bpm": round(max(rec_bpms), 1) if rec_bpms else None,
            "checkpoints": checkpoints,
        },
    }


def _fmt(val: Any, suffix: str = "") -> str:
    if val is None:
        return "—"
    return f"{val}{suffix}"


def _md_escape(val: Any) -> str:
    if val is None:
        return "—"
    text = str(val).replace("|", "\\|").replace("\r\n", " ").replace("\n", " ").strip()
    return text or "—"


def render_workout_summary_markdown(summary: dict[str, Any]) -> str:
    """Render a compact Markdown deep-dive for a single workout session."""
    hr = summary["hr_stats"]
    load = summary["load"]
    zones = summary["zone_time_pct"]
    rec = summary["recovery_curve"]

    tags = ", ".join(summary.get("tags") or []) or "—"
    lines: list[str] = [
        f"# OpenStrap Workout Deep-Dive — `{summary.get('category') or 'unknown'}` (`{summary.get('workout_id') or '—'}`)",
        "",
        f"- **Device:** `{summary.get('device_id') or '—'}` | **Formula:** `{summary.get('formula_version') or '—'}`",
        f"- **Window:** `{summary.get('start_ts') or '—'}` → `{summary.get('end_ts') or '—'}` (`{summary.get('duration_min', 0)} min`)",
        f"- **Recovery protocol:** `{summary.get('recovery_protocol') or 'unknown'}` | **Tags:** {_md_escape(tags)}",
    ]
    if summary.get("notes"):
        lines.append(f"- **Notes:** {_md_escape(summary['notes'])}")

    lines.extend(
        [
            "",
            "## HR & Load Summary",
            "| Metric | Value |",
            "|---|---:|",
            f"| Avg / Min / Peak HR | {_fmt(hr['avg_hr_bpm'])} / {_fmt(hr['min_hr_bpm'])} / {_fmt(hr['peak_hr_bpm'])} bpm |",
            f"| Robust 30s Peak HR | {_fmt(hr['robust_peak_hr_bpm'], ' bpm')} |",
            f"| HRmax Used | {_fmt(hr['hrmax_used_bpm'], ' bpm')} |",
            f"| HR Samples / Coverage | {hr['workout_sample_count']} workout (+{hr['recovery_sample_count']} recovery) / {_fmt(hr['hr_coverage_pct'], '%')} |",
            f"| Strain (0–21) | {_fmt(load['strain'])} |",
            f"| TRIMP (Edwards) | {_fmt(load['trimp'], ' AU')} |",
            f"| sRPE / sRPE Load | {_fmt(load['srpe'])} / {_fmt(load['srpe_load_au'], ' AU')} |",
            f"| Hybrid Load | {_fmt(load['hybrid_load'], ' AU')} |",
            f"| Time ≥85% HRmax | {_fmt(load['time_above_85_hrmax_s'], ' s')} |",
            "",
            "## HR Zones (%HRmax)",
        ]
    )

    if zones:
        headers = " | ".join(zones.keys())
        sep = " | ".join("---:" for _ in zones)
        vals = " | ".join(f"{v:.1f}%" for v in zones.values())
        lines.extend([f"| {headers} |", f"| {sep} |", f"| {vals} |"])
    else:
        lines.append("_No HR zone distribution available._")

    lines.extend(
        [
            "",
            f"## Post-Workout Recovery Curve (+{rec['post_window_s']}s)",
            (
                f"- **HRR 1' / 2':** `{_fmt(rec['hrr_1min_bpm'], ' bpm')}` / "
                f"`{_fmt(rec['hrr_2min_bpm'], ' bpm')}` "
                f"(positive = bpm drop; protocol: `{summary.get('recovery_protocol') or 'unknown'}`)"
            ),
            (
                f"- **End-of-workout HR (last 10s median):** `{_fmt(rec['end_hr_bpm'], ' bpm')}` | "
                f"**Post-window range:** `{_fmt(rec['min_recovery_hr_bpm'])}–{_fmt(rec['max_recovery_hr_bpm'])} bpm`"
            ),
        ]
    )

    checkpoints = rec.get("checkpoints") or []
    if checkpoints:
        lines.extend(
            [
                "",
                "| Post Offset | HR (bpm) | Drop vs End (bpm) | Samples (±5s) |",
                "|---|---:|---:|---:|",
            ]
        )
        for cp in checkpoints:
            drop_val = cp["drop_from_end_bpm"]
            drop_str = f"{drop_val:+.1f}" if drop_val is not None else "—"
            lines.append(
                f"| +{cp['offset_s']}s | {cp['bpm']:.1f} | {drop_str} | {cp['samples_in_window']} |"
            )
    else:
        lines.append("_No post-workout HR recovery samples available in window._")

    lines.append("")
    return "\n".join(lines)


def fetch_workout_series(
    base_url: str,
    *,
    workout_id: str,
    device_id: str | None,
    post_window_s: int,
    output_format: str,
    token: str | None,
    timeout: float,
    opener: Callable[..., Any] = urllib.request.urlopen,
) -> str:
    """Fetch GET /v1/workouts/{workout_id}/series and render compact summary."""
    params: dict[str, Any] = {"post_window_s": post_window_s}
    if device_id:
        params["device_id"] = device_id
    encoded_id = urllib.parse.quote(workout_id, safe="")
    url = f"{base_url}/v1/workouts/{encoded_id}/series?{urllib.parse.urlencode(params)}"
    payload = _get_json(url, token=token, timeout=timeout, opener=opener)
    summary = summarize_workout_series(payload)
    if output_format == "json":
        return json.dumps(summary, indent=2)
    return render_workout_summary_markdown(summary)


def _int_range(min_val: int, max_val: int) -> Callable[[str], int]:
    def _parse(raw: str) -> int:
        try:
            value = int(raw)
        except ValueError as exc:
            raise argparse.ArgumentTypeError(f"Expected integer, got '{raw}'") from exc
        if value < min_val or value > max_val:
            raise argparse.ArgumentTypeError(
                f"Value must be between {min_val} and {max_val}, got {value}"
            )
        return value

    return _parse


def _positive_float(raw: str) -> float:
    try:
        value = float(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Expected number, got '{raw}'") from exc
    if value <= 0:
        raise argparse.ArgumentTypeError(f"Timeout must be > 0, got {value}")
    return value


def build_parser(env: dict[str, str] | None = None) -> argparse.ArgumentParser:
    environ = os.environ if env is None else env
    parser = argparse.ArgumentParser(
        prog="coach_cli.py",
        description=(
            "Read-only Personal Trainer CLI for querying the OpenStrap backend "
            "(coach brief or single-workout HR/HRR deep-dive)."
        ),
    )
    parser.add_argument(
        "--base-url",
        default=(environ.get("WHOOP_API_BASE_URL") or "").strip() or None,
        help="Backend base URL (required via --base-url or WHOOP_API_BASE_URL).",
    )
    parser.add_argument(
        "--device-id",
        default=(environ.get("WHOOP_DEVICE_ID") or "").strip() or None,
        help="Target device_id (default: WHOOP_DEVICE_ID, or auto-discovered if 1 device).",
    )
    parser.add_argument(
        "--days",
        type=_int_range(1, 90),
        default=14,
        help="Coach brief lookback window in days (1..90, default: 14).",
    )
    parser.add_argument(
        "--format",
        choices=("markdown", "json"),
        default="markdown",
        help="Output format: markdown (default) or json.",
    )
    parser.add_argument(
        "--workout-id",
        default=None,
        help="Optional workout_id to fetch GET /v1/workouts/{id}/series summary instead of brief.",
    )
    parser.add_argument(
        "--post-window-s",
        type=_int_range(0, 600),
        default=180,
        help="Post-workout HR recovery window in seconds (0..600, default: 180; used with --workout-id).",
    )
    parser.add_argument(
        "--ambient-tailscale",
        action="store_true",
        help="Allow GET without Bearer header when relying on Tailscale ambient auth.",
    )
    parser.add_argument(
        "--timeout",
        type=_positive_float,
        default=15.0,
        help="HTTP request timeout in seconds (default: 15.0).",
    )
    return parser


def main(
    argv: list[str] | None = None,
    *,
    env: dict[str, str] | None = None,
    opener: Callable[..., Any] = urllib.request.urlopen,
    keychain_runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    platform: str | None = None,
) -> int:
    parser = build_parser(env=env)
    args = parser.parse_args(argv)

    token: str | None = None
    try:
        base_url = _validate_base_url(args.base_url)
        token = resolve_token(
            ambient_tailscale=bool(args.ambient_tailscale),
            env=env,
            platform=platform,
            keychain_runner=keychain_runner,
        )

        if args.workout_id:
            output = fetch_workout_series(
                base_url,
                workout_id=args.workout_id,
                device_id=args.device_id,
                post_window_s=args.post_window_s,
                output_format=args.format,
                token=token,
                timeout=args.timeout,
                opener=opener,
            )
        else:
            device_id = args.device_id or discover_device_id(
                base_url,
                token=token,
                timeout=args.timeout,
                opener=opener,
            )
            output = fetch_coach_brief(
                base_url,
                device_id=device_id,
                days=args.days,
                output_format=args.format,
                token=token,
                timeout=args.timeout,
                opener=opener,
            )
    except CliError as exc:
        print(f"Error: {redact_secret(str(exc), token)}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"Unexpected error: {redact_secret(str(exc), token)}", file=sys.stderr)
        return 1

    if output and not output.endswith("\n"):
        print(output)
    else:
        sys.stdout.write(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
