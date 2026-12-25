"""AI Coach brief (JSON / Markdown) and safe JSON/CSV data export builders."""
from __future__ import annotations

import csv
from datetime import date, datetime, timedelta, timezone
import io
import re
from typing import Sequence

from pydantic import BaseModel, Field

from .analysis import FORMULA_VERSION
from .models import (
    BaselineItemResponse,
    DailyMetricsItemResponse,
    DailyWorkoutSummaryResponse,
)
from .store import StoreProtocol, resolve_local_day

EXPORT_DAILY_LIMIT = 3650
EXPORT_WORKOUTS_LIMIT = 5000

_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_CANONICAL_BASELINE_METRICS: tuple[tuple[str, str], ...] = (
    ("ln_rmssd", "ln(ms)"),
    ("rhr", "bpm"),
    ("efficiency_spt", "%"),
)
_OPTIONAL_BASELINE_METRICS: tuple[tuple[str, str], ...] = (
    ("resp_rate", "bpm"),
    ("skin_temp", "raw ADC"),
)

DAILY_UNITS: dict[str, str] = {
    "resting_hr_bpm": "bpm",
    "avg_hrv_ms": "ms",
    "ln_rmssd": "ln(ms)",
    "recovery_pct": "% (0-100)",
    "total_sleep_min": "min",
    "spt_min": "min",
    "sleep_efficiency_pct": "%",
    "deep_sleep_min": "min",
    "rem_sleep_min": "min",
    "light_sleep_min": "min",
    "waso_min": "min",
    "sleep_target_min": "min",
    "sleep_performance_pct": "%",
    "sri": "0-100",
    "social_jetlag_min": "min",
    "strain": "0-21",
    "trimp": "Edwards AU",
    "hybrid_load": "AU",
    "srpe_load_au": "AU (sRPE * min)",
    "worn_pct": "%",
    "rr_coverage_pct": "%",
    "sleep_coverage_pct": "%",
    "resp_rate_bpm": "bpm",
    "skin_temp_dev_z": "z-score",
    "calories_kcal": "kcal",
    "hybrid_steps": "steps",
    "spo2_pct": "% (observational, unvalidated)",
    "spo2_status": "status",
    "hrmax_used": "bpm",
}

# Coach brief units deliberately exclude SpO2: unvalidated SpO2 must never reach the AI PT.
COACH_BRIEF_UNITS: dict[str, str] = {
    k: v for k, v in DAILY_UNITS.items() if k not in ("spo2_pct", "spo2_status")
}

WORKOUT_UNITS: dict[str, str] = {
    "active_duration_s": "s",
    "duration_min": "min",
    "avg_hr_bpm": "bpm",
    "peak_hr_bpm": "bpm",
    "robust_peak_hr_bpm": "bpm",
    "hrmax_used": "bpm",
    "zone_time_pct": "% (Z0-Z5)",
    "trimp": "Edwards AU",
    "strain": "0-21",
    "srpe": "1-10",
    "srpe_load_au": "AU (sRPE * min)",
    "hybrid_load": "AU",
    "hrr_1min_bpm": "bpm drop",
    "hrr_2min_bpm": "bpm drop",
    "time_above_85_hrmax_s": "s",
    "calories_kcal": "kcal",
}


# ── Pydantic Models ───────────────────────────────────────────────────────────


class CoachBriefProfile(BaseModel):
    effective_from: date | None = None
    hrmax_override: float | None = None
    hrmax_used: float | None = None
    sleep_target_min: int | None = None
    height_cm: float | None = None
    weight_kg: float | None = None
    sex: str | None = None


class CoachBriefBaseline(BaseModel):
    metric_id: str
    unit: str
    day: date | None = None
    ewma_mean: float | None = None
    mad_sigma: float | None = None
    valid_nights: int = 0
    days_since_last: int | None = None
    confidence: str = "calibrating"
    stale: bool = False
    latest_day: date | None = None
    latest_value: float | None = None
    delta: float | None = None
    z_score: float | None = None


class CoachBriefDailyItem(BaseModel):
    day: date
    resting_hr_bpm: float | None = None
    avg_hrv_ms: float | None = None
    ln_rmssd: float | None = None
    recovery_pct: float | None = None
    recovery_band: str | None = None
    total_sleep_min: float | None = None
    sleep_efficiency_pct: float | None = None
    deep_sleep_min: float | None = None
    rem_sleep_min: float | None = None
    light_sleep_min: float | None = None
    waso_min: float | None = None
    sri: float | None = None
    social_jetlag_min: float | None = None
    strain: float | None = None
    trimp: float | None = None
    hybrid_load: float | None = None
    srpe_load_au: float | None = None
    confidence: str | None = None
    calibrating: bool = False
    provisional: bool = False
    baseline_stale: bool = False
    worn_pct: float | None = None
    rr_coverage_pct: float | None = None
    sleep_coverage_pct: float | None = None
    resp_rate_bpm: float | None = None
    skin_temp_dev_z: float | None = None
    calories_kcal: float | None = None
    hybrid_steps: int | None = None


class CoachBriefWorkoutItem(BaseModel):
    workout_id: str
    day: date
    category: str
    start_ts: datetime
    end_ts: datetime
    active_duration_s: int | None = None
    duration_min: float
    avg_hr_bpm: float | None = None
    peak_hr_bpm: int | None = None
    zone_time_pct: dict[str, float] = Field(default_factory=dict)
    trimp: float | None = None
    strain: float | None = None
    srpe: int | None = None
    srpe_load_au: float | None = None
    hybrid_load: float | None = None
    hrr_1min_bpm: float | None = None
    hrr_2min_bpm: float | None = None
    time_above_85_hrmax_s: int | None = None
    calories_kcal: float | None = None
    recovery_protocol: str = "unknown"
    tags: list[str] = Field(default_factory=list)
    notes: str | None = None


class CoachBriefResponse(BaseModel):
    generated_at: datetime
    device_id: str
    formula_version: str
    window_days: int
    start_day: date
    end_day: date
    days_present: int
    workouts_count: int
    units: dict[str, str]
    profile: CoachBriefProfile
    baselines: dict[str, CoachBriefBaseline]
    daily: list[CoachBriefDailyItem]
    workouts: list[CoachBriefWorkoutItem]


class DailyExportItem(CoachBriefDailyItem):
    device_id: str
    formula_version: str
    tz_offset_min: int | None = None
    sleep_target_min: int | None = None
    sleep_performance_pct: float | None = None
    spt_min: float | None = None
    disturbances: int | None = None
    hrmax_used: float | None = None
    workouts_count: int = 0
    steps_coremotion: int | None = None
    steps_whoop_aux: int | None = None
    spo2_pct: float | None = None
    spo2_status: str | None = None


class DailyExportResponse(BaseModel):
    exported_at: datetime
    device_id: str
    formula_version: str
    start_day: date | None = None
    end_day: date | None = None
    count: int
    units: dict[str, str]
    items: list[DailyExportItem]


class WorkoutExportItem(CoachBriefWorkoutItem):
    device_id: str
    formula_version: str
    tz_offset_min: int | None = None
    robust_peak_hr_bpm: float | None = None
    hrmax_used: float | None = None


class WorkoutExportResponse(BaseModel):
    exported_at: datetime
    device_id: str
    formula_version: str
    start_day: date | None = None
    end_day: date | None = None
    category: str | None = None
    tag: str | None = None
    count: int
    units: dict[str, str]
    items: list[WorkoutExportItem]


# ── Formatting & Security Helpers ─────────────────────────────────────────────


def _round_opt(val: float | None, ndigits: int = 2) -> float | None:
    if val is None:
        return None
    return round(float(val), ndigits)


def sanitize_filename_token(value: str, fallback: str = "export", max_len: int = 64) -> str:
    """Sanitize a filename segment to strictly `[A-Za-z0-9._-]` without path traversal."""
    cleaned = _SAFE_FILENAME_RE.sub("_", value)
    while ".." in cleaned:
        cleaned = cleaned.replace("..", "_")
    cleaned = cleaned.strip("._-")
    return cleaned[:max_len] or fallback


def build_attachment_filename(
    kind: str,
    device_id: str,
    ext: str,
    start_day: date | None = None,
    end_day: date | None = None,
) -> str:
    safe_kind = sanitize_filename_token(kind, fallback="export", max_len=24)
    safe_dev = sanitize_filename_token(device_id, fallback="device", max_len=48)
    safe_ext = sanitize_filename_token(ext, fallback="txt", max_len=8)
    parts = ["openstrap", safe_kind, safe_dev]
    if start_day is not None:
        parts.append(start_day.isoformat())
    if end_day is not None:
        parts.append(end_day.isoformat())
    return f"{'_'.join(parts)}.{safe_ext}"


def content_disposition_header(filename: str) -> dict[str, str]:
    safe_name = sanitize_filename_token(filename, fallback="export.dat", max_len=128)
    return {"Content-Disposition": f'attachment; filename="{safe_name}"'}


def neutralize_csv_text(value: str | None) -> str:
    """Neutralize spreadsheet formula injection on free-text CSV cells by prefixing `'`.

    Guards leading `=`, `+`, `-`, `@`, `\\t`, and `\\r` (both raw and after leading whitespace).
    Must NEVER be called on numeric columns.
    """
    if value is None:
        return ""
    text = str(value)
    if not text:
        return ""
    stripped = text.lstrip(" \t\r\n")
    if text[0] in _CSV_FORMULA_PREFIXES or (stripped and stripped[0] in _CSV_FORMULA_PREFIXES):
        return "'" + text
    return text


def neutralize_csv_tags(tags: Sequence[str]) -> str:
    """Serialize workout tags for CSV while neutralizing any formula-prefixed tag."""
    if not tags:
        return ""
    safe_tags = [neutralize_csv_text(str(tag)) for tag in tags]
    return neutralize_csv_text("; ".join(safe_tags))


def _csv_num(value: int | float | None, ndigits: int | None = None) -> str:
    """Format numeric CSV cells cleanly without ever adding formula-escape prefixes."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    num = float(value)
    if ndigits is not None:
        num = round(num, ndigits)
    return str(num)


def _csv_bool(value: bool | None) -> str:
    if value is None:
        return ""
    return "true" if value else "false"


def _workout_duration_min(wk: DailyWorkoutSummaryResponse) -> float:
    wall_s = max(0.0, (wk.end_ts - wk.start_ts).total_seconds())
    if wk.active_duration_s is not None and wk.active_duration_s > 0:
        eff_s = min(float(wk.active_duration_s), wall_s) if wall_s > 0 else float(wk.active_duration_s)
    else:
        eff_s = wall_s
    return round(eff_s / 60.0, 2)


def _zone_pct_value(zone_time_pct: dict[str, float], zone_idx: int) -> float | None:
    if not zone_time_pct:
        return None
    for key in (str(zone_idx), f"z{zone_idx}", f"Z{zone_idx}"):
        if key in zone_time_pct and zone_time_pct[key] is not None:
            return round(float(zone_time_pct[key]), 2)
    return None


def _daily_item_to_brief(item: DailyMetricsItemResponse) -> CoachBriefDailyItem:
    return CoachBriefDailyItem(
        day=item.day,
        resting_hr_bpm=_round_opt(item.resting_hr, 2),
        avg_hrv_ms=_round_opt(item.avg_hrv, 2),
        ln_rmssd=_round_opt(item.ln_rmssd, 4),
        recovery_pct=_round_opt(item.recovery, 2),
        recovery_band=item.recovery_band,
        total_sleep_min=_round_opt(item.total_sleep_min, 2),
        sleep_efficiency_pct=_round_opt(item.efficiency, 2),
        deep_sleep_min=_round_opt(item.deep_min, 2),
        rem_sleep_min=_round_opt(item.rem_min, 2),
        light_sleep_min=_round_opt(item.light_min, 2),
        waso_min=_round_opt(item.waso_min, 2),
        sri=_round_opt(item.sri, 2),
        social_jetlag_min=_round_opt(item.social_jetlag_min, 2),
        strain=_round_opt(item.strain, 2),
        trimp=_round_opt(item.trimp, 2),
        hybrid_load=_round_opt(item.hybrid_load, 2),
        srpe_load_au=_round_opt(item.srpe_load_au, 2),
        confidence=item.confidence,
        calibrating=bool(item.calibrating),
        provisional=bool(item.provisional),
        baseline_stale=bool(item.baseline_stale),
        worn_pct=_round_opt(item.worn_pct, 2),
        rr_coverage_pct=_round_opt(item.rr_coverage_pct, 2),
        sleep_coverage_pct=_round_opt(item.sleep_coverage_pct, 2),
        resp_rate_bpm=_round_opt(item.resp_rate_bpm, 2),
        skin_temp_dev_z=_round_opt(item.skin_temp_dev_z, 3),
        calories_kcal=_round_opt(item.calories_kcal, 2),
        hybrid_steps=item.hybrid_steps,
    )


def _workout_to_brief(wk: DailyWorkoutSummaryResponse) -> CoachBriefWorkoutItem:
    return CoachBriefWorkoutItem(
        workout_id=wk.workout_id,
        day=resolve_local_day(wk.start_ts, wk.tz_offset_min),
        category=wk.category,
        start_ts=wk.start_ts,
        end_ts=wk.end_ts,
        active_duration_s=wk.active_duration_s,
        duration_min=_workout_duration_min(wk),
        avg_hr_bpm=_round_opt(wk.avg_hr, 2),
        peak_hr_bpm=wk.peak_hr,
        zone_time_pct={str(k): round(float(v), 2) for k, v in (wk.zone_time_pct or {}).items()},
        trimp=_round_opt(wk.trimp, 2),
        strain=_round_opt(wk.strain, 2),
        srpe=wk.srpe,
        srpe_load_au=_round_opt(wk.srpe_load, 2),
        hybrid_load=_round_opt(wk.hybrid_load, 2),
        hrr_1min_bpm=_round_opt(wk.hrr_1min, 2),
        hrr_2min_bpm=_round_opt(wk.hrr_2min, 2),
        time_above_85_hrmax_s=wk.time_above_85_hrmax_s,
        calories_kcal=_round_opt(wk.calories_kcal, 2),
        recovery_protocol=wk.recovery_protocol,
        tags=list(wk.tags),
        notes=wk.notes,
    )


# ── AI Coach Brief Builder & Markdown Renderer ────────────────────────────────


def build_coach_brief(
    store: StoreProtocol,
    device_id: str,
    days: int = 14,
    formula_version: str | None = None,
) -> CoachBriefResponse:
    """Build a compact, high-signal AI Coach brief (zero 1 Hz HR arrays)."""
    fv = formula_version or FORMULA_VERSION
    now_utc = datetime.now(timezone.utc)

    # Anchor window to latest computed day (or latest workout day, or UTC today)
    recent_daily = store.get_daily_metrics(
        device_id=device_id,
        limit=days,
        formula_version=fv,
    )
    if recent_daily.items:
        end_day = recent_daily.items[0].day
        start_day = end_day - timedelta(days=days - 1)
        daily_items = [it for it in recent_daily.items if start_day <= it.day <= end_day]
    else:
        latest_wk_list = store.list_workouts(
            device_id=device_id,
            limit=1,
            formula_version=fv,
        )
        if latest_wk_list.items:
            wk0 = latest_wk_list.items[0]
            end_day = resolve_local_day(wk0.start_ts, wk0.tz_offset_min)
        else:
            end_day = now_utc.date()
        start_day = end_day - timedelta(days=days - 1)
        daily_items = []

    workouts_res = store.list_workouts(
        device_id=device_id,
        start_day=start_day,
        end_day=end_day,
        limit=500,
        formula_version=fv,
    )
    workout_items = workouts_res.items

    # Active profile + latest resolved hrmax_used
    profile_row = store.get_latest_user_profile(device_id)
    hrmax_used: float | None = None
    for it in daily_items:
        meta_hr = (it.metadata or {}).get("hrmax_used")
        if meta_hr is not None:
            hrmax_used = float(meta_hr)
            break
    if hrmax_used is None:
        for wk in workout_items:
            if wk.hrmax_used is not None:
                hrmax_used = float(wk.hrmax_used)
                break
    if hrmax_used is None and profile_row is not None and profile_row.hrmax_override is not None:
        hrmax_used = float(profile_row.hrmax_override)

    profile = CoachBriefProfile(
        effective_from=profile_row.effective_from if profile_row else None,
        hrmax_override=profile_row.hrmax_override if profile_row else None,
        hrmax_used=_round_opt(hrmax_used, 2),
        sleep_target_min=profile_row.sleep_target_min if profile_row else None,
        height_cm=profile_row.height_cm if profile_row else None,
        weight_kg=profile_row.weight_kg if profile_row else None,
        sex=profile_row.sex if profile_row else None,
    )

    # Latest baseline snapshot per metric + deviation vs latest observed value
    baselines_res = store.get_baselines(
        device_id=device_id,
        start_day=start_day,
        end_day=end_day,
        limit=days,
        formula_version=fv,
    )
    if not baselines_res.items:
        baselines_res = store.get_baselines(
            device_id=device_id,
            limit=1,
            formula_version=fv,
        )

    latest_snap_by_metric: dict[str, BaselineItemResponse] = {}
    for b_item in baselines_res.items:
        if b_item.metric_id not in latest_snap_by_metric:
            latest_snap_by_metric[b_item.metric_id] = b_item

    def _latest_daily_value(metric_id: str) -> tuple[date | None, float | None]:
        for it in daily_items:
            if metric_id == "ln_rmssd" and it.ln_rmssd is not None:
                return it.day, float(it.ln_rmssd)
            if metric_id == "rhr" and it.resting_hr is not None:
                return it.day, float(it.resting_hr)
            if metric_id == "efficiency_spt" and it.efficiency is not None:
                return it.day, float(it.efficiency)
            if metric_id == "resp_rate" and it.resp_rate_bpm is not None:
                return it.day, float(it.resp_rate_bpm)
            if metric_id == "skin_temp":
                raw_night = (it.metadata or {}).get("skin_temp_raw_night")
                if raw_night is not None:
                    return it.day, float(raw_night)
        return None, None

    def _make_baseline(metric_id: str, unit: str) -> CoachBriefBaseline:
        snap = latest_snap_by_metric.get(metric_id)
        latest_day, latest_val = _latest_daily_value(metric_id)
        ewma = snap.ewma_mean if snap is not None else None
        sigma = snap.mad_sigma if snap is not None else None
        delta = (latest_val - ewma) if (latest_val is not None and ewma is not None) else None
        z_score = (
            (delta / sigma)
            if (delta is not None and sigma is not None and sigma > 0.0)
            else None
        )
        nd = 4 if metric_id == "ln_rmssd" else 2
        return CoachBriefBaseline(
            metric_id=metric_id,
            unit=unit,
            day=snap.day if snap is not None else None,
            ewma_mean=_round_opt(ewma, nd),
            mad_sigma=_round_opt(sigma, nd),
            valid_nights=snap.valid_nights if snap is not None else 0,
            days_since_last=snap.days_since_last if snap is not None else None,
            confidence=snap.confidence if snap is not None else "calibrating",
            stale=snap.stale if snap is not None else False,
            latest_day=latest_day,
            latest_value=_round_opt(latest_val, nd),
            delta=_round_opt(delta, nd),
            z_score=_round_opt(z_score, 3),
        )

    baselines_out: dict[str, CoachBriefBaseline] = {}
    for metric_id, unit in _CANONICAL_BASELINE_METRICS:
        baselines_out[metric_id] = _make_baseline(metric_id, unit)
    for metric_id, unit in _OPTIONAL_BASELINE_METRICS:
        if metric_id in latest_snap_by_metric:
            baselines_out[metric_id] = _make_baseline(metric_id, unit)

    brief_daily = [_daily_item_to_brief(it) for it in daily_items]
    brief_workouts = [_workout_to_brief(wk) for wk in workout_items]

    return CoachBriefResponse(
        generated_at=now_utc,
        device_id=device_id,
        formula_version=fv,
        window_days=days,
        start_day=start_day,
        end_day=end_day,
        days_present=len(brief_daily),
        workouts_count=len(brief_workouts),
        units={**COACH_BRIEF_UNITS, **WORKOUT_UNITS},
        profile=profile,
        baselines=baselines_out,
        daily=brief_daily,
        workouts=brief_workouts,
    )


def _fmt_opt(val: float | int | None, ndigits: int = 1, signed: bool = False) -> str:
    if val is None:
        return "—"
    if isinstance(val, int) and not isinstance(val, bool):
        return f"{val:+d}" if signed else str(val)
    fmt = f"{{:{'+' if signed else ''}.{ndigits}f}}"
    return fmt.format(float(val))


def _md_cell(text: str | None) -> str:
    if not text:
        return "—"
    return str(text).replace("|", "\\|").replace("\r\n", " ").replace("\n", " ").replace("\r", " ").strip() or "—"


def render_coach_brief_markdown(brief: CoachBriefResponse) -> str:
    """Render a compact, token-efficient Markdown brief for an AI Personal Trainer."""
    lines: list[str] = [
        f"# OpenStrap Biometrics Brief — `{brief.device_id}`",
        "",
        (
            f"- **Window:** `{brief.start_day.isoformat()}` → `{brief.end_day.isoformat()}` "
            f"({brief.days_present}/{brief.window_days} days present, {brief.workouts_count} workouts)"
        ),
        f"- **Formula Version:** `{brief.formula_version}`",
        f"- **Generated (UTC):** `{brief.generated_at.strftime('%Y-%m-%dT%H:%M:%SZ')}`",
        "",
        "## Athlete Profile",
    ]

    p = brief.profile
    lines.extend(
        [
            (
                f"- **HRmax:** used `{_fmt_opt(p.hrmax_used, 1)} bpm` "
                f"(override: `{_fmt_opt(p.hrmax_override, 1)} bpm`)"
            ),
            f"- **Sleep target:** `{_fmt_opt(p.sleep_target_min, 0)} min`",
            (
                f"- **Anthropometrics:** sex `{p.sex or '—'}`, "
                f"height `{_fmt_opt(p.height_cm, 1)} cm`, "
                f"weight `{_fmt_opt(p.weight_kg, 1)} kg` "
                f"(effective `{p.effective_from.isoformat() if p.effective_from else '—'}`)"
            ),
            "",
            "## Personal Baselines (EWMA ± MAD)",
            "| Metric | Unit | Baseline | MAD σ | Latest | Δ | z-score | Valid Nights | Confidence | Stale |",
            "|---|---|---:|---:|---:|---:|---:|---:|---|---|",
        ]
    )

    for metric_id in [m for m, _ in _CANONICAL_BASELINE_METRICS] + [
        m for m, _ in _OPTIONAL_BASELINE_METRICS if m in brief.baselines
    ]:
        b = brief.baselines[metric_id]
        nd = 3 if metric_id == "ln_rmssd" else 1
        lines.append(
            "| "
            + " | ".join(
                [
                    f"`{b.metric_id}`",
                    b.unit,
                    _fmt_opt(b.ewma_mean, nd),
                    _fmt_opt(b.mad_sigma, nd),
                    _fmt_opt(b.latest_value, nd),
                    _fmt_opt(b.delta, nd, signed=True),
                    _fmt_opt(b.z_score, 2, signed=True),
                    str(b.valid_nights),
                    b.confidence,
                    "yes" if b.stale else "no",
                ]
            )
            + " |"
        )

    lines.extend(["", "## Daily Summary (Most Recent First)"])
    if not brief.daily:
        lines.append("_No daily metrics computed in this window._")
    else:
        has_steps = any(d.hybrid_steps is not None for d in brief.daily)
        if has_steps:
            lines.extend(
                [
                    "| Day | Rec % | Band | RHR bpm | Resp bpm | HRV ms | lnRMSSD | Skin Δz | Sleep min | Eff % | Deep/REM/Light/WASO min | SRI | SJL min | Strain | TRIMP | Hybrid AU | sRPE AU | kcal | Steps | QC (conf / flags / worn / RR / sleep %) |",
                    "|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---|",
                ]
            )
        else:
            lines.extend(
                [
                    "| Day | Rec % | Band | RHR bpm | Resp bpm | HRV ms | lnRMSSD | Skin Δz | Sleep min | Eff % | Deep/REM/Light/WASO min | SRI | SJL min | Strain | TRIMP | Hybrid AU | sRPE AU | kcal | QC (conf / flags / worn / RR / sleep %) |",
                    "|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---|",
                ]
            )
        for d in brief.daily:
            stages_str = (
                f"{_fmt_opt(d.deep_sleep_min, 0)}/{_fmt_opt(d.rem_sleep_min, 0)}/"
                f"{_fmt_opt(d.light_sleep_min, 0)}/{_fmt_opt(d.waso_min, 0)}"
            )
            flags: list[str] = []
            if d.calibrating:
                flags.append("calibrating")
            if d.provisional:
                flags.append("provisional")
            if d.baseline_stale:
                flags.append("stale")
            flags_txt = ",".join(flags) if flags else "ok"
            qc_str = (
                f"{d.confidence or '—'} [{flags_txt}] "
                f"w:{_fmt_opt(d.worn_pct, 0)}% rr:{_fmt_opt(d.rr_coverage_pct, 0)}% slp:{_fmt_opt(d.sleep_coverage_pct, 0)}%"
            )
            row_cells = [
                d.day.isoformat(),
                _fmt_opt(d.recovery_pct, 1),
                d.recovery_band or "—",
                _fmt_opt(d.resting_hr_bpm, 1),
                _fmt_opt(d.resp_rate_bpm, 1),
                _fmt_opt(d.avg_hrv_ms, 1),
                _fmt_opt(d.ln_rmssd, 3),
                _fmt_opt(d.skin_temp_dev_z, 2, signed=True),
                _fmt_opt(d.total_sleep_min, 0),
                _fmt_opt(d.sleep_efficiency_pct, 1),
                stages_str,
                _fmt_opt(d.sri, 1),
                _fmt_opt(d.social_jetlag_min, 1),
                _fmt_opt(d.strain, 1),
                _fmt_opt(d.trimp, 1),
                _fmt_opt(d.hybrid_load, 1),
                _fmt_opt(d.srpe_load_au, 0),
                _fmt_opt(d.calories_kcal, 0),
            ]
            if has_steps:
                row_cells.append(_fmt_opt(d.hybrid_steps, 0))
            row_cells.append(qc_str)
            lines.append("| " + " | ".join(row_cells) + " |")

    lines.extend(["", "## Workouts"])
    if not brief.workouts:
        lines.append("_No workouts logged in this window._")
    else:
        lines.extend(
            [
                "| Day | Category | Dur min | Avg/Peak HR bpm | Zones (Z1..Z5 %) | Strain | TRIMP | sRPE (AU) | Hybrid AU | kcal | HRR 1'/2' bpm | ≥85% s | Protocol | Tags | Notes |",
                "|---|---|---:|---|---|---:|---:|---|---:|---:|---|---:|---|---|---|",
            ]
        )
        for w in brief.workouts:
            hr_str = f"{_fmt_opt(w.avg_hr_bpm, 0)}/{_fmt_opt(w.peak_hr_bpm, 0)}"
            z_vals = "/".join(_fmt_opt(_zone_pct_value(w.zone_time_pct, z), 0) for z in range(1, 6))
            srpe_str = (
                f"{w.srpe} ({_fmt_opt(w.srpe_load_au, 0)})"
                if w.srpe is not None
                else "—"
            )
            hrr_str = f"{_fmt_opt(w.hrr_1min_bpm, 0)}/{_fmt_opt(w.hrr_2min_bpm, 0)}"
            tags_str = _md_cell(", ".join(w.tags)) if w.tags else "—"
            lines.append(
                "| "
                + " | ".join(
                    [
                        w.day.isoformat(),
                        _md_cell(w.category),
                        _fmt_opt(w.duration_min, 1),
                        hr_str,
                        z_vals,
                        _fmt_opt(w.strain, 1),
                        _fmt_opt(w.trimp, 1),
                        srpe_str,
                        _fmt_opt(w.hybrid_load, 1),
                        _fmt_opt(w.calories_kcal, 0),
                        hrr_str,
                        _fmt_opt(w.time_above_85_hrmax_s, 0),
                        _md_cell(w.recovery_protocol),
                        tags_str,
                        _md_cell(w.notes),
                    ]
                )
                + " |"
            )

    lines.append("")
    return "\n".join(lines)


# ── Daily & Workout JSON / CSV Export Builders ────────────────────────────────


def build_daily_export(
    store: StoreProtocol,
    device_id: str,
    start_day: date | None = None,
    end_day: date | None = None,
    formula_version: str | None = None,
) -> DailyExportResponse:
    fv = formula_version or FORMULA_VERSION
    daily_res = store.get_daily_metrics(
        device_id=device_id,
        start_day=start_day,
        end_day=end_day,
        limit=EXPORT_DAILY_LIMIT,
        formula_version=fv,
    )
    items: list[DailyExportItem] = []
    for it in daily_res.items:
        brief_row = _daily_item_to_brief(it)
        meta = it.metadata or {}
        meta_hrmax = meta.get("hrmax_used")
        meta_steps_cm = meta.get("steps_coremotion")
        meta_steps_aux = meta.get("steps_whoop_aux")
        items.append(
            DailyExportItem(
                **brief_row.model_dump(),
                device_id=it.device_id,
                formula_version=it.formula_version,
                tz_offset_min=it.tz_offset_min,
                sleep_target_min=it.sleep_target_min,
                sleep_performance_pct=_round_opt(it.sleep_performance_pct, 2),
                spt_min=_round_opt(it.spt_min, 2),
                disturbances=it.disturbances,
                hrmax_used=_round_opt(float(meta_hrmax), 2) if meta_hrmax is not None else None,
                workouts_count=len(it.workouts),
                steps_coremotion=int(meta_steps_cm) if meta_steps_cm is not None else None,
                steps_whoop_aux=int(meta_steps_aux) if meta_steps_aux is not None else None,
                spo2_pct=_round_opt(it.spo2_pct, 2),
                spo2_status=(
                    "observational_unvalidated" if it.spo2_pct is not None else None
                ),
            )
        )
    return DailyExportResponse(
        exported_at=datetime.now(timezone.utc),
        device_id=device_id,
        formula_version=fv,
        start_day=start_day,
        end_day=end_day,
        count=len(items),
        units=DAILY_UNITS,
        items=items,
    )


DAILY_CSV_COLUMNS: tuple[str, ...] = (
    "day",
    "device_id",
    "formula_version",
    "tz_offset_min",
    "confidence",
    "calibrating",
    "provisional",
    "baseline_stale",
    "worn_pct",
    "rr_coverage_pct",
    "sleep_coverage_pct",
    "resting_hr_bpm",
    "avg_hrv_ms",
    "ln_rmssd",
    "recovery_pct",
    "recovery_band",
    "sleep_target_min",
    "sleep_performance_pct",
    "total_sleep_min",
    "spt_min",
    "waso_min",
    "sleep_efficiency_pct",
    "deep_sleep_min",
    "rem_sleep_min",
    "light_sleep_min",
    "disturbances",
    "sri",
    "social_jetlag_min",
    "strain",
    "trimp",
    "hybrid_load",
    "srpe_load_au",
    "resp_rate_bpm",
    "skin_temp_dev_z",
    "calories_kcal",
    "hybrid_steps",
    "steps_coremotion",
    "steps_whoop_aux",
    "spo2_pct",
    "spo2_status",
    "hrmax_used",
    "workouts_count",
)


def render_daily_export_csv(export_data: DailyExportResponse) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(DAILY_CSV_COLUMNS)
    for row in export_data.items:
        writer.writerow(
            [
                row.day.isoformat(),
                neutralize_csv_text(row.device_id),
                neutralize_csv_text(row.formula_version),
                _csv_num(row.tz_offset_min),
                neutralize_csv_text(row.confidence),
                _csv_bool(row.calibrating),
                _csv_bool(row.provisional),
                _csv_bool(row.baseline_stale),
                _csv_num(row.worn_pct, 2),
                _csv_num(row.rr_coverage_pct, 2),
                _csv_num(row.sleep_coverage_pct, 2),
                _csv_num(row.resting_hr_bpm, 2),
                _csv_num(row.avg_hrv_ms, 2),
                _csv_num(row.ln_rmssd, 4),
                _csv_num(row.recovery_pct, 2),
                neutralize_csv_text(row.recovery_band),
                _csv_num(row.sleep_target_min),
                _csv_num(row.sleep_performance_pct, 2),
                _csv_num(row.total_sleep_min, 2),
                _csv_num(row.spt_min, 2),
                _csv_num(row.waso_min, 2),
                _csv_num(row.sleep_efficiency_pct, 2),
                _csv_num(row.deep_sleep_min, 2),
                _csv_num(row.rem_sleep_min, 2),
                _csv_num(row.light_sleep_min, 2),
                _csv_num(row.disturbances),
                _csv_num(row.sri, 2),
                _csv_num(row.social_jetlag_min, 2),
                _csv_num(row.strain, 2),
                _csv_num(row.trimp, 2),
                _csv_num(row.hybrid_load, 2),
                _csv_num(row.srpe_load_au, 2),
                _csv_num(row.resp_rate_bpm, 2),
                _csv_num(row.skin_temp_dev_z, 3),
                _csv_num(row.calories_kcal, 2),
                _csv_num(row.hybrid_steps),
                _csv_num(row.steps_coremotion),
                _csv_num(row.steps_whoop_aux),
                _csv_num(row.spo2_pct, 2),
                neutralize_csv_text(row.spo2_status),
                _csv_num(row.hrmax_used, 2),
                _csv_num(row.workouts_count),
            ]
        )
    return buf.getvalue()


def build_workouts_export(
    store: StoreProtocol,
    device_id: str,
    start_day: date | None = None,
    end_day: date | None = None,
    category: str | None = None,
    tag: str | None = None,
    formula_version: str | None = None,
) -> WorkoutExportResponse:
    fv = formula_version or FORMULA_VERSION
    wk_res = store.list_workouts(
        device_id=device_id,
        start_day=start_day,
        end_day=end_day,
        category=category,
        tag=tag,
        limit=EXPORT_WORKOUTS_LIMIT,
        formula_version=fv,
    )
    items: list[WorkoutExportItem] = []
    for wk in wk_res.items:
        brief_wk = _workout_to_brief(wk)
        items.append(
            WorkoutExportItem(
                **brief_wk.model_dump(),
                device_id=device_id,
                formula_version=fv,
                tz_offset_min=wk.tz_offset_min,
                robust_peak_hr_bpm=_round_opt(wk.robust_peak_hr, 2),
                hrmax_used=_round_opt(wk.hrmax_used, 2),
            )
        )
    return WorkoutExportResponse(
        exported_at=datetime.now(timezone.utc),
        device_id=device_id,
        formula_version=fv,
        start_day=start_day,
        end_day=end_day,
        category=category,
        tag=tag,
        count=len(items),
        units=WORKOUT_UNITS,
        items=items,
    )


WORKOUTS_CSV_COLUMNS: tuple[str, ...] = (
    "workout_id",
    "device_id",
    "formula_version",
    "day",
    "category",
    "start_ts",
    "end_ts",
    "tz_offset_min",
    "active_duration_s",
    "duration_min",
    "calories_kcal",
    "avg_hr_bpm",
    "peak_hr_bpm",
    "robust_peak_hr_bpm",
    "hrmax_used",
    "z0_pct",
    "z1_pct",
    "z2_pct",
    "z3_pct",
    "z4_pct",
    "z5_pct",
    "trimp",
    "strain",
    "srpe",
    "srpe_load_au",
    "hybrid_load",
    "hrr_1min_bpm",
    "hrr_2min_bpm",
    "time_above_85_hrmax_s",
    "recovery_protocol",
    "tags",
    "notes",
)


def render_workouts_export_csv(export_data: WorkoutExportResponse) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(WORKOUTS_CSV_COLUMNS)
    for row in export_data.items:
        writer.writerow(
            [
                neutralize_csv_text(row.workout_id),
                neutralize_csv_text(row.device_id),
                neutralize_csv_text(row.formula_version),
                row.day.isoformat(),
                neutralize_csv_text(row.category),
                row.start_ts.isoformat(),
                row.end_ts.isoformat(),
                _csv_num(row.tz_offset_min),
                _csv_num(row.active_duration_s),
                _csv_num(row.duration_min, 2),
                _csv_num(row.calories_kcal, 2),
                _csv_num(row.avg_hr_bpm, 2),
                _csv_num(row.peak_hr_bpm),
                _csv_num(row.robust_peak_hr_bpm, 2),
                _csv_num(row.hrmax_used, 2),
                _csv_num(_zone_pct_value(row.zone_time_pct, 0), 2),
                _csv_num(_zone_pct_value(row.zone_time_pct, 1), 2),
                _csv_num(_zone_pct_value(row.zone_time_pct, 2), 2),
                _csv_num(_zone_pct_value(row.zone_time_pct, 3), 2),
                _csv_num(_zone_pct_value(row.zone_time_pct, 4), 2),
                _csv_num(_zone_pct_value(row.zone_time_pct, 5), 2),
                _csv_num(row.trimp, 2),
                _csv_num(row.strain, 2),
                _csv_num(row.srpe),
                _csv_num(row.srpe_load_au, 2),
                _csv_num(row.hybrid_load, 2),
                _csv_num(row.hrr_1min_bpm, 2),
                _csv_num(row.hrr_2min_bpm, 2),
                _csv_num(row.time_above_85_hrmax_s),
                neutralize_csv_text(row.recovery_protocol),
                neutralize_csv_tags(row.tags),
                neutralize_csv_text(row.notes),
            ]
        )
    return buf.getvalue()
