"""Storage layer for immutable raw batches, profiles, manual workouts, and Wave A derived metrics."""
from __future__ import annotations

from array import array
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
import json
import threading
from typing import Any, Iterator, Protocol, Sequence
import uuid
from zoneinfo import ZoneInfo

import numpy as np

from .analysis import FORMULA_VERSION
from .analysis.baselines import DailyMetricPoint
from .analysis.consistency import SleepTimingPoint
from .analysis.hrv import RRSample
from .analysis.pipeline import (
    DailyComputationOutput,
    ManualWorkoutInput,
    PriorDerivedContext,
    RecomputeRangeResult,
    TimeZoneSpan,
    UserProfileSnapshot,
    recompute_range,
    recompute_streamed,
)
from .analysis.sleep import SleepSessionResult
from .analysis.steps import PedometerBucket
from .analysis.streams import CompactRawChunk, RawChunkLoader, decode_sri_grid_rle
from .archive import ArchivedBatch
from .models import (
    BaselineItemResponse,
    BaselinesListResponse,
    DailyMetricsItemResponse,
    DailyMetricsListResponse,
    DailySleepSessionResponse,
    DailyWorkoutSummaryResponse,
    DevicesListResponse,
    DeviceSummaryResponse,
    DiagnosticsIngestRequest,
    DiagnosticsIngestResponse,
    HrIntradayPointResponse,
    HrIntradayResponse,
    LatestBatteryResponse,
    ManualWorkoutRequest,
    RawBatchRequest,
    RecomputeResponse,
    SleepDetailResponse,
    SleepHrPointResponse,
    SleepStageEpochResponse,
    UserProfileHistoryResponse,
    UserProfileRequest,
    UserProfileResponse,
    WorkoutHrPreviewResponse,
    WorkoutHrSampleResponse,
    WorkoutSeriesResponse,
    WorkoutsListResponse,
)

DEFAULT_TZ_NAME = "Europe/Rome"
LOOKBACK_LOAD_DAYS = 65
LOOKBACK_BUFFER_DAYS = 5
HORIZON_LOAD_DAYS = 3


@dataclass(frozen=True)
class RecomputeInputs:
    """Read-only raw-window snapshot passed into pure `recompute_range()`."""

    device_id: str
    start_day: date
    end_day: date
    warmup_start_day: date
    hr_by_sec: dict[int, float]
    rr_samples: list[RRSample]
    grav_by_sec: dict[int, tuple[float, float, float]]
    manual_workouts: list[ManualWorkoutInput]
    user_profile_history: list[UserProfileSnapshot]
    tz_spans: list[TimeZoneSpan]
    as_of_ts: int | None
    has_data: bool
    pedometer_buckets: list[PedometerBucket] = field(default_factory=list)


@dataclass(frozen=True)
class StreamedRecomputeMeta:
    """Lightweight read-only metadata for bounded-memory streamed recomputation."""

    device_id: str
    start_day: date
    end_day: date
    warmup_start_day: date
    eval_start_day: date
    manual_workouts: list[ManualWorkoutInput]
    user_profile_history: list[UserProfileSnapshot]
    tz_spans: list[TimeZoneSpan]
    as_of_ts: int | None
    pedometer_buckets: list[PedometerBucket] = field(default_factory=list)


def _iter_cursor_batches(cur: Any, batch_size: int = 10_000) -> Iterator[list[Any]]:
    """Stream rows from a DB cursor in bounded batches, falling back to `fetchall()` for mocks."""
    if hasattr(cur, "fetchmany"):
        while True:
            batch = cur.fetchmany(batch_size)
            if not batch:
                break
            yield batch
    else:
        rows = cur.fetchall()
        if rows:
            yield rows


class _PostgresRawChunkLoader:
    """Strictly read-only chunk loader streaming compact NumPy arrays from a Postgres cursor."""

    def __init__(self, cur: Any, device_id: str, batch_size: int = 10_000) -> None:
        self._cur = cur
        self._device_id = device_id
        self._batch_size = batch_size

    def load_chunk(self, lo_ts: int, hi_ts: int) -> CompactRawChunk:
        lo = int(lo_ts)
        hi = int(hi_ts)
        if hi <= lo:
            return CompactRawChunk.empty(lo, hi)

        lo_dt = datetime.fromtimestamp(lo, tz=timezone.utc)
        hi_dt = datetime.fromtimestamp(hi, tz=timezone.utc)

        # 1. HR samples -> int64 + float32
        self._cur.execute(
            """
            SELECT EXTRACT(EPOCH FROM ts)::bigint, bpm
            FROM hr_samples
            WHERE device_id = %s AND ts >= %s AND ts < %s
            ORDER BY ts ASC;
            """,
            (self._device_id, lo_dt, hi_dt),
        )
        hr_ts_buf = array("q")
        hr_bpm_buf = array("f")
        for batch in _iter_cursor_batches(self._cur, self._batch_size):
            for ts_val, bpm_val in batch:
                t_i = int(ts_val)
                if lo <= t_i < hi:
                    hr_ts_buf.append(t_i)
                    hr_bpm_buf.append(float(bpm_val))

        # 2. RR intervals -> int64 + int16 + int32
        self._cur.execute(
            """
            SELECT EXTRACT(EPOCH FROM ts)::bigint, seq, rr_ms
            FROM rr_intervals
            WHERE device_id = %s AND ts >= %s AND ts < %s
            ORDER BY ts ASC, seq ASC;
            """,
            (self._device_id, lo_dt, hi_dt),
        )
        rr_ts_buf = array("q")
        rr_seq_buf = array("h")
        rr_ms_buf = array("i")
        for batch in _iter_cursor_batches(self._cur, self._batch_size):
            for ts_val, seq_val, rr_val in batch:
                t_i = int(ts_val)
                if lo <= t_i < hi:
                    rr_ts_buf.append(t_i)
                    rr_seq_buf.append(int(seq_val))
                    rr_ms_buf.append(int(rr_val))

        # 3. Gravity samples -> int64 + 3 x float32
        self._cur.execute(
            """
            SELECT EXTRACT(EPOCH FROM ts)::bigint, x, y, z
            FROM gravity_samples
            WHERE device_id = %s AND ts >= %s AND ts < %s
            ORDER BY ts ASC;
            """,
            (self._device_id, lo_dt, hi_dt),
        )
        g_ts_buf = array("q")
        g_x_buf = array("f")
        g_y_buf = array("f")
        g_z_buf = array("f")
        for batch in _iter_cursor_batches(self._cur, self._batch_size):
            for ts_val, xv, yv, zv in batch:
                t_i = int(ts_val)
                if lo <= t_i < hi:
                    g_ts_buf.append(t_i)
                    g_x_buf.append(float(xv))
                    g_y_buf.append(float(yv))
                    g_z_buf.append(float(zv))

        # 4. Skin temperature samples -> int64 + int32
        self._cur.execute(
            """
            SELECT EXTRACT(EPOCH FROM ts)::bigint, raw
            FROM skin_temp_samples
            WHERE device_id = %s AND ts >= %s AND ts < %s
            ORDER BY ts ASC;
            """,
            (self._device_id, lo_dt, hi_dt),
        )
        st_ts_buf = array("q")
        st_raw_buf = array("i")
        for batch in _iter_cursor_batches(self._cur, self._batch_size):
            for ts_val, raw_val in batch:
                t_i = int(ts_val)
                if lo <= t_i < hi:
                    st_ts_buf.append(t_i)
                    st_raw_buf.append(int(raw_val))

        # 5. Sparse raw SpO2 samples -> int64 + int16
        self._cur.execute(
            """
            SELECT EXTRACT(EPOCH FROM ts)::bigint, raw_spo2_u86
            FROM spo2_samples
            WHERE device_id = %s AND ts >= %s AND ts < %s
              AND raw_spo2_u86 IS NOT NULL
            ORDER BY ts ASC;
            """,
            (self._device_id, lo_dt, hi_dt),
        )
        sp_ts_buf = array("q")
        sp_val_buf = array("h")
        for batch in _iter_cursor_batches(self._cur, self._batch_size):
            for ts_val, u86_val in batch:
                t_i = int(ts_val)
                if lo <= t_i < hi:
                    sp_ts_buf.append(t_i)
                    sp_val_buf.append(int(u86_val))

        return CompactRawChunk(
            start_ts=lo,
            end_ts=hi,
            hr_ts=np.frombuffer(hr_ts_buf, dtype=np.int64).copy(),
            hr_bpm=np.frombuffer(hr_bpm_buf, dtype=np.float32).copy(),
            grav_ts=np.frombuffer(g_ts_buf, dtype=np.int64).copy(),
            grav_x=np.frombuffer(g_x_buf, dtype=np.float32).copy(),
            grav_y=np.frombuffer(g_y_buf, dtype=np.float32).copy(),
            grav_z=np.frombuffer(g_z_buf, dtype=np.float32).copy(),
            rr_ts=np.frombuffer(rr_ts_buf, dtype=np.int64).copy(),
            rr_seq=np.frombuffer(rr_seq_buf, dtype=np.int16).copy(),
            rr_ms=np.frombuffer(rr_ms_buf, dtype=np.int32).copy(),
            skin_temp_ts=np.frombuffer(st_ts_buf, dtype=np.int64).copy(),
            skin_temp_raw=np.frombuffer(st_raw_buf, dtype=np.int32).copy(),
            spo2_u86_ts=np.frombuffer(sp_ts_buf, dtype=np.int64).copy(),
            spo2_u86_val=np.frombuffer(sp_val_buf, dtype=np.int16).copy(),
        )


class _InMemoryRawChunkLoader:
    """Read-only chunk loader over InMemoryStore backed by sorted compact NumPy slices."""

    def __init__(self, store: "InMemoryStore", device_id: str) -> None:
        hr_items = sorted(
            (ts, bpm) for (dev, ts), bpm in store.hr_samples.items() if dev == device_id
        )
        if hr_items:
            self._hr_ts = np.fromiter((t for t, _ in hr_items), dtype=np.int64, count=len(hr_items))
            self._hr_bpm = np.fromiter((float(b) for _, b in hr_items), dtype=np.float32, count=len(hr_items))
        else:
            self._hr_ts = np.empty(0, dtype=np.int64)
            self._hr_bpm = np.empty(0, dtype=np.float32)

        grav_items = sorted(
            (ts, xyz) for (dev, ts), xyz in store.gravity_samples.items() if dev == device_id
        )
        if grav_items:
            n_g = len(grav_items)
            self._grav_ts = np.fromiter((t for t, _ in grav_items), dtype=np.int64, count=n_g)
            self._grav_x = np.fromiter((float(xyz[0]) for _, xyz in grav_items), dtype=np.float32, count=n_g)
            self._grav_y = np.fromiter((float(xyz[1]) for _, xyz in grav_items), dtype=np.float32, count=n_g)
            self._grav_z = np.fromiter((float(xyz[2]) for _, xyz in grav_items), dtype=np.float32, count=n_g)
        else:
            self._grav_ts = np.empty(0, dtype=np.int64)
            self._grav_x = np.empty(0, dtype=np.float32)
            self._grav_y = np.empty(0, dtype=np.float32)
            self._grav_z = np.empty(0, dtype=np.float32)

        rr_items = sorted(
            (ts, seq, rr) for (dev, ts, seq), rr in store.rr_intervals.items() if dev == device_id
        )
        if rr_items:
            n_r = len(rr_items)
            self._rr_ts = np.fromiter((t for t, _, _ in rr_items), dtype=np.int64, count=n_r)
            self._rr_seq = np.fromiter((s for _, s, _ in rr_items), dtype=np.int16, count=n_r)
            self._rr_ms = np.fromiter((m for _, _, m in rr_items), dtype=np.int32, count=n_r)
        else:
            self._rr_ts = np.empty(0, dtype=np.int64)
            self._rr_seq = np.empty(0, dtype=np.int16)
            self._rr_ms = np.empty(0, dtype=np.int32)

        skin_items = sorted(
            (ts, raw)
            for (dev, ts), raw in store.skin_temp_samples.items()
            if dev == device_id
        )
        if skin_items:
            n_s = len(skin_items)
            self._skin_ts = np.fromiter((t for t, _ in skin_items), dtype=np.int64, count=n_s)
            self._skin_raw = np.fromiter((int(r) for _, r in skin_items), dtype=np.int32, count=n_s)
        else:
            self._skin_ts = np.empty(0, dtype=np.int64)
            self._skin_raw = np.empty(0, dtype=np.int32)

        spo2_items = sorted(
            (ts, int(entry["raw_spo2_u86"]))
            for (dev, ts), entry in store.spo2_samples.items()
            if dev == device_id and entry.get("raw_spo2_u86") is not None
        )
        if spo2_items:
            n_sp = len(spo2_items)
            self._spo2_ts = np.fromiter((t for t, _ in spo2_items), dtype=np.int64, count=n_sp)
            self._spo2_val = np.fromiter((v for _, v in spo2_items), dtype=np.int16, count=n_sp)
        else:
            self._spo2_ts = np.empty(0, dtype=np.int64)
            self._spo2_val = np.empty(0, dtype=np.int16)

    def load_chunk(self, lo_ts: int, hi_ts: int) -> CompactRawChunk:
        lo = int(lo_ts)
        hi = int(hi_ts)
        if hi <= lo:
            return CompactRawChunk.empty(lo, hi)

        h0 = int(np.searchsorted(self._hr_ts, lo, side="left"))
        h1 = int(np.searchsorted(self._hr_ts, hi, side="left"))
        g0 = int(np.searchsorted(self._grav_ts, lo, side="left"))
        g1 = int(np.searchsorted(self._grav_ts, hi, side="left"))
        r0 = int(np.searchsorted(self._rr_ts, lo, side="left"))
        r1 = int(np.searchsorted(self._rr_ts, hi, side="left"))
        s0 = int(np.searchsorted(self._skin_ts, lo, side="left"))
        s1 = int(np.searchsorted(self._skin_ts, hi, side="left"))
        p0 = int(np.searchsorted(self._spo2_ts, lo, side="left"))
        p1 = int(np.searchsorted(self._spo2_ts, hi, side="left"))

        return CompactRawChunk(
            start_ts=lo,
            end_ts=hi,
            hr_ts=self._hr_ts[h0:h1],
            hr_bpm=self._hr_bpm[h0:h1],
            grav_ts=self._grav_ts[g0:g1],
            grav_x=self._grav_x[g0:g1],
            grav_y=self._grav_y[g0:g1],
            grav_z=self._grav_z[g0:g1],
            rr_ts=self._rr_ts[r0:r1],
            rr_seq=self._rr_seq[r0:r1],
            rr_ms=self._rr_ms[r0:r1],
            skin_temp_ts=self._skin_ts[s0:s1],
            skin_temp_raw=self._skin_raw[s0:s1],
            spo2_u86_ts=self._spo2_ts[p0:p1],
            spo2_u86_val=self._spo2_val[p0:p1],
        )


def _build_prior_context_and_eval_start(
    *,
    write_start_day: date,
    effective_lookback_start: date,
    prior_daily_rows: list[tuple[Any, ...]],
    cached_workout_peaks: dict[str, float | None],
    manual_workouts: list[ManualWorkoutInput],
    tz_offset_min: int | None,
) -> tuple[date, PriorDerivedContext | None]:
    """Determine how much lookback history is already covered by `derived_*` tables.

    When all days in `[effective_lookback_start, write_start_day - 1]` are already present
    (with valid `sri_grid_rle` in the last 14 days), returns `(write_start_day, PriorDerivedContext)`
    so raw 1 Hz streams are NEVER loaded for the 60-day lookback window!
    Otherwise starts chunked raw evaluation at the first missing lookback day while still
    seeding any earlier covered prefix from `PriorDerivedContext`.
    """
    if effective_lookback_start >= write_start_day:
        prior_by_day = {r[0]: r for r in prior_daily_rows}
    else:
        prior_by_day = {r[0]: r for r in prior_daily_rows}

    sri_required_from = write_start_day - timedelta(days=14)
    probe = effective_lookback_start
    decoded_grids: dict[date, list[int | None]] = {}

    while probe < write_start_day:
        row = prior_by_day.get(probe)
        if row is None:
            break
        meta = row[7]
        if probe >= sri_required_from:
            grid = decode_sri_grid_rle(meta.get("sri_grid_rle"))
            if grid is None:
                break
            decoded_grids[probe] = grid
        probe += timedelta(days=1)

    eval_start_day = probe

    prior_rows_before_eval = [r for r in prior_daily_rows if r[0] < eval_start_day]
    if not prior_rows_before_eval and not cached_workout_peaks:
        return eval_start_day, None

    hrv_points: list[DailyMetricPoint] = []
    rhr_points: list[DailyMetricPoint] = []
    eff_points: list[DailyMetricPoint] = []
    resp_rate_points: list[DailyMetricPoint] = []
    skin_temp_points: list[DailyMetricPoint] = []
    hdcza_thresholds: dict[date, float] = {}
    daily_grids: dict[date, list[int | None]] = {}
    sleep_timings: list[SleepTimingPoint] = []

    timing_keep_from = eval_start_day - timedelta(days=14)
    fallback_tz = ZoneInfo(DEFAULT_TZ_NAME)

    for day_val, ln_rmssd, rhr_bpm, eff, sleep_s, sleep_e, row_tz, meta, *rest in prior_rows_before_eval:
        hrv_points.append(DailyMetricPoint(day_val, float(ln_rmssd) if ln_rmssd is not None else None))
        rhr_points.append(DailyMetricPoint(day_val, float(rhr_bpm) if rhr_bpm is not None else None))
        eff_points.append(DailyMetricPoint(day_val, float(eff) if eff is not None else None))
        resp_val = rest[0] if rest else meta.get("resp_rate_bpm")
        if resp_val is None:
            resp_val = meta.get("resp_rate_bpm")
        resp_rate_points.append(
            DailyMetricPoint(day_val, float(resp_val) if resp_val is not None else None)
        )
        skin_night = rest[1] if len(rest) > 1 else meta.get("skin_temp_raw_night")
        if skin_night is None:
            skin_night = meta.get("skin_temp_raw_night")
        skin_temp_points.append(
            DailyMetricPoint(day_val, float(skin_night) if skin_night is not None else None)
        )

        if meta.get("hdcza_valid_window") is True and meta.get("hdcza_threshold_deg") is not None:
            hdcza_thresholds[day_val] = float(meta["hdcza_threshold_deg"])

        if day_val >= timing_keep_from:
            grid = decoded_grids.get(day_val)
            if grid is None:
                grid = decode_sri_grid_rle(meta.get("sri_grid_rle"))
            if grid is not None:
                daily_grids[day_val] = grid

            if sleep_s is not None and sleep_e is not None:
                st_ep = _to_epoch_int(sleep_s)
                en_ep = _to_epoch_int(sleep_e)
                if row_tz is not None:
                    eff_tz = int(row_tz)
                elif tz_offset_min is not None:
                    eff_tz = int(tz_offset_min)
                else:
                    utcoff = datetime.fromtimestamp(en_ep, tz=fallback_tz).utcoffset()
                    eff_tz = int(round((utcoff.total_seconds() if utcoff else 0.0) / 60.0))
                tz_obj = timezone(timedelta(minutes=eff_tz))
                st_dt = datetime.fromtimestamp(st_ep, tz=tz_obj)
                en_dt = datetime.fromtimestamp(en_ep, tz=tz_obj)
                start_min = st_dt.hour * 60.0 + st_dt.minute + st_dt.second / 60.0
                end_min = en_dt.hour * 60.0 + en_dt.minute + en_dt.second / 60.0
                spt_val = (
                    float(meta["spt_min"])
                    if meta.get("spt_min") is not None
                    else max(0.0, (en_ep - st_ep) / 60.0)
                )
                sleep_timings.append(
                    SleepTimingPoint(
                        wake_day=day_val,
                        sleep_start_min=start_min,
                        sleep_end_min=end_min,
                        spt_min=spt_val,
                    )
                )

    # Only reuse cached robust_peak_hr for workouts strictly older than the streamed window
    # so workouts inside `[eval_start_day, end_day]` are always freshly computed from raw HR.
    eval_cutoff_ts = _to_epoch_int(
        datetime.combine(eval_start_day - timedelta(days=2), time.min, tzinfo=timezone.utc)
    )
    prior_wk_peaks: dict[str, float | None] = {}
    for wk in manual_workouts:
        if wk.start_ts < eval_cutoff_ts and wk.workout_id in cached_workout_peaks:
            prior_wk_peaks[wk.workout_id] = cached_workout_peaks[wk.workout_id]

    return eval_start_day, PriorDerivedContext(
        hrv_points=hrv_points,
        rhr_points=rhr_points,
        eff_points=eff_points,
        daily_grids=daily_grids,
        sleep_timings=sleep_timings,
        hdcza_thresholds=hdcza_thresholds,
        workout_peaks=prior_wk_peaks,
        resp_rate_points=resp_rate_points,
        skin_temp_points=skin_temp_points,
    )


class BatchConflictError(ValueError):
    """Raised when an existing batch_id is resubmitted with a different payload SHA-256."""


PHYSIOLOGICAL_STREAM_KEYS: tuple[str, ...] = (
    "hr",
    "rr",
    "gravity",
    "skin_temp",
    "spo2",
    "resp",
)


def extract_stream_time_bounds(
    streams: dict[str, list[dict[str, Any]]],
    keys: Sequence[str] | None = None,
) -> tuple[int | None, int | None]:
    """Return `(min_ts, max_ts)` epoch seconds across selected (or all) decoded streams, or `(None, None)`."""
    min_ts: int | None = None
    max_ts: int | None = None
    row_groups = (
        (streams.get(k, ()) for k in keys) if keys is not None else streams.values()
    )
    for rows in row_groups:
        for row in rows:
            ts = row.get("ts")
            if ts is None:
                continue
            ts_int = int(ts)
            if min_ts is None or ts_int < min_ts:
                min_ts = ts_int
            if max_ts is None or ts_int > max_ts:
                max_ts = ts_int
    return min_ts, max_ts


def resolve_local_day(
    ts: datetime | int,
    tz_offset_min: int | None = None,
    default_tz_name: str = DEFAULT_TZ_NAME,
) -> date:
    """Convert an epoch timestamp or aware datetime into a local calendar date."""
    tz = (
        timezone(timedelta(minutes=tz_offset_min))
        if tz_offset_min is not None
        else ZoneInfo(default_tz_name)
    )
    if isinstance(ts, datetime):
        dt = ts if ts.tzinfo is not None else ts.replace(tzinfo=timezone.utc)
        return dt.astimezone(tz).date()
    return datetime.fromtimestamp(int(ts), tz=tz).date()


def _recovery_band_from_score(score: float | None) -> str | None:
    if score is None:
        return None
    if score >= 67.0:
        return "green"
    if score >= 34.0:
        return "yellow"
    return "red"


def _build_daily_metadata(day_out: DailyComputationOutput) -> dict[str, Any]:
    return {
        **day_out.metadata,
        "recovery_band": day_out.recovery_band,
        "calibrating": day_out.calibrating,
        "sleep_target_min": int(round(day_out.sleep_target_min)),
        "sleep_performance_pct": day_out.sleep_performance_pct,
        "spt_min": day_out.spt_min,
        "waso_min": day_out.waso_min,
        "naps_count": day_out.naps_count,
        "nap_sleep_min": day_out.nap_sleep_min,
        "hrmax_used": day_out.hrmax_used,
    }


def _build_sleep_session_metadata(sess: SleepSessionResult) -> dict[str, Any]:
    return {
        "deep_min": sess.deep_min,
        "rem_min": sess.rem_min,
        "light_min": sess.light_min,
        "disturbances": sess.disturbances,
    }


def _workout_bounds_for_day(day_out: DailyComputationOutput) -> tuple[int, int]:
    wk_lo = (
        day_out.main_sleep.start_ts
        if day_out.main_sleep is not None
        else int(day_out.metadata["strain_start_ts"])
    )
    wk_hi = int(day_out.metadata["strain_end_ts"])
    return wk_lo, wk_hi


def _day_window_utc_bounds(start_day: date, end_day: date) -> tuple[datetime, datetime]:
    """Conservative UTC bounds covering `[start_day, end_day]` across all valid timezones."""
    win_start = datetime.combine(start_day - timedelta(days=1), time.min, tzinfo=timezone.utc)
    win_end = datetime.combine(end_day + timedelta(days=2), time.min, tzinfo=timezone.utc)
    return win_start, win_end


def _effective_from_ts(effective_from: date) -> datetime:
    return datetime.combine(effective_from, time.min, tzinfo=timezone.utc)


def _to_epoch_int(dt: datetime) -> int:
    aware = dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    return int(aware.timestamp())


def _resolve_intraday_window(
    day: date,
    tz_offset_min: int | None,
    default_tz_name: str = DEFAULT_TZ_NAME,
) -> tuple[datetime, datetime, int, timezone | ZoneInfo]:
    """Resolve exact local `[00:00, 24:00)` calendar-day window (DST-safe fallback, never UTC)."""
    tz: timezone | ZoneInfo = (
        timezone(timedelta(minutes=int(tz_offset_min)))
        if tz_offset_min is not None
        else ZoneInfo(default_tz_name)
    )
    next_day = day + timedelta(days=1)
    start_local = datetime(day.year, day.month, day.day, 0, 0, 0, tzinfo=tz)
    end_local = datetime(next_day.year, next_day.month, next_day.day, 0, 0, 0, tzinfo=tz)
    utcoff = start_local.utcoffset()
    resolved_offset = int(utcoff.total_seconds() // 60) if utcoff is not None else 0
    return start_local, end_local, resolved_offset, tz


def _compute_intraday_coverage_pct(
    sample_count: int,
    window_start_ts: datetime,
    window_end_ts: datetime,
    now_utc: datetime | None = None,
) -> float:
    """Compute HR intraday coverage percentage clamped to `[0.0, 100.0]`, accounting for partial days."""
    if sample_count <= 0:
        return 0.0
    start_epoch = int(window_start_ts.timestamp())
    end_epoch = int(window_end_ts.timestamp())
    window_duration_s = max(1, end_epoch - start_epoch)
    now_dt = now_utc if now_utc is not None else datetime.now(timezone.utc)
    now_epoch = int(now_dt.timestamp())
    if start_epoch <= now_epoch < end_epoch:
        denom_s = max(1, min(window_duration_s, now_epoch - start_epoch))
    else:
        denom_s = window_duration_s
    return max(0.0, min(100.0, 100.0 * sample_count / denom_s))


def _resolve_sleep_target_for_day(
    day: date,
    tz_offset_min: int | None,
    profiles: list[UserProfileSnapshot],
) -> int:
    tz = (
        timezone(timedelta(minutes=tz_offset_min))
        if tz_offset_min is not None
        else ZoneInfo(DEFAULT_TZ_NAME)
    )
    cutoff_ts = int(datetime.combine(day + timedelta(days=1), time.min, tzinfo=tz).timestamp()) - 1
    eligible: list[UserProfileSnapshot] = []
    for prof in profiles:
        eff = prof.effective_from
        eff_ts = _to_epoch_int(eff) if isinstance(eff, datetime) else int(eff)
        if eff_ts <= cutoff_ts:
            eligible.append(prof)
    if eligible:
        return int(eligible[-1].sleep_target_min)
    return 450


class StoreProtocol(Protocol):
    def open(self) -> None: ...

    def close(self) -> None: ...

    def ping(self) -> bool: ...

    def record_raw_batch(
        self,
        req: RawBatchRequest,
        archived: ArchivedBatch,
        decoded_streams: dict[str, list[dict[str, Any]]],
        packet_count: int,
        synchronous_commit_off: bool = False,
    ) -> bool:
        """Persist raw batch metadata and decoded streams idempotently.

        Returns True if the batch was already recorded (duplicate), False if newly inserted.
        """
        ...

    def record_pedometer_buckets(
        self,
        device_id: str,
        buckets: Sequence[PedometerBucket],
    ) -> int: ...

    def ingest_flight_events(
        self,
        req: DiagnosticsIngestRequest,
        retention_days: int = 30,
    ) -> DiagnosticsIngestResponse: ...

    def load_pedometer_buckets(
        self,
        device_id: str,
        start_ts: datetime | int,
        end_ts: datetime | int,
    ) -> list[PedometerBucket]: ...

    def upsert_manual_workout(self, req: ManualWorkoutRequest) -> str: ...

    def get_manual_workout_meta(self, workout_id: str) -> dict[str, Any] | None: ...

    def get_workout_summary(
        self,
        workout_id: str,
        formula_version: str | None = None,
    ) -> DailyWorkoutSummaryResponse | None: ...

    def get_device_hrmax_state(
        self,
        device_id: str,
        as_of_day: date,
        formula_version: str | None = None,
    ) -> dict[str, Any]: ...

    def delete_manual_workout(self, workout_id: str) -> dict[str, Any] | None: ...

    def upsert_user_profile(self, req: UserProfileRequest) -> UserProfileResponse: ...

    def get_latest_user_profile(
        self,
        device_id: str,
        as_of: date | datetime | None = None,
    ) -> UserProfileResponse | None: ...

    def get_user_profile_history(
        self,
        device_id: str,
        limit: int = 50,
    ) -> UserProfileHistoryResponse: ...

    def list_devices(self) -> DevicesListResponse: ...

    def get_baselines(
        self,
        device_id: str,
        start_day: date | None = None,
        end_day: date | None = None,
        limit: int = 90,
        formula_version: str | None = None,
        metric_id: str | None = None,
    ) -> BaselinesListResponse: ...

    def get_sleep_detail(
        self,
        device_id: str,
        start_ts: datetime | None = None,
        day: date | None = None,
        include_naps: bool = False,
        formula_version: str | None = None,
    ) -> SleepDetailResponse | None: ...

    def list_workouts(
        self,
        device_id: str,
        start_day: date | None = None,
        end_day: date | None = None,
        category: str | None = None,
        tag: str | None = None,
        limit: int = 100,
        formula_version: str | None = None,
    ) -> WorkoutsListResponse: ...

    def get_workout_series(
        self,
        workout_id: str,
        device_id: str | None = None,
        post_window_s: int = 180,
        formula_version: str | None = None,
    ) -> WorkoutSeriesResponse | None: ...

    def get_workout_hr_preview(
        self,
        device_id: str,
        start_ts: datetime,
        end_ts: datetime,
    ) -> WorkoutHrPreviewResponse: ...

    def load_recompute_inputs(
        self,
        device_id: str,
        start_day: date,
        end_day: date,
        warmup_days: int = 60,
        tz_offset_min: int | None = None,
    ) -> RecomputeInputs: ...

    def open_recompute_stream(
        self,
        device_id: str,
        start_day: date,
        end_day: date,
        warmup_days: int = 60,
        tz_offset_min: int | None = None,
    ) -> Any: ...

    def recompute_device_metrics(
        self,
        device_id: str,
        start_day: date | None = None,
        end_day: date | None = None,
        formula_version: str | None = None,
        tz_offset_min: int | None = None,
    ) -> RecomputeResponse: ...

    def get_daily_metrics(
        self,
        device_id: str,
        start_day: date | None = None,
        end_day: date | None = None,
        limit: int = 30,
        formula_version: str | None = None,
    ) -> DailyMetricsListResponse: ...

    def get_hr_intraday(
        self,
        device_id: str,
        day: date,
        bucket_min: int = 5,
        tz_offset_min: int | None = None,
        now_utc: datetime | None = None,
    ) -> HrIntradayResponse: ...

    def summary(self) -> dict[str, Any]: ...


class PostgresStore:
    """TimescaleDB / PostgreSQL store using psycopg v3."""

    def __init__(
        self,
        db_kwargs: dict[str, Any],
        pool_min_size: int = 1,
        pool_max_size: int = 4,
    ) -> None:
        self._db_kwargs = db_kwargs
        min_sz = max(1, int(pool_min_size))
        max_sz = max(min_sz, int(pool_max_size))
        conninfo = str(db_kwargs.get("conninfo", ""))
        extra_kwargs = {k: v for k, v in db_kwargs.items() if k != "conninfo"} or None
        from psycopg_pool import ConnectionPool

        self._pool = ConnectionPool(
            conninfo=conninfo,
            kwargs=extra_kwargs,
            min_size=min_sz,
            max_size=max_sz,
            max_idle=300.0,
            open=False,
        )

    def open(self) -> None:
        if self._pool.closed:
            self._pool.open(wait=True)

    def close(self) -> None:
        if not self._pool.closed:
            self._pool.close()

    def _connect(self):
        if not self._pool.closed:
            return self._pool.connection()
        import psycopg

        return psycopg.connect(**self._db_kwargs)

    def ping(self) -> bool:
        try:
            with self._connect() as conn, conn.cursor() as cur:
                cur.execute("SELECT 1;")
                return cur.fetchone() == (1,)
        except Exception:
            return False

    def record_raw_batch(
        self,
        req: RawBatchRequest,
        archived: ArchivedBatch,
        decoded_streams: dict[str, list[dict[str, Any]]],
        packet_count: int,
        synchronous_commit_off: bool = False,
    ) -> bool:
        min_ts, max_ts = extract_stream_time_bounds(decoded_streams)
        start_dt = datetime.fromtimestamp(min_ts, tz=timezone.utc) if min_ts is not None else None
        end_dt = datetime.fromtimestamp(max_ts, tz=timezone.utc) if max_ts is not None else None

        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT sha256 FROM raw_batches WHERE batch_id = %s;",
                    (req.batch_id,),
                )
                row = cur.fetchone()
                if row is not None:
                    if row[0] != archived.sha256:
                        raise BatchConflictError(
                            f"batch_id={req.batch_id} already exists with different sha256"
                        )
                    return True

                if synchronous_commit_off:
                    cur.execute("SET LOCAL synchronous_commit = off;")

                cur.execute(
                    """
                    INSERT INTO devices (device_id, mac, name, firmware_version, last_seen)
                    VALUES (%s, %s, %s, %s, now())
                    ON CONFLICT (device_id) DO UPDATE SET
                        mac = COALESCE(EXCLUDED.mac, devices.mac),
                        name = COALESCE(EXCLUDED.name, devices.name),
                        firmware_version = COALESCE(EXCLUDED.firmware_version, devices.firmware_version),
                        last_seen = now();
                    """,
                    (req.device_id, req.mac, req.device_name, req.firmware_version),
                )

                cur.execute(
                    """
                    INSERT INTO raw_batches (
                        batch_id, device_id, device_clock_ref, wall_clock_ref,
                        start_ts, end_ts, packet_count, file_path, sha256, byte_size, tz_offset_min
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (batch_id) DO NOTHING;
                    """,
                    (
                        req.batch_id,
                        req.device_id,
                        req.device_clock_ref,
                        req.wall_clock_ref,
                        start_dt,
                        end_dt,
                        packet_count,
                        archived.file_path,
                        archived.sha256,
                        archived.byte_size,
                        req.tz_offset_min,
                    ),
                )

                rowcount = getattr(cur, "rowcount", None)
                if rowcount == 0:
                    # Lost a concurrent insert race: verify whether the winner's
                    # payload is identical (idempotent retry) or a real conflict.
                    cur.execute(
                        "SELECT sha256 FROM raw_batches WHERE batch_id = %s;",
                        (req.batch_id,),
                    )
                    conflict_row = cur.fetchone()
                    if conflict_row is not None and conflict_row[0] != archived.sha256:
                        raise BatchConflictError(
                            f"batch_id={req.batch_id} already exists with different sha256"
                        )
                    conn.commit()
                    return True

                self._insert_streams(cur, req.device_id, decoded_streams)
            conn.commit()
        return False

    def ingest_flight_events(
        self,
        req: DiagnosticsIngestRequest,
        retention_days: int = 30,
    ) -> DiagnosticsIngestResponse:
        accepted = 0
        duplicates = 0
        with self._connect() as conn:
            with conn.cursor() as cur:
                for ev in req.events:
                    cur.execute(
                        """
                        INSERT INTO client_flight_events (
                            device_id, session_id, client_event_id, ts,
                            ring, level, event, detail, state_json
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                        ON CONFLICT (device_id, session_id, client_event_id) DO NOTHING;
                        """,
                        (
                            req.device_id,
                            ev.session_id,
                            ev.client_event_id,
                            ev.ts,
                            ev.ring,
                            ev.level,
                            ev.event,
                            ev.detail,
                            json.dumps(ev.state_json) if ev.state_json is not None else None,
                        ),
                    )
                    rowcount = getattr(cur, "rowcount", 1)
                    if rowcount == 0:
                        duplicates += 1
                    else:
                        accepted += 1

                cur.execute(
                    """
                    DELETE FROM client_flight_events
                    WHERE ts < NOW() - make_interval(days => %s);
                    """,
                    (int(retention_days),),
                )
                pruned = getattr(cur, "rowcount", 0)
                if pruned is None or pruned < 0:
                    pruned = 0
            conn.commit()
        return DiagnosticsIngestResponse(
            accepted=accepted,
            duplicates=duplicates,
            pruned=pruned,
        )

    def record_pedometer_buckets(
        self,
        device_id: str,
        buckets: Sequence[PedometerBucket],
    ) -> int:
        if not buckets:
            return 0
        rows = [
            (
                device_id,
                datetime.fromtimestamp(int(b.start_ts), tz=timezone.utc),
                datetime.fromtimestamp(int(b.end_ts), tz=timezone.utc),
                int(b.steps),
                float(b.distance_m) if b.distance_m is not None else None,
                str(b.source),
            )
            for b in buckets
        ]
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO devices (device_id, last_seen)
                    VALUES (%s, now())
                    ON CONFLICT (device_id) DO UPDATE SET last_seen = now();
                    """,
                    (device_id,),
                )
                cur.executemany(
                    """
                    INSERT INTO ios_pedometer_buckets (
                        device_id, start_ts, end_ts, steps, distance_m, source
                    )
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (device_id, start_ts, source) DO UPDATE SET
                        end_ts = GREATEST(ios_pedometer_buckets.end_ts, EXCLUDED.end_ts),
                        steps = GREATEST(ios_pedometer_buckets.steps, EXCLUDED.steps),
                        distance_m = CASE
                            WHEN EXCLUDED.distance_m IS NULL THEN ios_pedometer_buckets.distance_m
                            WHEN ios_pedometer_buckets.distance_m IS NULL THEN EXCLUDED.distance_m
                            ELSE GREATEST(ios_pedometer_buckets.distance_m, EXCLUDED.distance_m)
                        END;
                    """,
                    rows,
                )
            conn.commit()
        return len(rows)

    @staticmethod
    def _load_pedometer_buckets_on_cursor(
        cur: Any,
        device_id: str,
        start_ts: datetime | int,
        end_ts: datetime | int,
    ) -> list[PedometerBucket]:
        start_dt = (
            start_ts
            if isinstance(start_ts, datetime)
            else datetime.fromtimestamp(int(start_ts), tz=timezone.utc)
        )
        end_dt = (
            end_ts
            if isinstance(end_ts, datetime)
            else datetime.fromtimestamp(int(end_ts), tz=timezone.utc)
        )
        cur.execute(
            """
            SELECT EXTRACT(EPOCH FROM start_ts)::bigint,
                   EXTRACT(EPOCH FROM end_ts)::bigint,
                   steps,
                   distance_m,
                   source
            FROM ios_pedometer_buckets
            WHERE device_id = %s
              AND start_ts >= %s
              AND start_ts < %s
            ORDER BY start_ts ASC;
            """,
            (device_id, start_dt, end_dt),
        )
        return [
            PedometerBucket(
                start_ts=int(r[0]),
                end_ts=int(r[1]),
                steps=int(r[2]),
                distance_m=float(r[3]) if r[3] is not None else None,
                source=str(r[4]),
            )
            for r in cur.fetchall()
        ]

    def load_pedometer_buckets(
        self,
        device_id: str,
        start_ts: datetime | int,
        end_ts: datetime | int,
    ) -> list[PedometerBucket]:
        with self._connect() as conn, conn.cursor() as cur:
            return self._load_pedometer_buckets_on_cursor(cur, device_id, start_ts, end_ts)

    @staticmethod
    def _insert_streams(
        cur: Any,
        device_id: str,
        streams: dict[str, list[dict[str, Any]]],
    ) -> None:
        hr_rows = streams.get("hr", [])
        if hr_rows:
            cur.executemany(
                """
                INSERT INTO hr_samples (device_id, ts, bpm)
                VALUES (%s, %s, %s)
                ON CONFLICT (device_id, ts) DO NOTHING;
                """,
                [
                    (device_id, datetime.fromtimestamp(r["ts"], tz=timezone.utc), int(r["bpm"]))
                    for r in hr_rows
                    if r.get("ts") is not None and r.get("bpm") is not None
                ],
            )

        rr_rows = streams.get("rr", [])
        if rr_rows:
            cur.executemany(
                """
                INSERT INTO rr_intervals (device_id, ts, seq, rr_ms)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (device_id, ts, seq) DO NOTHING;
                """,
                [
                    (
                        device_id,
                        datetime.fromtimestamp(r["ts"], tz=timezone.utc),
                        int(r.get("seq", 0)),
                        int(r["rr_ms"]),
                    )
                    for r in rr_rows
                    if r.get("ts") is not None and r.get("rr_ms") is not None
                ],
            )

        batt_rows = streams.get("battery", [])
        if batt_rows:
            cur.executemany(
                """
                INSERT INTO battery_samples (device_id, ts, soc, mv, charging)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (device_id, ts) DO NOTHING;
                """,
                [
                    (
                        device_id,
                        datetime.fromtimestamp(r["ts"], tz=timezone.utc),
                        r.get("soc"),
                        r.get("mv"),
                        r.get("charging"),
                    )
                    for r in batt_rows
                    if r.get("ts") is not None
                ],
            )

        spo2_rows = streams.get("spo2", [])
        if spo2_rows:
            cur.executemany(
                """
                INSERT INTO spo2_samples (device_id, ts, red, ir, raw_spo2_u86)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (device_id, ts) DO UPDATE SET
                    raw_spo2_u86 = COALESCE(EXCLUDED.raw_spo2_u86, spo2_samples.raw_spo2_u86);
                """,
                [
                    (
                        device_id,
                        datetime.fromtimestamp(r["ts"], tz=timezone.utc),
                        int(r["red"]),
                        int(r["ir"]),
                        int(r["raw_spo2_u86"]) if r.get("raw_spo2_u86") is not None else None,
                    )
                    for r in spo2_rows
                    if r.get("ts") is not None and r.get("red") is not None and r.get("ir") is not None
                ],
            )

        temp_rows = streams.get("skin_temp", [])
        if temp_rows:
            cur.executemany(
                """
                INSERT INTO skin_temp_samples (device_id, ts, raw)
                VALUES (%s, %s, %s)
                ON CONFLICT (device_id, ts) DO NOTHING;
                """,
                [
                    (device_id, datetime.fromtimestamp(r["ts"], tz=timezone.utc), int(r["raw"]))
                    for r in temp_rows
                    if r.get("ts") is not None and r.get("raw") is not None
                ],
            )

        resp_rows = streams.get("resp", [])
        if resp_rows:
            cur.executemany(
                """
                INSERT INTO resp_samples (device_id, ts, raw)
                VALUES (%s, %s, %s)
                ON CONFLICT (device_id, ts) DO NOTHING;
                """,
                [
                    (device_id, datetime.fromtimestamp(r["ts"], tz=timezone.utc), int(r["raw"]))
                    for r in resp_rows
                    if r.get("ts") is not None and r.get("raw") is not None
                ],
            )

        grav_rows = streams.get("gravity", [])
        if grav_rows:
            cur.executemany(
                """
                INSERT INTO gravity_samples (device_id, ts, x, y, z)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (device_id, ts) DO NOTHING;
                """,
                [
                    (
                        device_id,
                        datetime.fromtimestamp(r["ts"], tz=timezone.utc),
                        float(r["x"]),
                        float(r["y"]),
                        float(r["z"]),
                    )
                    for r in grav_rows
                    if r.get("ts") is not None
                    and r.get("x") is not None
                    and r.get("y") is not None
                    and r.get("z") is not None
                ],
            )

        event_rows = streams.get("events", [])
        if event_rows:
            cur.executemany(
                """
                INSERT INTO device_events (device_id, ts, kind, payload)
                VALUES (%s, %s, %s, %s::jsonb)
                ON CONFLICT (device_id, ts, kind) DO NOTHING;
                """,
                [
                    (
                        device_id,
                        datetime.fromtimestamp(r["ts"], tz=timezone.utc),
                        str(r["kind"]),
                        json.dumps(r.get("payload") or {}),
                    )
                    for r in event_rows
                    if r.get("ts") is not None and r.get("kind") is not None
                ],
            )

    def upsert_manual_workout(self, req: ManualWorkoutRequest) -> str:
        workout_id = req.workout_id or str(uuid.uuid4())
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO devices (device_id, last_seen)
                    VALUES (%s, now())
                    ON CONFLICT (device_id) DO UPDATE SET last_seen = now();
                    """,
                    (req.device_id,),
                )
                cur.execute(
                    """
                    INSERT INTO manual_workouts (
                        workout_id, device_id, category, start_ts, end_ts,
                        srpe, tags, notes, hrmax_used,
                        recovery_protocol, tz_offset_min, active_duration_s,
                        updated_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
                    ON CONFLICT (workout_id) DO UPDATE SET
                        device_id = EXCLUDED.device_id,
                        category = EXCLUDED.category,
                        start_ts = EXCLUDED.start_ts,
                        end_ts = EXCLUDED.end_ts,
                        srpe = EXCLUDED.srpe,
                        tags = EXCLUDED.tags,
                        notes = EXCLUDED.notes,
                        hrmax_used = EXCLUDED.hrmax_used,
                        recovery_protocol = EXCLUDED.recovery_protocol,
                        tz_offset_min = EXCLUDED.tz_offset_min,
                        active_duration_s = EXCLUDED.active_duration_s,
                        updated_at = now();
                    """,
                    (
                        workout_id,
                        req.device_id,
                        req.category,
                        req.start_ts,
                        req.end_ts,
                        req.srpe,
                        req.tags,
                        req.notes,
                        req.hrmax_used,
                        req.recovery_protocol,
                        req.tz_offset_min,
                        req.active_duration_s,
                    ),
                )
            conn.commit()
        return "upserted"

    def get_manual_workout_meta(self, workout_id: str) -> dict[str, Any] | None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT device_id, start_ts, end_ts, tz_offset_min
                FROM manual_workouts
                WHERE workout_id = %s;
                """,
                (workout_id,),
            )
            row = cur.fetchone()
        if row is None:
            return None
        return {
            "device_id": row[0],
            "start_ts": row[1],
            "end_ts": row[2],
            "tz_offset_min": row[3],
        }

    def get_workout_summary(
        self,
        workout_id: str,
        formula_version: str | None = None,
    ) -> DailyWorkoutSummaryResponse | None:
        fv = formula_version or FORMULA_VERSION
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT mw.workout_id, mw.category, mw.start_ts, mw.end_ts,
                       mw.srpe, mw.recovery_protocol, mw.active_duration_s, mw.tz_offset_min,
                       mw.tags, mw.notes,
                       dwm.avg_hr, dwm.peak_hr, dwm.robust_peak_hr,
                       dwm.trimp, dwm.strain, dwm.srpe_load, dwm.hybrid_load,
                       dwm.hrr_1min, dwm.hrr_2min, dwm.time_above_85_hrmax_s,
                       dwm.zone_time_pct, COALESCE(dwm.hrmax_used, mw.hrmax_used),
                       dwm.calories_kcal
                FROM manual_workouts mw
                LEFT JOIN derived_workout_metrics dwm
                  ON dwm.workout_id = mw.workout_id AND dwm.formula_version = %s
                WHERE mw.workout_id = %s;
                """,
                (fv, workout_id),
            )
            row = cur.fetchone()
        if row is None:
            return None
        return _row_to_workout_summary(row)

    def get_device_hrmax_state(
        self,
        device_id: str,
        as_of_day: date,
        formula_version: str | None = None,
    ) -> dict[str, Any]:
        fv = formula_version or FORMULA_VERSION
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    MAX(day) AS latest_day,
                    MAX(CASE WHEN day <= %s THEN (metadata->>'hrmax_used')::double precision END) AS max_upto,
                    MIN(CASE WHEN day > %s THEN (metadata->>'hrmax_used')::double precision END) AS min_after
                FROM derived_daily_metrics
                WHERE device_id = %s AND formula_version = %s;
                """,
                (as_of_day, as_of_day, device_id, fv),
            )
            row = cur.fetchone()
        if row is None:
            return {
                "latest_computed_day": None,
                "max_hrmax_upto_day": None,
                "min_hrmax_after_day": None,
            }
        return {
            "latest_computed_day": row[0],
            "max_hrmax_upto_day": float(row[1]) if row[1] is not None else None,
            "min_hrmax_after_day": float(row[2]) if row[2] is not None else None,
        }

    def delete_manual_workout(self, workout_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM derived_workout_metrics WHERE workout_id = %s;",
                    (workout_id,),
                )
                cur.execute(
                    """
                    DELETE FROM manual_workouts
                    WHERE workout_id = %s
                    RETURNING device_id, start_ts, end_ts, tz_offset_min;
                    """,
                    (workout_id,),
                )
                row = cur.fetchone()
            conn.commit()
        if row is None:
            return None
        return {
            "device_id": row[0],
            "start_ts": row[1],
            "end_ts": row[2],
            "tz_offset_min": row[3],
        }

    def upsert_user_profile(self, req: UserProfileRequest) -> UserProfileResponse:
        eff_ts = _effective_from_ts(req.effective_from)
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO devices (device_id)
                    VALUES (%s)
                    ON CONFLICT (device_id) DO NOTHING;
                    """,
                    (req.device_id,),
                )
                cur.execute(
                    """
                    INSERT INTO user_profile_history (
                        device_id, effective_from, height_cm, weight_kg,
                        birth_date, sex, hrmax_override, sleep_target_min, notes
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (device_id, effective_from) DO UPDATE SET
                        height_cm = EXCLUDED.height_cm,
                        weight_kg = EXCLUDED.weight_kg,
                        birth_date = EXCLUDED.birth_date,
                        sex = EXCLUDED.sex,
                        hrmax_override = EXCLUDED.hrmax_override,
                        sleep_target_min = EXCLUDED.sleep_target_min,
                        notes = EXCLUDED.notes
                    RETURNING device_id, effective_from, birth_date, sex,
                              height_cm, weight_kg, sleep_target_min, hrmax_override, notes;
                    """,
                    (
                        req.device_id,
                        eff_ts,
                        req.height_cm,
                        req.weight_kg,
                        req.birth_date,
                        req.sex,
                        req.hrmax_override,
                        req.sleep_target_min,
                        req.notes,
                    ),
                )
                row = cur.fetchone()
            conn.commit()
        return _row_to_user_profile(row)

    def get_latest_user_profile(
        self,
        device_id: str,
        as_of: date | datetime | None = None,
    ) -> UserProfileResponse | None:
        with self._connect() as conn, conn.cursor() as cur:
            if as_of is None:
                cur.execute(
                    """
                    SELECT device_id, effective_from, birth_date, sex,
                           height_cm, weight_kg, sleep_target_min, hrmax_override, notes
                    FROM user_profile_history
                    WHERE device_id = %s
                    ORDER BY effective_from DESC, id DESC
                    LIMIT 1;
                    """,
                    (device_id,),
                )
            else:
                as_of_dt = (
                    as_of
                    if isinstance(as_of, datetime)
                    else datetime.combine(as_of, time.max, tzinfo=timezone.utc)
                )
                cur.execute(
                    """
                    SELECT device_id, effective_from, birth_date, sex,
                           height_cm, weight_kg, sleep_target_min, hrmax_override, notes
                    FROM user_profile_history
                    WHERE device_id = %s AND effective_from <= %s
                    ORDER BY effective_from DESC, id DESC
                    LIMIT 1;
                    """,
                    (device_id, as_of_dt),
                )
            row = cur.fetchone()
        if row is None:
            return None
        return _row_to_user_profile(row)

    def get_user_profile_history(
        self,
        device_id: str,
        limit: int = 50,
    ) -> UserProfileHistoryResponse:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT device_id, effective_from, birth_date, sex,
                       height_cm, weight_kg, sleep_target_min, hrmax_override, notes
                FROM user_profile_history
                WHERE device_id = %s
                ORDER BY effective_from DESC, id DESC
                LIMIT %s;
                """,
                (device_id, limit),
            )
            items = [_row_to_user_profile(row) for row in cur.fetchall()]
        return UserProfileHistoryResponse(
            device_id=device_id,
            count=len(items),
            items=items,
        )

    def _load_profile_snapshots(self, cur: Any, device_id: str) -> list[UserProfileSnapshot]:
        cur.execute(
            """
            SELECT effective_from, height_cm, weight_kg, birth_date, sex,
                   hrmax_override, sleep_target_min
            FROM user_profile_history
            WHERE device_id = %s
            ORDER BY effective_from ASC, id ASC;
            """,
            (device_id,),
        )
        return [
            UserProfileSnapshot(
                effective_from=row[0],
                height_cm=row[1],
                weight_kg=row[2],
                birth_date=row[3],
                sex=row[4],
                hrmax_override=row[5],
                sleep_target_min=int(row[6]),
            )
            for row in cur.fetchall()
        ]

    def _load_batch_tz_spans(self, cur: Any, device_id: str) -> list[TimeZoneSpan]:
        cur.execute(
            """
            SELECT EXTRACT(EPOCH FROM start_ts)::bigint,
                   EXTRACT(EPOCH FROM end_ts)::bigint,
                   tz_offset_min
            FROM raw_batches
            WHERE device_id = %s
              AND tz_offset_min IS NOT NULL
              AND start_ts IS NOT NULL
              AND end_ts IS NOT NULL
            ORDER BY start_ts ASC;
            """,
            (device_id,),
        )
        return [
            TimeZoneSpan(start_ts=int(r[0]), end_ts=int(r[1]), tz_offset_min=int(r[2]))
            for r in cur.fetchall()
        ]

    def _load_recompute_window_on_cursor(
        self,
        cur: Any,
        device_id: str,
        start_day: date,
        end_day: date,
        *,
        warmup_days: int = 60,
        tz_offset_min: int | None = None,
        batch_tz_spans: list[TimeZoneSpan],
        raw_max_dt: datetime | None,
    ) -> RecomputeInputs:
        warmup_start_day = start_day - timedelta(days=max(0, warmup_days))
        load_start_dt = datetime.combine(
            warmup_start_day - timedelta(days=LOOKBACK_BUFFER_DAYS),
            time.min,
            tzinfo=timezone.utc,
        )
        load_end_dt = datetime.combine(
            end_day + timedelta(days=HORIZON_LOAD_DAYS),
            time.max,
            tzinfo=timezone.utc,
        )

        cur.execute(
            """
            SELECT EXTRACT(EPOCH FROM ts)::bigint, bpm
            FROM hr_samples
            WHERE device_id = %s AND ts >= %s AND ts <= %s
            ORDER BY ts ASC;
            """,
            (device_id, load_start_dt, load_end_dt),
        )
        hr_by_sec = {int(ts): float(bpm) for ts, bpm in cur.fetchall()}

        cur.execute(
            """
            SELECT EXTRACT(EPOCH FROM ts)::bigint, seq, rr_ms
            FROM rr_intervals
            WHERE device_id = %s AND ts >= %s AND ts <= %s
            ORDER BY ts ASC, seq ASC;
            """,
            (device_id, load_start_dt, load_end_dt),
        )
        rr_samples = [
            RRSample(ts=int(ts), seq=int(seq), rr_ms=int(rr))
            for ts, seq, rr in cur.fetchall()
        ]

        cur.execute(
            """
            SELECT EXTRACT(EPOCH FROM ts)::bigint, x, y, z
            FROM gravity_samples
            WHERE device_id = %s AND ts >= %s AND ts <= %s
            ORDER BY ts ASC;
            """,
            (device_id, load_start_dt, load_end_dt),
        )
        grav_by_sec = {
            int(ts): (float(x), float(y), float(z))
            for ts, x, y, z in cur.fetchall()
        }

        cur.execute(
            """
            SELECT workout_id,
                   EXTRACT(EPOCH FROM start_ts)::bigint,
                   EXTRACT(EPOCH FROM end_ts)::bigint,
                   srpe,
                   recovery_protocol,
                   active_duration_s,
                   tz_offset_min,
                   category
            FROM manual_workouts
            WHERE device_id = %s
            ORDER BY start_ts ASC;
            """,
            (device_id,),
        )
        manual_workouts = [
            ManualWorkoutInput(
                workout_id=str(row[0]),
                start_ts=int(row[1]),
                end_ts=int(row[2]),
                srpe=int(row[3]) if row[3] is not None else None,
                recovery_protocol=str(row[4] or "unknown"),
                active_duration_s=int(row[5]) if row[5] is not None else None,
                tz_offset_min=int(row[6]) if row[6] is not None else None,
                category=str(row[7] or "other") if len(row) > 7 else "other",
            )
            for row in cur.fetchall()
        ]

        # Ensure older historical workouts (< lookback window) have HR samples for HRmax upward-only
        lookback_epoch = _to_epoch_int(load_start_dt)
        for wk in manual_workouts:
            if wk.start_ts < lookback_epoch:
                cur.execute(
                    """
                    SELECT EXTRACT(EPOCH FROM ts)::bigint, bpm
                    FROM hr_samples
                    WHERE device_id = %s AND ts >= %s AND ts <= %s
                    ORDER BY ts ASC;
                    """,
                    (
                        device_id,
                        datetime.fromtimestamp(wk.start_ts, tz=timezone.utc),
                        datetime.fromtimestamp(wk.end_ts, tz=timezone.utc),
                    ),
                )
                for ts, bpm in cur.fetchall():
                    hr_by_sec.setdefault(int(ts), float(bpm))

        profiles = self._load_profile_snapshots(cur, device_id)

        tz_spans = list(batch_tz_spans)
        if tz_offset_min is not None:
            tz_spans.insert(
                0,
                TimeZoneSpan(
                    start_ts=0,
                    end_ts=_to_epoch_int(load_end_dt) + 86400,
                    tz_offset_min=tz_offset_min,
                ),
            )

        as_of_ts = _to_epoch_int(raw_max_dt) if raw_max_dt is not None else None
        has_data = bool(hr_by_sec or rr_samples or grav_by_sec or manual_workouts)
        return RecomputeInputs(
            device_id=device_id,
            start_day=start_day,
            end_day=end_day,
            warmup_start_day=warmup_start_day,
            hr_by_sec=hr_by_sec,
            rr_samples=rr_samples,
            grav_by_sec=grav_by_sec,
            manual_workouts=manual_workouts,
            user_profile_history=profiles,
            tz_spans=tz_spans,
            as_of_ts=as_of_ts,
            has_data=has_data,
        )

    def load_recompute_inputs(
        self,
        device_id: str,
        start_day: date,
        end_day: date,
        warmup_days: int = 60,
        tz_offset_min: int | None = None,
    ) -> RecomputeInputs:
        """Load raw streams, workouts, profiles, and tz spans read-only (zero writes, zero locks)."""
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT MAX(ts) FROM (
                    SELECT MAX(ts) AS ts FROM hr_samples WHERE device_id = %s
                    UNION ALL SELECT MAX(ts) FROM rr_intervals WHERE device_id = %s
                    UNION ALL SELECT MAX(ts) FROM gravity_samples WHERE device_id = %s
                ) raw_bounds;
                """,
                (device_id, device_id, device_id),
            )
            row = cur.fetchone()
            raw_max_dt = row[0] if row is not None else None
            batch_tz_spans = self._load_batch_tz_spans(cur, device_id)
            return self._load_recompute_window_on_cursor(
                cur=cur,
                device_id=device_id,
                start_day=start_day,
                end_day=end_day,
                warmup_days=warmup_days,
                tz_offset_min=tz_offset_min,
                batch_tz_spans=batch_tz_spans,
                raw_max_dt=raw_max_dt,
            )

    def _load_manual_workouts_on_cursor(
        self,
        cur: Any,
        device_id: str,
    ) -> list[ManualWorkoutInput]:
        cur.execute(
            """
            SELECT workout_id,
                   EXTRACT(EPOCH FROM start_ts)::bigint,
                   EXTRACT(EPOCH FROM end_ts)::bigint,
                   srpe,
                   recovery_protocol,
                   active_duration_s,
                   tz_offset_min,
                   category
            FROM manual_workouts
            WHERE device_id = %s
            ORDER BY start_ts ASC;
            """,
            (device_id,),
        )
        return [
            ManualWorkoutInput(
                workout_id=str(row[0]),
                start_ts=int(row[1]),
                end_ts=int(row[2]),
                srpe=int(row[3]) if row[3] is not None else None,
                recovery_protocol=str(row[4] or "unknown"),
                active_duration_s=int(row[5]) if row[5] is not None else None,
                tz_offset_min=int(row[6]) if row[6] is not None else None,
                category=str(row[7] or "other") if len(row) > 7 else "other",
            )
            for row in cur.fetchall()
        ]

    @contextmanager
    def open_recompute_stream(
        self,
        device_id: str,
        start_day: date,
        end_day: date,
        warmup_days: int = 60,
        tz_offset_min: int | None = None,
    ) -> Iterator[tuple[StreamedRecomputeMeta, RawChunkLoader]]:
        """Open a strictly read-only chunked stream context (SELECT only, zero writes/locks/commits)."""
        warmup_start_day = start_day - timedelta(days=max(0, warmup_days))
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT MAX(ts) FROM (
                    SELECT MAX(ts) AS ts FROM hr_samples WHERE device_id = %s
                    UNION ALL SELECT MAX(ts) FROM rr_intervals WHERE device_id = %s
                    UNION ALL SELECT MAX(ts) FROM gravity_samples WHERE device_id = %s
                ) raw_bounds;
                """,
                (device_id, device_id, device_id),
            )
            row_max = cur.fetchone()
            raw_max_dt = row_max[0] if row_max is not None else None

            cur.execute(
                """
                SELECT MIN(ts) FROM (
                    SELECT MIN(ts) AS ts FROM hr_samples WHERE device_id = %s
                    UNION ALL SELECT MIN(ts) FROM rr_intervals WHERE device_id = %s
                    UNION ALL SELECT MIN(ts) FROM gravity_samples WHERE device_id = %s
                ) raw_min_bounds;
                """,
                (device_id, device_id, device_id),
            )
            row_min = cur.fetchone()
            raw_min_dt = row_min[0] if row_min is not None else None

            batch_tz_spans = self._load_batch_tz_spans(cur, device_id)
            manual_workouts = self._load_manual_workouts_on_cursor(cur, device_id)
            profiles = self._load_profile_snapshots(cur, device_id)

            tz_spans = list(batch_tz_spans)
            if tz_offset_min is not None:
                load_end_dt = datetime.combine(
                    end_day + timedelta(days=HORIZON_LOAD_DAYS),
                    time.max,
                    tzinfo=timezone.utc,
                )
                tz_spans.insert(
                    0,
                    TimeZoneSpan(
                        start_ts=0,
                        end_ts=_to_epoch_int(load_end_dt) + 86400,
                        tz_offset_min=tz_offset_min,
                    ),
                )

            if raw_min_dt is not None:
                raw_min_day = resolve_local_day(raw_min_dt, tz_offset_min) - timedelta(days=1)
                eval_start_day = min(start_day, max(warmup_start_day, raw_min_day))
            elif raw_max_dt is None and not manual_workouts:
                eval_start_day = start_day
            else:
                eval_start_day = warmup_start_day

            as_of_ts = _to_epoch_int(raw_max_dt) if raw_max_dt is not None else None
            ped_start_dt, ped_end_dt = _day_window_utc_bounds(start_day, end_day)
            pedometer_buckets = self._load_pedometer_buckets_on_cursor(
                cur, device_id, ped_start_dt, ped_end_dt
            )
            meta = StreamedRecomputeMeta(
                device_id=device_id,
                start_day=start_day,
                end_day=end_day,
                warmup_start_day=warmup_start_day,
                eval_start_day=eval_start_day,
                manual_workouts=manual_workouts,
                user_profile_history=profiles,
                tz_spans=tz_spans,
                as_of_ts=as_of_ts,
                pedometer_buckets=pedometer_buckets,
            )
            yield meta, _PostgresRawChunkLoader(cur, device_id)

    def _load_prior_derived_rows_on_cursor(
        self,
        cur: Any,
        device_id: str,
        formula_version: str,
        before_day: date,
    ) -> tuple[
        list[tuple[Any, ...]],
        dict[str, float | None],
    ]:
        cur.execute(
            """
            SELECT day, ln_rmssd, resting_hr, efficiency,
                   sleep_start, sleep_end, tz_offset_min, metadata, resp_rate_bpm,
                   (metadata->>'skin_temp_raw_night')::double precision
            FROM derived_daily_metrics
            WHERE device_id = %s
              AND formula_version = %s
              AND day < %s
            ORDER BY day ASC;
            """,
            (device_id, formula_version, before_day),
        )
        prior_daily: list[tuple[Any, ...]] = []
        for row in cur.fetchall():
            meta_raw = row[7]
            meta = (
                meta_raw
                if isinstance(meta_raw, dict)
                else (json.loads(meta_raw) if meta_raw else {})
            )
            resp_val = row[8] if len(row) > 8 else meta.get("resp_rate_bpm")
            skin_val = row[9] if len(row) > 9 else meta.get("skin_temp_raw_night")
            prior_daily.append(
                (row[0], row[1], row[2], row[3], row[4], row[5], row[6], meta, resp_val, skin_val)
            )

        cur.execute(
            """
            SELECT dwm.workout_id, dwm.robust_peak_hr
            FROM derived_workout_metrics dwm
            JOIN manual_workouts mw ON mw.workout_id = dwm.workout_id
            WHERE mw.device_id = %s
              AND dwm.formula_version = %s;
            """,
            (device_id, formula_version),
        )
        wk_peaks: dict[str, float | None] = {
            str(r[0]): (float(r[1]) if r[1] is not None else None)
            for r in cur.fetchall()
        }
        return prior_daily, wk_peaks

    def recompute_device_metrics(
        self,
        device_id: str,
        start_day: date | None = None,
        end_day: date | None = None,
        formula_version: str | None = None,
        tz_offset_min: int | None = None,
    ) -> RecomputeResponse:
        fv = formula_version or FORMULA_VERSION

        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s));", (device_id,))

                cur.execute(
                    """
                    SELECT MIN(ts), MAX(ts) FROM (
                        SELECT MIN(ts) AS ts FROM hr_samples WHERE device_id = %s
                        UNION ALL SELECT MAX(ts) FROM hr_samples WHERE device_id = %s
                        UNION ALL SELECT MIN(ts) FROM rr_intervals WHERE device_id = %s
                        UNION ALL SELECT MAX(ts) FROM rr_intervals WHERE device_id = %s
                        UNION ALL SELECT MIN(ts) FROM gravity_samples WHERE device_id = %s
                        UNION ALL SELECT MAX(ts) FROM gravity_samples WHERE device_id = %s
                    ) raw_bounds;
                    """,
                    (device_id, device_id, device_id, device_id, device_id, device_id),
                )
                raw_min_dt, raw_max_dt = cur.fetchone()

                cur.execute(
                    "SELECT MIN(start_ts), MAX(end_ts) FROM manual_workouts WHERE device_id = %s;",
                    (device_id,),
                )
                wk_min_dt, wk_max_dt = cur.fetchone()

                cur.execute(
                    "SELECT MIN(start_ts), MAX(end_ts) FROM ios_pedometer_buckets WHERE device_id = %s;",
                    (device_id,),
                )
                ped_row = cur.fetchone()
                ped_min_dt, ped_max_dt = ped_row if ped_row is not None else (None, None)

                bound_starts = [d for d in (raw_min_dt, wk_min_dt, ped_min_dt) if d is not None]
                bound_ends = [d for d in (raw_max_dt, wk_max_dt, ped_max_dt) if d is not None]
                if not bound_starts or not bound_ends:
                    conn.commit()
                    return RecomputeResponse(
                        device_id=device_id,
                        formula_version=fv,
                        days_recomputed=0,
                        start_day=start_day,
                        end_day=end_day,
                        sleep_sessions_written=0,
                        workouts_written=0,
                    )

                batch_tz_spans = self._load_batch_tz_spans(cur, device_id)

                min_dt = min(bound_starts)
                max_dt = max(bound_ends)
                write_start_day = start_day or resolve_local_day(min_dt, tz_offset_min)
                write_end_day = end_day or resolve_local_day(max_dt, tz_offset_min)

                if write_end_day < write_start_day:
                    conn.commit()
                    return RecomputeResponse(
                        device_id=device_id,
                        formula_version=fv,
                        days_recomputed=0,
                        start_day=write_start_day,
                        end_day=write_end_day,
                        sleep_sessions_written=0,
                        workouts_written=0,
                    )

                manual_workouts = self._load_manual_workouts_on_cursor(cur, device_id)
                profiles = self._load_profile_snapshots(cur, device_id)

                tz_spans = list(batch_tz_spans)
                if tz_offset_min is not None:
                    load_end_dt = datetime.combine(
                        write_end_day + timedelta(days=HORIZON_LOAD_DAYS),
                        time.max,
                        tzinfo=timezone.utc,
                    )
                    tz_spans.insert(
                        0,
                        TimeZoneSpan(
                            start_ts=0,
                            end_ts=_to_epoch_int(load_end_dt) + 86400,
                            tz_offset_min=tz_offset_min,
                        ),
                    )

                warmup_start_day = write_start_day - timedelta(days=60)
                first_data_day = resolve_local_day(min_dt, tz_offset_min)
                effective_lookback_start = min(write_start_day, max(warmup_start_day, first_data_day))

                prior_daily_rows, cached_wk_peaks = self._load_prior_derived_rows_on_cursor(
                    cur=cur,
                    device_id=device_id,
                    formula_version=fv,
                    before_day=write_start_day,
                )
                eval_start_day, prior_context = _build_prior_context_and_eval_start(
                    write_start_day=write_start_day,
                    effective_lookback_start=effective_lookback_start,
                    prior_daily_rows=prior_daily_rows,
                    cached_workout_peaks=cached_wk_peaks,
                    manual_workouts=manual_workouts,
                    tz_offset_min=tz_offset_min,
                )

                as_of_ts = _to_epoch_int(raw_max_dt) if raw_max_dt is not None else None
                ped_start_dt, ped_end_dt = _day_window_utc_bounds(write_start_day, write_end_day)
                pedometer_buckets = self._load_pedometer_buckets_on_cursor(
                    cur, device_id, ped_start_dt, ped_end_dt
                )
                result = recompute_streamed(
                    start_day=write_start_day,
                    end_day=write_end_day,
                    eval_start_day=eval_start_day,
                    raw_loader=_PostgresRawChunkLoader(cur, device_id),
                    manual_workouts=manual_workouts,
                    user_profile_history=profiles,
                    tz_spans=tz_spans,
                    default_tz_name=DEFAULT_TZ_NAME,
                    as_of_ts=as_of_ts,
                    formula_version=fv,
                    prior_context=prior_context,
                    pedometer_buckets=pedometer_buckets,
                )

                sleep_written, workouts_written = self._persist_recompute_result(
                    cur=cur,
                    device_id=device_id,
                    result=result,
                    write_start_day=write_start_day,
                    write_end_day=write_end_day,
                )
            conn.commit()

        return RecomputeResponse(
            device_id=device_id,
            formula_version=fv,
            days_recomputed=len(result.days),
            start_day=write_start_day,
            end_day=write_end_day,
            sleep_sessions_written=sleep_written,
            workouts_written=workouts_written,
        )

    @staticmethod
    def _persist_recompute_result(
        cur: Any,
        device_id: str,
        result: RecomputeRangeResult,
        write_start_day: date,
        write_end_day: date,
    ) -> tuple[int, int]:
        fv = result.formula_version
        win_start_dt, win_end_dt = _day_window_utc_bounds(write_start_day, write_end_day)

        # Fix B-03: Remove any stale sleep sessions for target Biometric Days before inserting
        cur.execute(
            """
            DELETE FROM derived_sleep_sessions
            WHERE device_id = %s
              AND formula_version = %s
              AND (
                  biometric_day BETWEEN %s AND %s
                  OR (biometric_day IS NULL AND end_ts >= %s AND end_ts < %s)
              );
            """,
            (device_id, fv, write_start_day, write_end_day, win_start_dt, win_end_dt),
        )

        sleep_rows: list[tuple[Any, ...]] = []
        for day_out in result.days:
            for sess in day_out.sleep_sessions:
                stages_json = json.dumps(
                    [{"ts": ep.ts, "stage": ep.stage} for ep in sess.stages]
                )
                sess_meta_json = json.dumps(_build_sleep_session_metadata(sess))
                sleep_rows.append(
                    (
                        device_id,
                        datetime.fromtimestamp(sess.start_ts, tz=timezone.utc),
                        fv,
                        datetime.fromtimestamp(sess.end_ts, tz=timezone.utc),
                        sess.efficiency_spt,
                        day_out.rhr_bpm if not sess.is_nap else None,
                        day_out.hrv_rmssd_ms if not sess.is_nap else None,
                        stages_json,
                        day_out.biometric_day,
                        bool(sess.is_nap),
                        sess.spt_min,
                        sess.tst_min,
                        sess.waso_min,
                        sess.coverage_pct,
                        day_out.rr_coverage_pct if not sess.is_nap else None,
                        sess.unknown_min,
                        sess_meta_json,
                    )
                )

        if sleep_rows:
            cur.executemany(
                """
                INSERT INTO derived_sleep_sessions (
                    device_id, start_ts, formula_version, end_ts,
                    efficiency, resting_hr, avg_hrv, stages,
                    biometric_day, is_nap, spt_min, tst_min, waso_min,
                    coverage_pct, rr_coverage_pct, unknown_min, metadata,
                    computed_at
                )
                VALUES (
                    %s, %s, %s, %s,
                    %s, %s, %s, %s::jsonb,
                    %s, %s, %s, %s, %s,
                    %s, %s, %s, %s::jsonb,
                    now()
                )
                ON CONFLICT (device_id, start_ts, formula_version) DO UPDATE SET
                    end_ts = EXCLUDED.end_ts,
                    efficiency = EXCLUDED.efficiency,
                    resting_hr = EXCLUDED.resting_hr,
                    avg_hrv = EXCLUDED.avg_hrv,
                    stages = EXCLUDED.stages,
                    biometric_day = EXCLUDED.biometric_day,
                    is_nap = EXCLUDED.is_nap,
                    spt_min = EXCLUDED.spt_min,
                    tst_min = EXCLUDED.tst_min,
                    waso_min = EXCLUDED.waso_min,
                    coverage_pct = EXCLUDED.coverage_pct,
                    rr_coverage_pct = EXCLUDED.rr_coverage_pct,
                    unknown_min = EXCLUDED.unknown_min,
                    metadata = EXCLUDED.metadata,
                    computed_at = now();
                """,
                sleep_rows,
            )

        # Clean up stale derived_workout_metrics in the recomputed day windows
        if result.days:
            bounds = [_workout_bounds_for_day(d) for d in result.days]
            min_wk_lo = datetime.fromtimestamp(min(b[0] for b in bounds), tz=timezone.utc)
            max_wk_hi = datetime.fromtimestamp(max(b[1] for b in bounds), tz=timezone.utc)
            computed_wk_ids = list(result.workout_results.keys())
            if computed_wk_ids:
                cur.execute(
                    """
                    DELETE FROM derived_workout_metrics dwm
                    USING manual_workouts mw
                    WHERE dwm.workout_id = mw.workout_id
                      AND mw.device_id = %s
                      AND dwm.formula_version = %s
                      AND mw.start_ts >= %s
                      AND mw.start_ts < %s
                      AND NOT (dwm.workout_id = ANY(%s));
                    """,
                    (device_id, fv, min_wk_lo, max_wk_hi, computed_wk_ids),
                )
            else:
                cur.execute(
                    """
                    DELETE FROM derived_workout_metrics dwm
                    USING manual_workouts mw
                    WHERE dwm.workout_id = mw.workout_id
                      AND mw.device_id = %s
                      AND dwm.formula_version = %s
                      AND mw.start_ts >= %s
                      AND mw.start_ts < %s;
                    """,
                    (device_id, fv, min_wk_lo, max_wk_hi),
                )

        wk_rows: list[tuple[Any, ...]] = []
        for wk_id, wres in result.workout_results.items():
            wk_rows.append(
                (
                    wk_id,
                    fv,
                    wres.avg_hr,
                    int(wres.peak_hr) if wres.peak_hr is not None else None,
                    wres.strain,
                    wres.srpe_load_au,
                    wres.hybrid_load,
                    wres.calories_kcal,
                    wres.hrr_1min,
                    wres.hrr_2min,
                    json.dumps(wres.zone_time_pct),
                    wres.hrmax_used,
                    wres.trimp,
                    wres.robust_peak_hr,
                    wres.recovery_protocol,
                    int(wres.time_above_85_hrmax_s),
                    json.dumps({"hrmax_used": wres.hrmax_used}),
                )
            )
        if wk_rows:
            cur.executemany(
                """
                INSERT INTO derived_workout_metrics (
                    workout_id, formula_version, avg_hr, peak_hr, strain,
                    srpe_load, hybrid_load, calories_kcal, hrr_1min, hrr_2min, zone_time_pct,
                    hrmax_used, trimp, robust_peak_hr, recovery_protocol,
                    time_above_85_hrmax_s, metadata, computed_at
                )
                VALUES (
                    %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s::jsonb,
                    %s, %s, %s, %s,
                    %s, %s::jsonb, now()
                )
                ON CONFLICT (workout_id, formula_version) DO UPDATE SET
                    avg_hr = EXCLUDED.avg_hr,
                    peak_hr = EXCLUDED.peak_hr,
                    strain = EXCLUDED.strain,
                    srpe_load = EXCLUDED.srpe_load,
                    hybrid_load = EXCLUDED.hybrid_load,
                    calories_kcal = EXCLUDED.calories_kcal,
                    hrr_1min = EXCLUDED.hrr_1min,
                    hrr_2min = EXCLUDED.hrr_2min,
                    zone_time_pct = EXCLUDED.zone_time_pct,
                    hrmax_used = EXCLUDED.hrmax_used,
                    trimp = EXCLUDED.trimp,
                    robust_peak_hr = EXCLUDED.robust_peak_hr,
                    recovery_protocol = EXCLUDED.recovery_protocol,
                    time_above_85_hrmax_s = EXCLUDED.time_above_85_hrmax_s,
                    metadata = EXCLUDED.metadata,
                    computed_at = now();
                """,
                wk_rows,
            )

        daily_rows: list[tuple[Any, ...]] = []
        baseline_rows: list[tuple[Any, ...]] = []
        for day_out in result.days:
            ms = day_out.main_sleep
            daily_meta = _build_daily_metadata(day_out)
            daily_rows.append(
                (
                    device_id,
                    day_out.biometric_day,
                    fv,
                    day_out.total_sleep_min,
                    day_out.sleep_efficiency_pct,
                    day_out.deep_min,
                    day_out.rem_min,
                    day_out.light_min,
                    ms.disturbances if ms is not None else None,
                    day_out.sri,  # sleep_consistency
                    day_out.rhr_bpm,
                    day_out.hrv_rmssd_ms,
                    day_out.recovery_score,
                    day_out.day_strain,
                    day_out.hybrid_load,
                    datetime.fromtimestamp(ms.start_ts, tz=timezone.utc) if ms is not None else None,
                    datetime.fromtimestamp(ms.end_ts, tz=timezone.utc) if ms is not None else None,
                    json.dumps(daily_meta),
                    bool(day_out.provisional),
                    day_out.confidence,
                    bool(day_out.baseline_stale),
                    day_out.rr_coverage_pct,
                    day_out.sleep_coverage_pct,
                    day_out.worn_pct,
                    day_out.ln_rmssd,
                    day_out.trimp_day,
                    day_out.srpe_load_au,
                    day_out.sri,
                    day_out.social_jetlag_min,
                    int(day_out.tz_offset_min),
                    day_out.resp_rate_bpm,
                    day_out.skin_temp_dev_z,
                    day_out.calories_kcal,
                    day_out.spo2_pct,
                    day_out.hybrid_steps,
                )
            )
            for metric_id, snap in day_out.baselines.items():
                baseline_rows.append(
                    (
                        device_id,
                        day_out.biometric_day,
                        metric_id,
                        fv,
                        snap.ewma_mean,
                        snap.mad_sigma,
                        int(snap.valid_nights),
                        snap.days_since_last,
                        str(snap.confidence),
                        bool(snap.stale),
                    )
                )

        if daily_rows:
            cur.executemany(
                """
                INSERT INTO derived_daily_metrics (
                    device_id, day, formula_version,
                    total_sleep_min, efficiency, deep_min, rem_min, light_min, disturbances,
                    sleep_consistency, resting_hr, avg_hrv, recovery, strain, hybrid_load,
                    sleep_start, sleep_end, metadata,
                    provisional, confidence, baseline_stale,
                    rr_coverage_pct, sleep_coverage_pct, worn_pct,
                    ln_rmssd, trimp, srpe_load_au, sri, social_jetlag_min, tz_offset_min,
                    resp_rate_bpm, skin_temp_dev_z, calories_kcal, spo2_pct,
                    hybrid_steps,
                    computed_at
                )
                VALUES (
                    %s, %s, %s,
                    %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s,
                    %s, %s, %s::jsonb,
                    %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s,
                    now()
                )
                ON CONFLICT (device_id, day, formula_version) DO UPDATE SET
                    total_sleep_min = EXCLUDED.total_sleep_min,
                    efficiency = EXCLUDED.efficiency,
                    deep_min = EXCLUDED.deep_min,
                    rem_min = EXCLUDED.rem_min,
                    light_min = EXCLUDED.light_min,
                    disturbances = EXCLUDED.disturbances,
                    sleep_consistency = EXCLUDED.sleep_consistency,
                    resting_hr = EXCLUDED.resting_hr,
                    avg_hrv = EXCLUDED.avg_hrv,
                    recovery = EXCLUDED.recovery,
                    strain = EXCLUDED.strain,
                    hybrid_load = EXCLUDED.hybrid_load,
                    sleep_start = EXCLUDED.sleep_start,
                    sleep_end = EXCLUDED.sleep_end,
                    metadata = EXCLUDED.metadata,
                    provisional = EXCLUDED.provisional,
                    confidence = EXCLUDED.confidence,
                    baseline_stale = EXCLUDED.baseline_stale,
                    rr_coverage_pct = EXCLUDED.rr_coverage_pct,
                    sleep_coverage_pct = EXCLUDED.sleep_coverage_pct,
                    worn_pct = EXCLUDED.worn_pct,
                    ln_rmssd = EXCLUDED.ln_rmssd,
                    trimp = EXCLUDED.trimp,
                    srpe_load_au = EXCLUDED.srpe_load_au,
                    sri = EXCLUDED.sri,
                    social_jetlag_min = EXCLUDED.social_jetlag_min,
                    tz_offset_min = EXCLUDED.tz_offset_min,
                    resp_rate_bpm = EXCLUDED.resp_rate_bpm,
                    skin_temp_dev_z = EXCLUDED.skin_temp_dev_z,
                    calories_kcal = EXCLUDED.calories_kcal,
                    spo2_pct = EXCLUDED.spo2_pct,
                    hybrid_steps = EXCLUDED.hybrid_steps,
                    computed_at = now();
                """,
                daily_rows,
            )

        if baseline_rows:
            cur.executemany(
                """
                INSERT INTO derived_baselines (
                    device_id, day, metric_id, formula_version,
                    ewma_mean, mad_sigma, valid_nights, days_since_last,
                    confidence, stale, computed_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
                ON CONFLICT (device_id, day, metric_id, formula_version) DO UPDATE SET
                    ewma_mean = EXCLUDED.ewma_mean,
                    mad_sigma = EXCLUDED.mad_sigma,
                    valid_nights = EXCLUDED.valid_nights,
                    days_since_last = EXCLUDED.days_since_last,
                    confidence = EXCLUDED.confidence,
                    stale = EXCLUDED.stale,
                    computed_at = now();
                """,
                baseline_rows,
            )

        return len(sleep_rows), len(wk_rows)

    def get_daily_metrics(
        self,
        device_id: str,
        start_day: date | None = None,
        end_day: date | None = None,
        limit: int = 30,
        formula_version: str | None = None,
    ) -> DailyMetricsListResponse:
        fv = formula_version or FORMULA_VERSION
        with self._connect() as conn, conn.cursor() as cur:
            clauses = ["device_id = %s", "formula_version = %s"]
            params: list[Any] = [device_id, fv]
            if start_day is not None:
                clauses.append("day >= %s")
                params.append(start_day)
            if end_day is not None:
                clauses.append("day <= %s")
                params.append(end_day)
            params.append(limit)

            cur.execute(
                f"""
                SELECT device_id, day, formula_version,
                       total_sleep_min, efficiency, deep_min, rem_min, light_min, disturbances,
                       sleep_consistency, resting_hr, avg_hrv, recovery, strain, hybrid_load,
                       sleep_start, sleep_end, metadata,
                       provisional, confidence, baseline_stale,
                       rr_coverage_pct, sleep_coverage_pct, worn_pct,
                       ln_rmssd, trimp, srpe_load_au, sri, social_jetlag_min, tz_offset_min
                       , resp_rate_bpm, skin_temp_dev_z, calories_kcal, spo2_pct, hybrid_steps
                FROM derived_daily_metrics
                WHERE {' AND '.join(clauses)}
                ORDER BY day DESC
                LIMIT %s;
                """,
                tuple(params),
            )
            daily_rows = cur.fetchall()
            if not daily_rows:
                return DailyMetricsListResponse(
                    device_id=device_id,
                    formula_version=fv,
                    count=0,
                    items=[],
                )

            days = [row[1] for row in daily_rows]
            cur.execute(
                """
                SELECT start_ts, end_ts, biometric_day, is_nap,
                       spt_min, tst_min, waso_min, efficiency,
                       unknown_min, coverage_pct, rr_coverage_pct,
                       resting_hr, avg_hrv, metadata
                FROM derived_sleep_sessions
                WHERE device_id = %s
                  AND formula_version = %s
                  AND biometric_day = ANY(%s)
                ORDER BY start_ts ASC;
                """,
                (device_id, fv, days),
            )
            sleep_by_day: dict[date, list[DailySleepSessionResponse]] = {}
            for srow in cur.fetchall():
                smeta = srow[13] if isinstance(srow[13], dict) else (json.loads(srow[13]) if srow[13] else {})
                bday = srow[2]
                sleep_by_day.setdefault(bday, []).append(
                    DailySleepSessionResponse(
                        start_ts=srow[0],
                        end_ts=srow[1],
                        biometric_day=bday,
                        is_nap=bool(srow[3]),
                        spt_min=srow[4],
                        tst_min=srow[5],
                        waso_min=srow[6],
                        efficiency=srow[7],
                        deep_min=smeta.get("deep_min"),
                        rem_min=smeta.get("rem_min"),
                        light_min=smeta.get("light_min"),
                        unknown_min=srow[8],
                        disturbances=smeta.get("disturbances"),
                        coverage_pct=srow[9],
                        rr_coverage_pct=srow[10],
                        resting_hr=srow[11],
                        avg_hrv=srow[12],
                    )
                )

            min_day = min(days)
            max_day = max(days)
            wk_win_start, wk_win_end = _day_window_utc_bounds(min_day, max_day)
            cur.execute(
                """
                SELECT mw.workout_id, mw.category, mw.start_ts, mw.end_ts,
                       mw.srpe, mw.recovery_protocol, mw.active_duration_s, mw.tz_offset_min,
                       mw.tags, mw.notes,
                       dwm.avg_hr, dwm.peak_hr, dwm.robust_peak_hr,
                       dwm.trimp, dwm.strain, dwm.srpe_load, dwm.hybrid_load,
                       dwm.hrr_1min, dwm.hrr_2min, dwm.time_above_85_hrmax_s,
                       dwm.zone_time_pct, COALESCE(dwm.hrmax_used, mw.hrmax_used),
                       dwm.calories_kcal
                FROM manual_workouts mw
                LEFT JOIN derived_workout_metrics dwm
                  ON dwm.workout_id = mw.workout_id AND dwm.formula_version = %s
                WHERE mw.device_id = %s
                  AND mw.start_ts >= %s
                  AND mw.start_ts < %s
                ORDER BY mw.start_ts ASC;
                """,
                (fv, device_id, wk_win_start, wk_win_end),
            )
            all_workouts: list[DailyWorkoutSummaryResponse] = []
            for wrow in cur.fetchall():
                zpct = wrow[20]
                if isinstance(zpct, str):
                    zpct = json.loads(zpct)
                all_workouts.append(
                    DailyWorkoutSummaryResponse(
                        workout_id=str(wrow[0]),
                        category=str(wrow[1]),
                        start_ts=wrow[2],
                        end_ts=wrow[3],
                        srpe=wrow[4],
                        recovery_protocol=str(wrow[5] or "unknown"),
                        active_duration_s=wrow[6],
                        tz_offset_min=wrow[7],
                        tags=list(wrow[8] or []),
                        notes=wrow[9],
                        avg_hr=wrow[10],
                        peak_hr=wrow[11],
                        robust_peak_hr=wrow[12],
                        trimp=wrow[13],
                        strain=wrow[14],
                        srpe_load=wrow[15],
                        hybrid_load=wrow[16],
                        hrr_1min=wrow[17],
                        hrr_2min=wrow[18],
                        time_above_85_hrmax_s=wrow[19],
                        zone_time_pct=dict(zpct or {}),
                        hrmax_used=wrow[21],
                        calories_kcal=wrow[22],
                    )
                )

            profiles = self._load_profile_snapshots(cur, device_id)

        items: list[DailyMetricsItemResponse] = []
        for row in daily_rows:
            day_val = row[1]
            meta = row[17] if isinstance(row[17], dict) else (json.loads(row[17]) if row[17] else {})
            tz_off = row[29]
            recovery_val = row[12]
            sleep_target = meta.get("sleep_target_min")
            if sleep_target is None:
                sleep_target = _resolve_sleep_target_for_day(day_val, tz_off, profiles)
            total_sleep = row[3]
            sleep_perf = meta.get("sleep_performance_pct")
            if sleep_perf is None and total_sleep is not None and sleep_target:
                sleep_perf = 100.0 * float(total_sleep) / float(sleep_target)
            rec_band = meta.get("recovery_band") or _recovery_band_from_score(recovery_val)
            calibrating = bool(meta.get("calibrating", recovery_val is None))

            day_sessions = sleep_by_day.get(day_val, [])
            main_sess = next((s for s in day_sessions if not s.is_nap), None)
            day_workouts = _match_workouts_for_day(
                day=day_val,
                tz_offset_min=tz_off,
                main_sleep_start=main_sess.start_ts if main_sess else row[15],
                metadata=meta,
                workouts=all_workouts,
            )

            items.append(
                DailyMetricsItemResponse(
                    device_id=row[0],
                    day=day_val,
                    formula_version=row[2],
                    tz_offset_min=tz_off,
                    provisional=bool(row[18]),
                    calibrating=calibrating,
                    confidence=row[19],
                    baseline_stale=bool(row[20]),
                    worn_pct=row[23],
                    recovery=recovery_val,
                    recovery_band=rec_band,
                    resting_hr=row[10],
                    avg_hrv=row[11],
                    ln_rmssd=row[24],
                    sleep_target_min=int(sleep_target),
                    sleep_performance_pct=sleep_perf,
                    total_sleep_min=total_sleep,
                    spt_min=meta.get("spt_min"),
                    waso_min=meta.get("waso_min"),
                    efficiency=row[4],
                    deep_min=row[5],
                    rem_min=row[6],
                    light_min=row[7],
                    disturbances=row[8],
                    sleep_consistency=row[9],
                    sri=row[27] if row[27] is not None else row[9],
                    social_jetlag_min=row[28],
                    strain=row[13],
                    trimp=row[25],
                    hybrid_load=row[14],
                    srpe_load_au=row[26],
                    rr_coverage_pct=row[21],
                    sleep_coverage_pct=row[22],
                    sleep_start=row[15],
                    sleep_end=row[16],
                    metadata=meta,
                    sleep_sessions=day_sessions,
                    workouts=day_workouts,
                    resp_rate_bpm=row[30],
                    skin_temp_dev_z=row[31],
                    calories_kcal=row[32],
                    spo2_pct=row[33],
                    hybrid_steps=row[34] if len(row) > 34 else None,
                )
            )

        return DailyMetricsListResponse(
            device_id=device_id,
            formula_version=fv,
            count=len(items),
            items=items,
        )

    def list_devices(self) -> DevicesListResponse:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    d.device_id,
                    d.mac,
                    d.name,
                    d.firmware_version,
                    d.first_seen,
                    d.last_seen,
                    b.ts,
                    b.soc,
                    b.mv,
                    b.charging,
                    rb.latest_received_at,
                    COALESCE(rb.batch_count, 0),
                    hr.latest_hr_ts,
                    COALESCE(mw.workout_count, 0)
                FROM devices d
                LEFT JOIN LATERAL (
                    SELECT ts, soc, mv, charging
                    FROM battery_samples
                    WHERE device_id = d.device_id
                    ORDER BY ts DESC
                    LIMIT 1
                ) b ON TRUE
                LEFT JOIN LATERAL (
                    SELECT
                        MAX(received_at) FILTER (WHERE batch_id NOT LIKE 'ctrl-%') AS latest_received_at,
                        COUNT(*) AS batch_count
                    FROM raw_batches
                    WHERE device_id = d.device_id
                ) rb ON TRUE
                LEFT JOIN LATERAL (
                    SELECT MAX(ts) AS latest_hr_ts
                    FROM hr_samples
                    WHERE device_id = d.device_id
                ) hr ON TRUE
                LEFT JOIN LATERAL (
                    SELECT COUNT(*) AS workout_count
                    FROM manual_workouts
                    WHERE device_id = d.device_id
                ) mw ON TRUE
                ORDER BY d.last_seen DESC, d.device_id ASC;
                """
            )
            items: list[DeviceSummaryResponse] = []
            for row in cur.fetchall():
                latest_battery = (
                    LatestBatteryResponse(
                        ts=row[6],
                        soc=float(row[7]) if row[7] is not None else None,
                        mv=int(row[8]) if row[8] is not None else None,
                        charging=bool(row[9]) if row[9] is not None else None,
                    )
                    if row[6] is not None
                    else None
                )
                items.append(
                    DeviceSummaryResponse(
                        device_id=str(row[0]),
                        mac=row[1],
                        name=row[2],
                        firmware_version=row[3],
                        first_seen=row[4],
                        last_seen=row[5],
                        latest_battery=latest_battery,
                        latest_batch_received_at=row[10],
                        latest_hr_ts=row[12],
                        raw_batches_count=int(row[11] or 0),
                        manual_workouts_count=int(row[13] or 0),
                    )
                )
        return DevicesListResponse(count=len(items), items=items)

    def get_baselines(
        self,
        device_id: str,
        start_day: date | None = None,
        end_day: date | None = None,
        limit: int = 90,
        formula_version: str | None = None,
        metric_id: str | None = None,
    ) -> BaselinesListResponse:
        fv = formula_version or FORMULA_VERSION
        with self._connect() as conn, conn.cursor() as cur:
            day_clauses = ["device_id = %s", "formula_version = %s"]
            day_params: list[Any] = [device_id, fv]
            if start_day is not None:
                day_clauses.append("day >= %s")
                day_params.append(start_day)
            if end_day is not None:
                day_clauses.append("day <= %s")
                day_params.append(end_day)
            if metric_id is not None:
                day_clauses.append("metric_id = %s")
                day_params.append(metric_id)
            day_params.append(limit)

            outer_clauses = ["b.device_id = %s", "b.formula_version = %s"]
            outer_params: list[Any] = [device_id, fv]
            if metric_id is not None:
                outer_clauses.append("b.metric_id = %s")
                outer_params.append(metric_id)

            cur.execute(
                f"""
                WITH recent_days AS (
                    SELECT DISTINCT day
                    FROM derived_baselines
                    WHERE {' AND '.join(day_clauses)}
                    ORDER BY day DESC
                    LIMIT %s
                )
                SELECT b.day, b.metric_id, b.ewma_mean, b.mad_sigma, b.valid_nights,
                       b.days_since_last, b.confidence, b.stale, b.formula_version
                FROM derived_baselines b
                JOIN recent_days rd ON rd.day = b.day
                WHERE {' AND '.join(outer_clauses)}
                ORDER BY b.day DESC, b.metric_id ASC;
                """,
                tuple(day_params + outer_params),
            )
            items = [
                BaselineItemResponse(
                    day=row[0],
                    metric_id=str(row[1]),
                    ewma_mean=row[2],
                    mad_sigma=row[3],
                    valid_nights=int(row[4]),
                    days_since_last=int(row[5]) if row[5] is not None else None,
                    confidence=str(row[6]),
                    stale=bool(row[7]),
                    formula_version=str(row[8]),
                )
                for row in cur.fetchall()
            ]
        return BaselinesListResponse(
            device_id=device_id,
            formula_version=fv,
            count=len(items),
            items=items,
        )

    def get_sleep_detail(
        self,
        device_id: str,
        start_ts: datetime | None = None,
        day: date | None = None,
        include_naps: bool = False,
        formula_version: str | None = None,
    ) -> SleepDetailResponse | None:
        fv = formula_version or FORMULA_VERSION
        with self._connect() as conn, conn.cursor() as cur:
            if start_ts is not None:
                clauses = ["device_id = %s", "start_ts = %s", "formula_version = %s"]
                params: list[Any] = [device_id, start_ts, fv]
                if day is not None:
                    clauses.append("biometric_day = %s")
                    params.append(day)
                cur.execute(
                    f"""
                    SELECT start_ts, end_ts, biometric_day, is_nap,
                           spt_min, tst_min, waso_min, efficiency,
                           unknown_min, coverage_pct, rr_coverage_pct,
                           resting_hr, avg_hrv, metadata, stages
                    FROM derived_sleep_sessions
                    WHERE {' AND '.join(clauses)}
                    LIMIT 1;
                    """,
                    tuple(params),
                )
                selected = cur.fetchone()
                day_rows: list[Any] = []
            elif day is not None:
                cur.execute(
                    """
                    SELECT start_ts, end_ts, biometric_day, is_nap,
                           spt_min, tst_min, waso_min, efficiency,
                           unknown_min, coverage_pct, rr_coverage_pct,
                           resting_hr, avg_hrv, metadata, stages
                    FROM derived_sleep_sessions
                    WHERE device_id = %s
                      AND biometric_day = %s
                      AND formula_version = %s
                    ORDER BY is_nap ASC, start_ts ASC;
                    """,
                    (device_id, day, fv),
                )
                day_rows = cur.fetchall()
                selected = next((r for r in day_rows if not bool(r[3])), None) if day_rows else None
            else:
                return None

            if selected is None:
                return None

            naps: list[DailySleepSessionResponse] = []
            if include_naps:
                if day_rows:
                    naps = [
                        _row_to_sleep_session(r)
                        for r in day_rows
                        if bool(r[3]) and r[0] != selected[0]
                    ]
                elif selected[2] is not None:
                    cur.execute(
                        """
                        SELECT start_ts, end_ts, biometric_day, is_nap,
                               spt_min, tst_min, waso_min, efficiency,
                               unknown_min, coverage_pct, rr_coverage_pct,
                               resting_hr, avg_hrv, metadata
                        FROM derived_sleep_sessions
                        WHERE device_id = %s
                          AND biometric_day = %s
                          AND formula_version = %s
                          AND is_nap = TRUE
                          AND start_ts <> %s
                        ORDER BY start_ts ASC;
                        """,
                        (device_id, selected[2], fv, selected[0]),
                    )
                    naps = [_row_to_sleep_session(r) for r in cur.fetchall()]

            cur.execute(
                """
                SELECT date_trunc('minute', ts) AS bucket_ts,
                       AVG(bpm)::double precision AS avg_bpm,
                       MIN(bpm)::smallint AS min_bpm,
                       MAX(bpm)::smallint AS max_bpm
                FROM hr_samples
                WHERE device_id = %s
                  AND ts >= %s
                  AND ts <= %s
                GROUP BY bucket_ts
                ORDER BY bucket_ts ASC;
                """,
                (device_id, selected[0], selected[1]),
            )
            hr_series = [
                SleepHrPointResponse(
                    ts=hr_row[0],
                    avg_bpm=float(hr_row[1]),
                    min_bpm=float(hr_row[2]),
                    max_bpm=float(hr_row[3]),
                )
                for hr_row in cur.fetchall()
            ]

        base = _row_to_sleep_session(selected)
        return SleepDetailResponse(
            **base.model_dump(),
            device_id=device_id,
            formula_version=fv,
            stages=_parse_sleep_stages(selected[14]),
            hr_series_1m=hr_series,
            naps=naps,
        )

    def list_workouts(
        self,
        device_id: str,
        start_day: date | None = None,
        end_day: date | None = None,
        category: str | None = None,
        tag: str | None = None,
        limit: int = 100,
        formula_version: str | None = None,
    ) -> WorkoutsListResponse:
        fv = formula_version or FORMULA_VERSION
        with self._connect() as conn, conn.cursor() as cur:
            clauses = ["mw.device_id = %s"]
            params: list[Any] = [fv, device_id]
            if start_day is not None:
                clauses.append("mw.start_ts >= %s")
                params.append(datetime.combine(start_day - timedelta(days=1), time.min, tzinfo=timezone.utc))
            if end_day is not None:
                clauses.append("mw.start_ts < %s")
                params.append(datetime.combine(end_day + timedelta(days=2), time.min, tzinfo=timezone.utc))
            if category is not None:
                clauses.append("mw.category = %s")
                params.append(category)
            if tag is not None:
                clauses.append("%s = ANY(mw.tags)")
                params.append(tag)

            limit_sql = ""
            if start_day is None and end_day is None:
                limit_sql = "LIMIT %s"
                params.append(limit)

            cur.execute(
                f"""
                SELECT mw.workout_id, mw.category, mw.start_ts, mw.end_ts,
                       mw.srpe, mw.recovery_protocol, mw.active_duration_s, mw.tz_offset_min,
                       mw.tags, mw.notes,
                       dwm.avg_hr, dwm.peak_hr, dwm.robust_peak_hr,
                       dwm.trimp, dwm.strain, dwm.srpe_load, dwm.hybrid_load,
                       dwm.hrr_1min, dwm.hrr_2min, dwm.time_above_85_hrmax_s,
                       dwm.zone_time_pct, COALESCE(dwm.hrmax_used, mw.hrmax_used),
                       dwm.calories_kcal
                FROM manual_workouts mw
                LEFT JOIN derived_workout_metrics dwm
                  ON dwm.workout_id = mw.workout_id AND dwm.formula_version = %s
                WHERE {' AND '.join(clauses)}
                ORDER BY mw.start_ts DESC
                {limit_sql};
                """,
                tuple(params),
            )
            items: list[DailyWorkoutSummaryResponse] = []
            for row in cur.fetchall():
                wk = _row_to_workout_summary(row)
                if start_day is not None or end_day is not None:
                    wk_day = resolve_local_day(wk.start_ts, wk.tz_offset_min)
                    if start_day is not None and wk_day < start_day:
                        continue
                    if end_day is not None and wk_day > end_day:
                        continue
                items.append(wk)
                if len(items) >= limit:
                    break
        return WorkoutsListResponse(
            device_id=device_id,
            formula_version=fv,
            count=len(items),
            items=items,
        )

    def get_workout_series(
        self,
        workout_id: str,
        device_id: str | None = None,
        post_window_s: int = 180,
        formula_version: str | None = None,
    ) -> WorkoutSeriesResponse | None:
        fv = formula_version or FORMULA_VERSION
        with self._connect() as conn, conn.cursor() as cur:
            clauses = ["mw.workout_id = %s"]
            params: list[Any] = [fv, workout_id]
            if device_id is not None:
                clauses.append("mw.device_id = %s")
                params.append(device_id)
            cur.execute(
                f"""
                SELECT mw.workout_id, mw.category, mw.start_ts, mw.end_ts,
                       mw.srpe, mw.recovery_protocol, mw.active_duration_s, mw.tz_offset_min,
                       mw.tags, mw.notes,
                       dwm.avg_hr, dwm.peak_hr, dwm.robust_peak_hr,
                       dwm.trimp, dwm.strain, dwm.srpe_load, dwm.hybrid_load,
                       dwm.hrr_1min, dwm.hrr_2min, dwm.time_above_85_hrmax_s,
                       dwm.zone_time_pct, COALESCE(dwm.hrmax_used, mw.hrmax_used),
                       dwm.calories_kcal, mw.device_id
                FROM manual_workouts mw
                LEFT JOIN derived_workout_metrics dwm
                  ON dwm.workout_id = mw.workout_id AND dwm.formula_version = %s
                WHERE {' AND '.join(clauses)}
                LIMIT 1;
                """,
                tuple(params),
            )
            row = cur.fetchone()
            if row is None:
                return None

            wk = _row_to_workout_summary(row[:23])
            wk_device_id = str(row[23])
            series_end = wk.end_ts + timedelta(seconds=post_window_s)
            cur.execute(
                """
                SELECT ts, bpm
                FROM hr_samples
                WHERE device_id = %s
                  AND ts >= %s
                  AND ts <= %s
                ORDER BY ts ASC;
                """,
                (wk_device_id, wk.start_ts, series_end),
            )
            samples = [
                WorkoutHrSampleResponse(
                    ts=ts_val,
                    elapsed_s=int((ts_val - wk.start_ts).total_seconds()),
                    bpm=float(bpm),
                    phase="workout" if ts_val <= wk.end_ts else "recovery",
                )
                for ts_val, bpm in cur.fetchall()
            ]
        return WorkoutSeriesResponse(
            workout=wk,
            device_id=wk_device_id,
            formula_version=fv,
            calories_kcal=wk.calories_kcal,
            post_window_s=post_window_s,
            sample_count=len(samples),
            samples=samples,
        )

    def get_workout_hr_preview(
        self,
        device_id: str,
        start_ts: datetime,
        end_ts: datetime,
    ) -> WorkoutHrPreviewResponse:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*)::int,
                       AVG(bpm)::double precision,
                       MAX(bpm)::smallint,
                       MIN(bpm)::smallint
                FROM hr_samples
                WHERE device_id = %s
                  AND ts >= %s
                  AND ts <= %s;
                """,
                (device_id, start_ts, end_ts),
            )
            row = cur.fetchone()
        sample_count = int(row[0] or 0) if row is not None else 0
        duration_s = int((end_ts - start_ts).total_seconds())
        expected_samples = max(1, duration_s)
        coverage_pct = min(100.0, 100.0 * sample_count / expected_samples) if sample_count > 0 else 0.0
        return WorkoutHrPreviewResponse(
            device_id=device_id,
            start_ts=start_ts,
            end_ts=end_ts,
            duration_s=duration_s,
            sample_count=sample_count,
            expected_samples=expected_samples,
            coverage_pct=coverage_pct,
            avg_hr=float(row[1]) if (row is not None and row[1] is not None) else None,
            peak_hr=int(row[2]) if (row is not None and row[2] is not None) else None,
            min_hr=int(row[3]) if (row is not None and row[3] is not None) else None,
            has_hr_data=sample_count > 0,
        )

    def get_hr_intraday(
        self,
        device_id: str,
        day: date,
        bucket_min: int = 5,
        tz_offset_min: int | None = None,
        now_utc: datetime | None = None,
    ) -> HrIntradayResponse:
        bucket_min_int = max(1, int(bucket_min))
        bucket_sec = bucket_min_int * 60
        with self._connect() as conn, conn.cursor() as cur:
            effective_tz_offset = tz_offset_min
            if effective_tz_offset is None:
                cur.execute(
                    """
                    SELECT tz_offset_min
                    FROM derived_daily_metrics
                    WHERE device_id = %s
                      AND day = %s
                      AND tz_offset_min IS NOT NULL
                    ORDER BY (formula_version = %s) DESC, computed_at DESC
                    LIMIT 1;
                    """,
                    (device_id, day, FORMULA_VERSION),
                )
                tz_row = cur.fetchone()
                if tz_row is not None and tz_row[0] is not None:
                    effective_tz_offset = int(tz_row[0])

            window_start_ts, window_end_ts, resolved_tz_offset, tz = _resolve_intraday_window(
                day=day,
                tz_offset_min=effective_tz_offset,
            )
            start_epoch = int(window_start_ts.timestamp())

            cur.execute(
                """
                SELECT
                    (%s::bigint + FLOOR((EXTRACT(EPOCH FROM ts)::double precision - %s::double precision) / %s::double precision)::bigint * %s::bigint) AS bucket_epoch,
                    AVG(bpm)::double precision AS avg_bpm,
                    MIN(bpm)::int AS min_bpm,
                    MAX(bpm)::int AS max_bpm,
                    COUNT(*)::int AS sample_count
                FROM hr_samples
                WHERE device_id = %s
                  AND ts >= %s
                  AND ts < %s
                GROUP BY bucket_epoch
                ORDER BY bucket_epoch ASC;
                """,
                (
                    start_epoch,
                    start_epoch,
                    bucket_sec,
                    bucket_sec,
                    device_id,
                    window_start_ts,
                    window_end_ts,
                ),
            )
            rows = cur.fetchall()

        points: list[HrIntradayPointResponse] = []
        total_samples = 0
        weighted_bpm_sum = 0.0
        overall_min: int | None = None
        overall_max: int | None = None

        for b_epoch, avg_bpm, min_bpm, max_bpm, cnt in rows:
            cnt_int = int(cnt)
            if cnt_int <= 0:
                continue
            avg_val = float(avg_bpm)
            min_val = int(min_bpm)
            max_val = int(max_bpm)
            points.append(
                HrIntradayPointResponse(
                    ts=datetime.fromtimestamp(int(b_epoch), tz=tz),
                    avg_bpm=avg_val,
                    min_bpm=min_val,
                    max_bpm=max_val,
                    sample_count=cnt_int,
                )
            )
            total_samples += cnt_int
            weighted_bpm_sum += avg_val * cnt_int
            overall_min = min_val if overall_min is None else min(overall_min, min_val)
            overall_max = max_val if overall_max is None else max(overall_max, max_val)

        overall_avg = (weighted_bpm_sum / total_samples) if total_samples > 0 else None
        coverage_pct = _compute_intraday_coverage_pct(
            sample_count=total_samples,
            window_start_ts=window_start_ts,
            window_end_ts=window_end_ts,
            now_utc=now_utc,
        )
        return HrIntradayResponse(
            device_id=device_id,
            day=day,
            tz_offset_min=resolved_tz_offset,
            bucket_min=bucket_min_int,
            window_start_ts=window_start_ts,
            window_end_ts=window_end_ts,
            sample_count=total_samples,
            coverage_pct=coverage_pct,
            min_bpm=overall_min,
            avg_bpm=overall_avg,
            max_bpm=overall_max,
            points=points,
        )

    def summary(self) -> dict[str, Any]:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM raw_batches;")
            raw_batches = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM manual_workouts;")
            manual_workouts = cur.fetchone()[0]
            cur.execute("SELECT version FROM schema_migrations ORDER BY version;")
            migrations = [r[0] for r in cur.fetchall()]
        return {
            "raw_batches": raw_batches,
            "manual_workouts": manual_workouts,
            "applied_migrations": migrations,
        }


def _row_to_user_profile(row: Any) -> UserProfileResponse:
    return UserProfileResponse(
        device_id=row[0],
        effective_from=row[1].date() if isinstance(row[1], datetime) else row[1],
        birth_date=row[2],
        sex=row[3],
        height_cm=row[4],
        weight_kg=row[5],
        sleep_target_min=int(row[6]),
        hrmax_override=row[7],
        notes=row[8] if len(row) > 8 else None,
    )


def _row_to_sleep_session(srow: Any) -> DailySleepSessionResponse:
    smeta = srow[13] if isinstance(srow[13], dict) else (json.loads(srow[13]) if srow[13] else {})
    return DailySleepSessionResponse(
        start_ts=srow[0],
        end_ts=srow[1],
        biometric_day=srow[2],
        is_nap=bool(srow[3]),
        spt_min=srow[4],
        tst_min=srow[5],
        waso_min=srow[6],
        efficiency=srow[7],
        deep_min=smeta.get("deep_min"),
        rem_min=smeta.get("rem_min"),
        light_min=smeta.get("light_min"),
        unknown_min=srow[8],
        disturbances=smeta.get("disturbances"),
        coverage_pct=srow[9],
        rr_coverage_pct=srow[10],
        resting_hr=srow[11],
        avg_hrv=srow[12],
    )


def _parse_sleep_stages(raw_stages: Any) -> list[SleepStageEpochResponse]:
    if isinstance(raw_stages, str):
        raw_stages = json.loads(raw_stages)
    return [
        SleepStageEpochResponse(ts=int(ep["ts"]), stage=str(ep["stage"]))
        for ep in (raw_stages or [])
    ]


def _row_to_workout_summary(wrow: Any) -> DailyWorkoutSummaryResponse:
    zpct = wrow[20]
    if isinstance(zpct, str):
        zpct = json.loads(zpct)
    return DailyWorkoutSummaryResponse(
        workout_id=str(wrow[0]),
        category=str(wrow[1]),
        start_ts=wrow[2],
        end_ts=wrow[3],
        srpe=wrow[4],
        recovery_protocol=str(wrow[5] or "unknown"),
        active_duration_s=wrow[6],
        tz_offset_min=wrow[7],
        tags=list(wrow[8] or []),
        notes=wrow[9],
        avg_hr=wrow[10],
        peak_hr=wrow[11],
        robust_peak_hr=wrow[12],
        trimp=wrow[13],
        strain=wrow[14],
        srpe_load=wrow[15],
        hybrid_load=wrow[16],
        hrr_1min=wrow[17],
        hrr_2min=wrow[18],
        time_above_85_hrmax_s=wrow[19],
        zone_time_pct=dict(zpct or {}),
        hrmax_used=wrow[21],
        calories_kcal=wrow[22] if len(wrow) > 22 else None,
    )


def _match_workouts_for_day(
    day: date,
    tz_offset_min: int | None,
    main_sleep_start: datetime | None,
    metadata: dict[str, Any],
    workouts: list[DailyWorkoutSummaryResponse],
) -> list[DailyWorkoutSummaryResponse]:
    strain_start_ts = metadata.get("strain_start_ts")
    strain_end_ts = metadata.get("strain_end_ts")
    if strain_start_ts is not None and strain_end_ts is not None:
        lo_ts = (
            _to_epoch_int(main_sleep_start)
            if main_sleep_start is not None
            else int(strain_start_ts)
        )
        hi_ts = int(strain_end_ts)
        return [
            w for w in workouts if lo_ts <= _to_epoch_int(w.start_ts) < hi_ts
        ]
    return [
        w
        for w in workouts
        if resolve_local_day(w.start_ts, w.tz_offset_min if w.tz_offset_min is not None else tz_offset_min) == day
    ]


class InMemoryStore:
    """In-memory store used for fast local unit/API tests."""

    def __init__(self) -> None:
        self.devices: dict[str, dict[str, Any]] = {}
        self.raw_batches: dict[str, dict[str, Any]] = {}
        self.hr_samples: dict[tuple[str, int], float] = {}
        self.rr_intervals: dict[tuple[str, int, int], int] = {}
        self.gravity_samples: dict[tuple[str, int], tuple[float, float, float]] = {}
        self.battery_samples: dict[tuple[str, int], dict[str, Any]] = {}
        self.skin_temp_samples: dict[tuple[str, int], int] = {}
        self.spo2_samples: dict[tuple[str, int], dict[str, Any]] = {}
        self.pedometer_buckets: dict[tuple[str, int, str], PedometerBucket] = {}
        self.manual_workouts: dict[str, ManualWorkoutRequest] = {}
        self.user_profiles: dict[tuple[str, date], dict[str, Any]] = {}
        self.derived_sleep_sessions: dict[tuple[str, int, str], dict[str, Any]] = {}
        self.derived_daily_metrics: dict[tuple[str, date, str], dict[str, Any]] = {}
        self.derived_workout_metrics: dict[tuple[str, str], dict[str, Any]] = {}
        self.derived_baselines: dict[tuple[str, date, str, str], dict[str, Any]] = {}
        self.flight_events: dict[tuple[str, str, int], dict[str, Any]] = {}
        self.hr_count = 0
        self._lock = threading.Lock()

    def _touch_device(
        self,
        device_id: str,
        *,
        mac: str | None = None,
        name: str | None = None,
        firmware_version: str | None = None,
        update_last_seen: bool = True,
    ) -> None:
        now_dt = datetime.now(timezone.utc)
        existing = self.devices.get(device_id)
        if existing is None:
            self.devices[device_id] = {
                "device_id": device_id,
                "mac": mac,
                "name": name,
                "firmware_version": firmware_version,
                "first_seen": now_dt,
                "last_seen": now_dt,
            }
            return
        if mac is not None:
            existing["mac"] = mac
        if name is not None:
            existing["name"] = name
        if firmware_version is not None:
            existing["firmware_version"] = firmware_version
        if update_last_seen:
            existing["last_seen"] = now_dt

    def open(self) -> None:
        return None

    def close(self) -> None:
        return None

    def ping(self) -> bool:
        return True

    def record_raw_batch(
        self,
        req: RawBatchRequest,
        archived: ArchivedBatch,
        decoded_streams: dict[str, list[dict[str, Any]]],
        packet_count: int,
        synchronous_commit_off: bool = False,
    ) -> bool:
        with self._lock:
            return self._record_raw_batch_unlocked(
                req, archived, decoded_streams, packet_count
            )

    def _record_raw_batch_unlocked(
        self,
        req: RawBatchRequest,
        archived: ArchivedBatch,
        decoded_streams: dict[str, list[dict[str, Any]]],
        packet_count: int,
    ) -> bool:
        existing = self.raw_batches.get(req.batch_id)
        if existing is not None:
            if existing["sha256"] != archived.sha256:
                raise BatchConflictError(
                    f"batch_id={req.batch_id} already exists with different sha256"
                )
            return True

        self._touch_device(
            req.device_id,
            mac=req.mac,
            name=req.device_name,
            firmware_version=req.firmware_version,
        )
        min_ts, max_ts = extract_stream_time_bounds(decoded_streams)
        self.raw_batches[req.batch_id] = {
            "device_id": req.device_id,
            "sha256": archived.sha256,
            "file_path": archived.file_path,
            "packet_count": packet_count,
            "start_ts": min_ts,
            "end_ts": max_ts,
            "tz_offset_min": req.tz_offset_min,
            "received_at": datetime.now(timezone.utc),
        }
        for r in decoded_streams.get("hr", []):
            if r.get("ts") is not None and r.get("bpm") is not None:
                key = (req.device_id, int(r["ts"]))
                if key not in self.hr_samples:
                    self.hr_count += 1
                self.hr_samples.setdefault(key, float(r["bpm"]))
        for r in decoded_streams.get("rr", []):
            if r.get("ts") is not None and r.get("rr_ms") is not None:
                key = (req.device_id, int(r["ts"]), int(r.get("seq", 0)))
                self.rr_intervals.setdefault(key, int(r["rr_ms"]))
        for r in decoded_streams.get("gravity", []):
            if (
                r.get("ts") is not None
                and r.get("x") is not None
                and r.get("y") is not None
                and r.get("z") is not None
            ):
                key = (req.device_id, int(r["ts"]))
                self.gravity_samples.setdefault(
                    key, (float(r["x"]), float(r["y"]), float(r["z"]))
                )
        for r in decoded_streams.get("battery", []):
            if r.get("ts") is not None:
                ts_int = int(r["ts"])
                self.battery_samples.setdefault(
                    (req.device_id, ts_int),
                    {
                        "ts": datetime.fromtimestamp(ts_int, tz=timezone.utc),
                        "soc": float(r["soc"]) if r.get("soc") is not None else None,
                        "mv": int(r["mv"]) if r.get("mv") is not None else None,
                        "charging": bool(r["charging"]) if r.get("charging") is not None else None,
                    },
                )
        for r in decoded_streams.get("skin_temp", []):
            if r.get("ts") is not None and r.get("raw") is not None:
                key = (req.device_id, int(r["ts"]))
                self.skin_temp_samples.setdefault(key, int(r["raw"]))
        for r in decoded_streams.get("spo2", []):
            if r.get("ts") is not None:
                key = (req.device_id, int(r["ts"]))
                raw_u86 = (
                    int(r["raw_spo2_u86"]) if r.get("raw_spo2_u86") is not None else None
                )
                entry = self.spo2_samples.get(key)
                if entry is None:
                    if raw_u86 is not None:
                        self.spo2_samples[key] = {
                            "ts": datetime.fromtimestamp(int(r["ts"]), tz=timezone.utc),
                            "red": int(r["red"]) if r.get("red") is not None else None,
                            "ir": int(r["ir"]) if r.get("ir") is not None else None,
                            "raw_spo2_u86": raw_u86,
                        }
                elif raw_u86 is not None and entry.get("raw_spo2_u86") is None:
                    entry["raw_spo2_u86"] = raw_u86
        return False

    def record_pedometer_buckets(
        self,
        device_id: str,
        buckets: Sequence[PedometerBucket],
    ) -> int:
        if not buckets:
            return 0
        self._touch_device(device_id)
        for b in buckets:
            start_ep = int(b.start_ts)
            end_ep = int(b.end_ts)
            steps_val = int(b.steps)
            dist_val = float(b.distance_m) if b.distance_m is not None else None
            src = str(b.source)
            key = (device_id, start_ep, src)
            existing = self.pedometer_buckets.get(key)
            if existing is None:
                self.pedometer_buckets[key] = PedometerBucket(
                    start_ts=start_ep,
                    end_ts=end_ep,
                    steps=steps_val,
                    distance_m=dist_val,
                    source=src,
                )
            else:
                if dist_val is None:
                    merged_dist = existing.distance_m
                elif existing.distance_m is None:
                    merged_dist = dist_val
                else:
                    merged_dist = max(existing.distance_m, dist_val)
                self.pedometer_buckets[key] = PedometerBucket(
                    start_ts=start_ep,
                    end_ts=max(existing.end_ts, end_ep),
                    steps=max(existing.steps, steps_val),
                    distance_m=merged_dist,
                    source=src,
                )
        return len(buckets)

    def ingest_flight_events(
        self,
        req: DiagnosticsIngestRequest,
        retention_days: int = 30,
    ) -> DiagnosticsIngestResponse:
        accepted = 0
        duplicates = 0
        now_dt = datetime.now(timezone.utc)
        cutoff = now_dt - timedelta(days=int(retention_days))
        with self._lock:
            for ev in req.events:
                key = (req.device_id, ev.session_id, ev.client_event_id)
                if key in self.flight_events:
                    duplicates += 1
                    continue
                self.flight_events[key] = {
                    "device_id": req.device_id,
                    "session_id": ev.session_id,
                    "client_event_id": ev.client_event_id,
                    "ts": ev.ts,
                    "received_at": now_dt,
                    "ring": ev.ring,
                    "level": ev.level,
                    "event": ev.event,
                    "detail": ev.detail,
                    "state_json": ev.state_json,
                }
                accepted += 1
            stale_keys = [
                key
                for key, row in self.flight_events.items()
                if row["ts"] < cutoff
            ]
            for key in stale_keys:
                del self.flight_events[key]
            pruned = len(stale_keys)
        return DiagnosticsIngestResponse(
            accepted=accepted,
            duplicates=duplicates,
            pruned=pruned,
        )

    def load_pedometer_buckets(
        self,
        device_id: str,
        start_ts: datetime | int,
        end_ts: datetime | int,
    ) -> list[PedometerBucket]:
        start_ep = _to_epoch_int(start_ts) if isinstance(start_ts, datetime) else int(start_ts)
        end_ep = _to_epoch_int(end_ts) if isinstance(end_ts, datetime) else int(end_ts)
        return sorted(
            [
                b
                for (dev, _, _), b in self.pedometer_buckets.items()
                if dev == device_id and start_ep <= b.start_ts < end_ep
            ],
            key=lambda b: b.start_ts,
        )

    def upsert_manual_workout(self, req: ManualWorkoutRequest) -> str:
        workout_id = req.workout_id or str(uuid.uuid4())
        stored_req = req if req.workout_id is not None else req.model_copy(update={"workout_id": workout_id})
        self._touch_device(stored_req.device_id)
        self.manual_workouts[workout_id] = stored_req
        return "upserted"

    def get_manual_workout_meta(self, workout_id: str) -> dict[str, Any] | None:
        wk = self.manual_workouts.get(workout_id)
        if wk is None:
            return None
        return {
            "device_id": wk.device_id,
            "start_ts": wk.start_ts,
            "end_ts": wk.end_ts,
            "tz_offset_min": wk.tz_offset_min,
        }

    def _workout_to_summary(
        self,
        wk: ManualWorkoutRequest,
        fv: str,
    ) -> DailyWorkoutSummaryResponse:
        assert wk.workout_id is not None
        wmet = self.derived_workout_metrics.get((wk.workout_id, fv), {})
        return DailyWorkoutSummaryResponse(
            workout_id=wk.workout_id,
            category=wk.category,
            start_ts=wk.start_ts,
            end_ts=wk.end_ts,
            srpe=wk.srpe,
            recovery_protocol=wk.recovery_protocol,
            active_duration_s=wk.active_duration_s,
            tz_offset_min=wk.tz_offset_min,
            tags=list(wk.tags),
            notes=wk.notes,
            avg_hr=wmet.get("avg_hr"),
            peak_hr=wmet.get("peak_hr"),
            robust_peak_hr=wmet.get("robust_peak_hr"),
            trimp=wmet.get("trimp"),
            strain=wmet.get("strain"),
            srpe_load=wmet.get("srpe_load"),
            hybrid_load=wmet.get("hybrid_load"),
            calories_kcal=wmet.get("calories_kcal"),
            hrr_1min=wmet.get("hrr_1min"),
            hrr_2min=wmet.get("hrr_2min"),
            time_above_85_hrmax_s=wmet.get("time_above_85_hrmax_s"),
            zone_time_pct=dict(wmet.get("zone_time_pct") or {}),
            hrmax_used=wmet.get("hrmax_used", wk.hrmax_used),
        )

    def get_workout_summary(
        self,
        workout_id: str,
        formula_version: str | None = None,
    ) -> DailyWorkoutSummaryResponse | None:
        wk = self.manual_workouts.get(workout_id)
        if wk is None:
            return None
        return self._workout_to_summary(wk, formula_version or FORMULA_VERSION)

    def get_device_hrmax_state(
        self,
        device_id: str,
        as_of_day: date,
        formula_version: str | None = None,
    ) -> dict[str, Any]:
        fv = formula_version or FORMULA_VERSION
        rows = [
            row
            for (dev, _, row_fv), row in self.derived_daily_metrics.items()
            if dev == device_id and row_fv == fv
        ]
        if not rows:
            return {
                "latest_computed_day": None,
                "max_hrmax_upto_day": None,
                "min_hrmax_after_day": None,
            }
        latest_day = max(r["day"] for r in rows)
        upto_vals = [
            float((r.get("metadata") or {})["hrmax_used"])
            for r in rows
            if r["day"] <= as_of_day and (r.get("metadata") or {}).get("hrmax_used") is not None
        ]
        after_vals = [
            float((r.get("metadata") or {})["hrmax_used"])
            for r in rows
            if r["day"] > as_of_day and (r.get("metadata") or {}).get("hrmax_used") is not None
        ]
        return {
            "latest_computed_day": latest_day,
            "max_hrmax_upto_day": max(upto_vals) if upto_vals else None,
            "min_hrmax_after_day": min(after_vals) if after_vals else None,
        }

    def delete_manual_workout(self, workout_id: str) -> dict[str, Any] | None:
        wk = self.manual_workouts.pop(workout_id, None)
        for key in [k for k in self.derived_workout_metrics if k[0] == workout_id]:
            del self.derived_workout_metrics[key]
        if wk is None:
            return None
        return {
            "device_id": wk.device_id,
            "start_ts": wk.start_ts,
            "end_ts": wk.end_ts,
            "tz_offset_min": wk.tz_offset_min,
        }

    def upsert_user_profile(self, req: UserProfileRequest) -> UserProfileResponse:
        self._touch_device(req.device_id, update_last_seen=False)
        key = (req.device_id, req.effective_from)
        self.user_profiles[key] = {
            "device_id": req.device_id,
            "effective_from": req.effective_from,
            "birth_date": req.birth_date,
            "sex": req.sex,
            "height_cm": req.height_cm,
            "weight_kg": req.weight_kg,
            "sleep_target_min": req.sleep_target_min,
            "hrmax_override": req.hrmax_override,
            "notes": req.notes,
        }
        return UserProfileResponse(
            device_id=req.device_id,
            effective_from=req.effective_from,
            birth_date=req.birth_date,
            sex=req.sex,
            height_cm=req.height_cm,
            weight_kg=req.weight_kg,
            sleep_target_min=req.sleep_target_min,
            hrmax_override=req.hrmax_override,
            notes=req.notes,
        )

    def get_latest_user_profile(
        self,
        device_id: str,
        as_of: date | datetime | None = None,
    ) -> UserProfileResponse | None:
        as_of_date = as_of.date() if isinstance(as_of, datetime) else as_of
        candidates = [
            row
            for (dev, eff_date), row in self.user_profiles.items()
            if dev == device_id and (as_of_date is None or eff_date <= as_of_date)
        ]
        if not candidates:
            return None
        latest = max(candidates, key=lambda r: r["effective_from"])
        return UserProfileResponse(
            device_id=latest["device_id"],
            effective_from=latest["effective_from"],
            birth_date=latest["birth_date"],
            sex=latest["sex"],
            height_cm=latest["height_cm"],
            weight_kg=latest["weight_kg"],
            sleep_target_min=int(latest["sleep_target_min"]),
            hrmax_override=latest["hrmax_override"],
            notes=latest.get("notes"),
        )

    def get_user_profile_history(
        self,
        device_id: str,
        limit: int = 50,
    ) -> UserProfileHistoryResponse:
        rows = sorted(
            [row for (dev, _), row in self.user_profiles.items() if dev == device_id],
            key=lambda r: r["effective_from"],
            reverse=True,
        )[:limit]
        items = [
            UserProfileResponse(
                device_id=row["device_id"],
                effective_from=row["effective_from"],
                birth_date=row["birth_date"],
                sex=row["sex"],
                height_cm=row["height_cm"],
                weight_kg=row["weight_kg"],
                sleep_target_min=int(row["sleep_target_min"]),
                hrmax_override=row["hrmax_override"],
                notes=row.get("notes"),
            )
            for row in rows
        ]
        return UserProfileHistoryResponse(
            device_id=device_id,
            count=len(items),
            items=items,
        )

    def _profile_snapshots(self, device_id: str) -> list[UserProfileSnapshot]:
        rows = sorted(
            [r for (dev, _), r in self.user_profiles.items() if dev == device_id],
            key=lambda r: r["effective_from"],
        )
        return [
            UserProfileSnapshot(
                effective_from=_effective_from_ts(r["effective_from"]),
                height_cm=r["height_cm"],
                weight_kg=r["weight_kg"],
                birth_date=r["birth_date"],
                sex=r["sex"],
                hrmax_override=r["hrmax_override"],
                sleep_target_min=int(r["sleep_target_min"]),
            )
            for r in rows
        ]

    def load_recompute_inputs(
        self,
        device_id: str,
        start_day: date,
        end_day: date,
        warmup_days: int = 60,
        tz_offset_min: int | None = None,
    ) -> RecomputeInputs:
        """Read-only raw-window loader mirroring PostgresStore.load_recompute_inputs."""
        warmup_start_day = start_day - timedelta(days=max(0, warmup_days))
        load_start_epoch = _to_epoch_int(
            datetime.combine(
                warmup_start_day - timedelta(days=LOOKBACK_BUFFER_DAYS),
                time.min,
                tzinfo=timezone.utc,
            )
        )
        load_end_epoch = _to_epoch_int(
            datetime.combine(
                end_day + timedelta(days=HORIZON_LOAD_DAYS),
                time.max,
                tzinfo=timezone.utc,
            )
        )

        raw_ts_list: list[int] = [
            *(ts for (dev, ts) in self.hr_samples if dev == device_id),
            *(ts for (dev, ts, _) in self.rr_intervals if dev == device_id),
            *(ts for (dev, ts) in self.gravity_samples if dev == device_id),
        ]
        dev_workouts = [
            wk for wk in self.manual_workouts.values() if wk.device_id == device_id
        ]

        hr_by_sec = {
            ts: bpm
            for (dev, ts), bpm in self.hr_samples.items()
            if dev == device_id and load_start_epoch <= ts <= load_end_epoch
        }
        rr_samples = sorted(
            [
                RRSample(ts=ts, seq=seq, rr_ms=rr)
                for (dev, ts, seq), rr in self.rr_intervals.items()
                if dev == device_id and load_start_epoch <= ts <= load_end_epoch
            ],
            key=lambda r: (r.ts, r.seq),
        )
        grav_by_sec = {
            ts: xyz
            for (dev, ts), xyz in self.gravity_samples.items()
            if dev == device_id and load_start_epoch <= ts <= load_end_epoch
        }

        manual_inputs = [
            ManualWorkoutInput(
                workout_id=w.workout_id,
                start_ts=int(w.start_ts.timestamp()),
                end_ts=int(w.end_ts.timestamp()),
                srpe=w.srpe,
                recovery_protocol=w.recovery_protocol,
                active_duration_s=w.active_duration_s,
                tz_offset_min=w.tz_offset_min,
                category=w.category,
            )
            for w in sorted(dev_workouts, key=lambda item: item.start_ts)
        ]
        for wk in manual_inputs:
            if wk.start_ts < load_start_epoch:
                for (dev, ts), bpm in self.hr_samples.items():
                    if dev == device_id and wk.start_ts <= ts <= wk.end_ts:
                        hr_by_sec.setdefault(ts, bpm)

        tz_spans = [
            TimeZoneSpan(
                start_ts=int(b["start_ts"]),
                end_ts=int(b["end_ts"]),
                tz_offset_min=int(b["tz_offset_min"]),
            )
            for b in self.raw_batches.values()
            if b["device_id"] == device_id
            and b.get("tz_offset_min") is not None
            and b.get("start_ts") is not None
            and b.get("end_ts") is not None
        ]
        tz_spans.sort(key=lambda s: s.start_ts)
        if tz_offset_min is not None:
            tz_spans.insert(
                0,
                TimeZoneSpan(
                    start_ts=0,
                    end_ts=load_end_epoch + 86400,
                    tz_offset_min=tz_offset_min,
                ),
            )

        as_of_ts = max(raw_ts_list) if raw_ts_list else None
        has_data = bool(hr_by_sec or rr_samples or grav_by_sec or manual_inputs)
        return RecomputeInputs(
            device_id=device_id,
            start_day=start_day,
            end_day=end_day,
            warmup_start_day=warmup_start_day,
            hr_by_sec=hr_by_sec,
            rr_samples=rr_samples,
            grav_by_sec=grav_by_sec,
            manual_workouts=manual_inputs,
            user_profile_history=self._profile_snapshots(device_id),
            tz_spans=tz_spans,
            as_of_ts=as_of_ts,
            has_data=has_data,
        )

    @contextmanager
    def open_recompute_stream(
        self,
        device_id: str,
        start_day: date,
        end_day: date,
        warmup_days: int = 60,
        tz_offset_min: int | None = None,
    ) -> Iterator[tuple[StreamedRecomputeMeta, RawChunkLoader]]:
        """Read-only chunked stream context mirroring PostgresStore.open_recompute_stream."""
        warmup_start_day = start_day - timedelta(days=max(0, warmup_days))
        raw_ts_list: list[int] = [
            *(ts for (dev, ts) in self.hr_samples if dev == device_id),
            *(ts for (dev, ts, _) in self.rr_intervals if dev == device_id),
            *(ts for (dev, ts) in self.gravity_samples if dev == device_id),
        ]
        dev_workouts = [
            wk for wk in self.manual_workouts.values() if wk.device_id == device_id
        ]
        manual_inputs = [
            ManualWorkoutInput(
                workout_id=w.workout_id,
                start_ts=int(w.start_ts.timestamp()),
                end_ts=int(w.end_ts.timestamp()),
                srpe=w.srpe,
                recovery_protocol=w.recovery_protocol,
                active_duration_s=w.active_duration_s,
                tz_offset_min=w.tz_offset_min,
                category=w.category,
            )
            for w in sorted(dev_workouts, key=lambda item: item.start_ts)
        ]

        tz_spans = [
            TimeZoneSpan(
                start_ts=int(b["start_ts"]),
                end_ts=int(b["end_ts"]),
                tz_offset_min=int(b["tz_offset_min"]),
            )
            for b in self.raw_batches.values()
            if b["device_id"] == device_id
            and b.get("tz_offset_min") is not None
            and b.get("start_ts") is not None
            and b.get("end_ts") is not None
        ]
        tz_spans.sort(key=lambda s: s.start_ts)
        if tz_offset_min is not None:
            load_end_epoch = _to_epoch_int(
                datetime.combine(
                    end_day + timedelta(days=HORIZON_LOAD_DAYS),
                    time.max,
                    tzinfo=timezone.utc,
                )
            )
            tz_spans.insert(
                0,
                TimeZoneSpan(
                    start_ts=0,
                    end_ts=load_end_epoch + 86400,
                    tz_offset_min=tz_offset_min,
                ),
            )

        if raw_ts_list:
            raw_min_day = resolve_local_day(min(raw_ts_list), tz_offset_min) - timedelta(days=1)
            eval_start_day = min(start_day, max(warmup_start_day, raw_min_day))
            as_of_ts: int | None = max(raw_ts_list)
        else:
            eval_start_day = start_day
            as_of_ts = None

        ped_start_dt, ped_end_dt = _day_window_utc_bounds(start_day, end_day)
        pedometer_buckets = self.load_pedometer_buckets(device_id, ped_start_dt, ped_end_dt)
        meta = StreamedRecomputeMeta(
            device_id=device_id,
            start_day=start_day,
            end_day=end_day,
            warmup_start_day=warmup_start_day,
            eval_start_day=eval_start_day,
            manual_workouts=manual_inputs,
            user_profile_history=self._profile_snapshots(device_id),
            tz_spans=tz_spans,
            as_of_ts=as_of_ts,
            pedometer_buckets=pedometer_buckets,
        )
        yield meta, _InMemoryRawChunkLoader(self, device_id)

    def recompute_device_metrics(
        self,
        device_id: str,
        start_day: date | None = None,
        end_day: date | None = None,
        formula_version: str | None = None,
        tz_offset_min: int | None = None,
    ) -> RecomputeResponse:
        fv = formula_version or FORMULA_VERSION

        raw_ts_list: list[int] = [
            *(ts for (dev, ts) in self.hr_samples if dev == device_id),
            *(ts for (dev, ts, _) in self.rr_intervals if dev == device_id),
            *(ts for (dev, ts) in self.gravity_samples if dev == device_id),
        ]
        dev_workouts = [
            wk for wk in self.manual_workouts.values() if wk.device_id == device_id
        ]
        wk_ts_list: list[int] = [
            *(int(w.start_ts.timestamp()) for w in dev_workouts),
            *(int(w.end_ts.timestamp()) for w in dev_workouts),
        ]
        ped_ts_list: list[int] = [
            *(b.start_ts for (dev, _, _), b in self.pedometer_buckets.items() if dev == device_id),
            *(b.end_ts for (dev, _, _), b in self.pedometer_buckets.items() if dev == device_id),
        ]
        all_bounds = raw_ts_list + wk_ts_list + ped_ts_list
        if not all_bounds:
            return RecomputeResponse(
                device_id=device_id,
                formula_version=fv,
                days_recomputed=0,
                start_day=start_day,
                end_day=end_day,
                sleep_sessions_written=0,
                workouts_written=0,
            )

        min_ts = min(all_bounds)
        max_ts = max(all_bounds)
        write_start_day = start_day or resolve_local_day(min_ts, tz_offset_min)
        write_end_day = end_day or resolve_local_day(max_ts, tz_offset_min)
        if write_end_day < write_start_day:
            return RecomputeResponse(
                device_id=device_id,
                formula_version=fv,
                days_recomputed=0,
                start_day=write_start_day,
                end_day=write_end_day,
                sleep_sessions_written=0,
                workouts_written=0,
            )

        manual_inputs = [
            ManualWorkoutInput(
                workout_id=w.workout_id,
                start_ts=int(w.start_ts.timestamp()),
                end_ts=int(w.end_ts.timestamp()),
                srpe=w.srpe,
                recovery_protocol=w.recovery_protocol,
                active_duration_s=w.active_duration_s,
                tz_offset_min=w.tz_offset_min,
                category=w.category,
            )
            for w in sorted(dev_workouts, key=lambda item: item.start_ts)
        ]

        tz_spans = [
            TimeZoneSpan(
                start_ts=int(b["start_ts"]),
                end_ts=int(b["end_ts"]),
                tz_offset_min=int(b["tz_offset_min"]),
            )
            for b in self.raw_batches.values()
            if b["device_id"] == device_id
            and b.get("tz_offset_min") is not None
            and b.get("start_ts") is not None
            and b.get("end_ts") is not None
        ]
        tz_spans.sort(key=lambda s: s.start_ts)
        if tz_offset_min is not None:
            load_end_epoch = _to_epoch_int(
                datetime.combine(
                    write_end_day + timedelta(days=HORIZON_LOAD_DAYS),
                    time.max,
                    tzinfo=timezone.utc,
                )
            )
            tz_spans.insert(
                0,
                TimeZoneSpan(
                    start_ts=0,
                    end_ts=load_end_epoch + 86400,
                    tz_offset_min=tz_offset_min,
                ),
            )

        warmup_start_day = write_start_day - timedelta(days=60)
        first_data_day = resolve_local_day(min_ts, tz_offset_min)
        effective_lookback_start = min(write_start_day, max(warmup_start_day, first_data_day))

        prior_daily_rows = sorted(
            [
                (
                    row["day"],
                    row.get("ln_rmssd"),
                    row.get("resting_hr"),
                    row.get("efficiency"),
                    row.get("sleep_start"),
                    row.get("sleep_end"),
                    row.get("tz_offset_min"),
                    dict(row.get("metadata") or {}),
                    row.get("resp_rate_bpm"),
                    (row.get("metadata") or {}).get("skin_temp_raw_night"),
                )
                for (dev, d, row_fv), row in self.derived_daily_metrics.items()
                if dev == device_id and row_fv == fv and d < write_start_day
            ],
            key=lambda item: item[0],
        )
        cached_wk_peaks: dict[str, float | None] = {}
        for (wk_id, row_fv), wmet in self.derived_workout_metrics.items():
            if row_fv != fv:
                continue
            wk_obj = self.manual_workouts.get(wk_id)
            if wk_obj is not None and wk_obj.device_id == device_id:
                peak_v = wmet.get("robust_peak_hr")
                cached_wk_peaks[wk_id] = float(peak_v) if peak_v is not None else None

        eval_start_day, prior_context = _build_prior_context_and_eval_start(
            write_start_day=write_start_day,
            effective_lookback_start=effective_lookback_start,
            prior_daily_rows=prior_daily_rows,
            cached_workout_peaks=cached_wk_peaks,
            manual_workouts=manual_inputs,
            tz_offset_min=tz_offset_min,
        )

        as_of_ts = max(raw_ts_list) if raw_ts_list else None
        ped_start_dt, ped_end_dt = _day_window_utc_bounds(write_start_day, write_end_day)
        pedometer_buckets = self.load_pedometer_buckets(device_id, ped_start_dt, ped_end_dt)
        result = recompute_streamed(
            start_day=write_start_day,
            end_day=write_end_day,
            eval_start_day=eval_start_day,
            raw_loader=_InMemoryRawChunkLoader(self, device_id),
            manual_workouts=manual_inputs,
            user_profile_history=self._profile_snapshots(device_id),
            tz_spans=tz_spans,
            default_tz_name=DEFAULT_TZ_NAME,
            as_of_ts=as_of_ts,
            formula_version=fv,
            prior_context=prior_context,
            pedometer_buckets=pedometer_buckets,
        )

        # Fix B-03: Remove stale sleep sessions for target Biometric Days
        win_start_dt, win_end_dt = _day_window_utc_bounds(write_start_day, write_end_day)
        win_start_ep = _to_epoch_int(win_start_dt)
        win_end_ep = _to_epoch_int(win_end_dt)
        for key in list(self.derived_sleep_sessions.keys()):
            k_dev, _, k_fv = key
            if k_dev != device_id or k_fv != fv:
                continue
            row = self.derived_sleep_sessions[key]
            bday = row.get("biometric_day")
            end_ep = int(row["end_ts"].timestamp())
            if (bday is not None and write_start_day <= bday <= write_end_day) or (
                bday is None and win_start_ep <= end_ep < win_end_ep
            ):
                del self.derived_sleep_sessions[key]

        sleep_written = 0
        for day_out in result.days:
            for sess in day_out.sleep_sessions:
                self.derived_sleep_sessions[(device_id, sess.start_ts, fv)] = {
                    "device_id": device_id,
                    "start_ts": datetime.fromtimestamp(sess.start_ts, tz=timezone.utc),
                    "end_ts": datetime.fromtimestamp(sess.end_ts, tz=timezone.utc),
                    "biometric_day": day_out.biometric_day,
                    "is_nap": bool(sess.is_nap),
                    "spt_min": sess.spt_min,
                    "tst_min": sess.tst_min,
                    "waso_min": sess.waso_min,
                    "efficiency": sess.efficiency_spt,
                    "unknown_min": sess.unknown_min,
                    "coverage_pct": sess.coverage_pct,
                    "rr_coverage_pct": day_out.rr_coverage_pct if not sess.is_nap else None,
                    "resting_hr": day_out.rhr_bpm if not sess.is_nap else None,
                    "avg_hrv": day_out.hrv_rmssd_ms if not sess.is_nap else None,
                    "stages": [{"ts": ep.ts, "stage": ep.stage} for ep in sess.stages],
                    "metadata": _build_sleep_session_metadata(sess),
                }
                sleep_written += 1

        if result.days:
            bounds = [_workout_bounds_for_day(d) for d in result.days]
            min_wk_lo = min(b[0] for b in bounds)
            max_wk_hi = max(b[1] for b in bounds)
            for key in list(self.derived_workout_metrics.keys()):
                wk_id, k_fv = key
                if k_fv != fv:
                    continue
                wk_obj = self.manual_workouts.get(wk_id)
                if wk_obj is not None and wk_obj.device_id == device_id:
                    wk_start_ep = int(wk_obj.start_ts.timestamp())
                    if min_wk_lo <= wk_start_ep < max_wk_hi and wk_id not in result.workout_results:
                        del self.derived_workout_metrics[key]

        for wk_id, wres in result.workout_results.items():
            self.derived_workout_metrics[(wk_id, fv)] = {
                "workout_id": wk_id,
                "formula_version": fv,
                "avg_hr": wres.avg_hr,
                "peak_hr": int(wres.peak_hr) if wres.peak_hr is not None else None,
                "robust_peak_hr": wres.robust_peak_hr,
                "trimp": wres.trimp,
                "strain": wres.strain,
                "srpe_load": wres.srpe_load_au,
                "hybrid_load": wres.hybrid_load,
                "calories_kcal": wres.calories_kcal,
                "hrr_1min": wres.hrr_1min,
                "hrr_2min": wres.hrr_2min,
                "time_above_85_hrmax_s": int(wres.time_above_85_hrmax_s),
                "zone_time_pct": dict(wres.zone_time_pct),
                "hrmax_used": wres.hrmax_used,
                "recovery_protocol": wres.recovery_protocol,
            }

        for day_out in result.days:
            ms = day_out.main_sleep
            meta = _build_daily_metadata(day_out)
            self.derived_daily_metrics[(device_id, day_out.biometric_day, fv)] = {
                "device_id": device_id,
                "day": day_out.biometric_day,
                "formula_version": fv,
                "total_sleep_min": day_out.total_sleep_min,
                "efficiency": day_out.sleep_efficiency_pct,
                "deep_min": day_out.deep_min,
                "rem_min": day_out.rem_min,
                "light_min": day_out.light_min,
                "disturbances": ms.disturbances if ms is not None else None,
                "sleep_consistency": day_out.sri,
                "resting_hr": day_out.rhr_bpm,
                "avg_hrv": day_out.hrv_rmssd_ms,
                "recovery": day_out.recovery_score,
                "strain": day_out.day_strain,
                "hybrid_load": day_out.hybrid_load,
                "sleep_start": datetime.fromtimestamp(ms.start_ts, tz=timezone.utc) if ms is not None else None,
                "sleep_end": datetime.fromtimestamp(ms.end_ts, tz=timezone.utc) if ms is not None else None,
                "metadata": meta,
                "provisional": bool(day_out.provisional),
                "confidence": day_out.confidence,
                "baseline_stale": bool(day_out.baseline_stale),
                "rr_coverage_pct": day_out.rr_coverage_pct,
                "sleep_coverage_pct": day_out.sleep_coverage_pct,
                "worn_pct": day_out.worn_pct,
                "ln_rmssd": day_out.ln_rmssd,
                "trimp": day_out.trimp_day,
                "srpe_load_au": day_out.srpe_load_au,
                "sri": day_out.sri,
                "social_jetlag_min": day_out.social_jetlag_min,
                "tz_offset_min": int(day_out.tz_offset_min),
                "resp_rate_bpm": day_out.resp_rate_bpm,
                "skin_temp_dev_z": day_out.skin_temp_dev_z,
                "calories_kcal": day_out.calories_kcal,
                "spo2_pct": day_out.spo2_pct,
                "hybrid_steps": day_out.hybrid_steps,
            }
            for metric_id, snap in day_out.baselines.items():
                self.derived_baselines[(device_id, day_out.biometric_day, metric_id, fv)] = {
                    "ewma_mean": snap.ewma_mean,
                    "mad_sigma": snap.mad_sigma,
                    "valid_nights": int(snap.valid_nights),
                    "days_since_last": snap.days_since_last,
                    "confidence": str(snap.confidence),
                    "stale": bool(snap.stale),
                }

        return RecomputeResponse(
            device_id=device_id,
            formula_version=fv,
            days_recomputed=len(result.days),
            start_day=write_start_day,
            end_day=write_end_day,
            sleep_sessions_written=sleep_written,
            workouts_written=len(result.workout_results),
        )

    def get_daily_metrics(
        self,
        device_id: str,
        start_day: date | None = None,
        end_day: date | None = None,
        limit: int = 30,
        formula_version: str | None = None,
    ) -> DailyMetricsListResponse:
        fv = formula_version or FORMULA_VERSION
        matching = [
            row
            for (dev, d, row_fv), row in self.derived_daily_metrics.items()
            if dev == device_id
            and row_fv == fv
            and (start_day is None or d >= start_day)
            and (end_day is None or d <= end_day)
        ]
        matching.sort(key=lambda r: r["day"], reverse=True)
        matching = matching[:limit]
        if not matching:
            return DailyMetricsListResponse(
                device_id=device_id,
                formula_version=fv,
                count=0,
                items=[],
            )

        profiles = self._profile_snapshots(device_id)
        all_workouts: list[DailyWorkoutSummaryResponse] = []
        for wk in sorted(
            [w for w in self.manual_workouts.values() if w.device_id == device_id],
            key=lambda w: w.start_ts,
        ):
            wmet = self.derived_workout_metrics.get((wk.workout_id, fv), {})
            all_workouts.append(
                DailyWorkoutSummaryResponse(
                    workout_id=wk.workout_id,
                    category=wk.category,
                    start_ts=wk.start_ts,
                    end_ts=wk.end_ts,
                    srpe=wk.srpe,
                    recovery_protocol=wk.recovery_protocol,
                    active_duration_s=wk.active_duration_s,
                    tz_offset_min=wk.tz_offset_min,
                    tags=list(wk.tags),
                    notes=wk.notes,
                    avg_hr=wmet.get("avg_hr"),
                    peak_hr=wmet.get("peak_hr"),
                    robust_peak_hr=wmet.get("robust_peak_hr"),
                    trimp=wmet.get("trimp"),
                    strain=wmet.get("strain"),
                    srpe_load=wmet.get("srpe_load"),
                    hybrid_load=wmet.get("hybrid_load"),
                    calories_kcal=wmet.get("calories_kcal"),
                    hrr_1min=wmet.get("hrr_1min"),
                    hrr_2min=wmet.get("hrr_2min"),
                    time_above_85_hrmax_s=wmet.get("time_above_85_hrmax_s"),
                    zone_time_pct=dict(wmet.get("zone_time_pct") or {}),
                    hrmax_used=wmet.get("hrmax_used", wk.hrmax_used),
                )
            )

        items: list[DailyMetricsItemResponse] = []
        for row in matching:
            day_val = row["day"]
            meta = dict(row.get("metadata") or {})
            tz_off = row.get("tz_offset_min")
            recovery_val = row.get("recovery")
            sleep_target = meta.get("sleep_target_min")
            if sleep_target is None:
                sleep_target = _resolve_sleep_target_for_day(day_val, tz_off, profiles)
            total_sleep = row.get("total_sleep_min")
            sleep_perf = meta.get("sleep_performance_pct")
            if sleep_perf is None and total_sleep is not None and sleep_target:
                sleep_perf = 100.0 * float(total_sleep) / float(sleep_target)
            rec_band = meta.get("recovery_band") or _recovery_band_from_score(recovery_val)
            calibrating = bool(meta.get("calibrating", recovery_val is None))

            day_sessions_raw = sorted(
                [
                    s
                    for (s_dev, _, s_fv), s in self.derived_sleep_sessions.items()
                    if s_dev == device_id and s_fv == fv and s.get("biometric_day") == day_val
                ],
                key=lambda s: s["start_ts"],
            )
            day_sessions = [
                DailySleepSessionResponse(
                    start_ts=s["start_ts"],
                    end_ts=s["end_ts"],
                    biometric_day=s.get("biometric_day"),
                    is_nap=bool(s.get("is_nap", False)),
                    spt_min=s.get("spt_min"),
                    tst_min=s.get("tst_min"),
                    waso_min=s.get("waso_min"),
                    efficiency=s.get("efficiency"),
                    deep_min=(s.get("metadata") or {}).get("deep_min"),
                    rem_min=(s.get("metadata") or {}).get("rem_min"),
                    light_min=(s.get("metadata") or {}).get("light_min"),
                    unknown_min=s.get("unknown_min"),
                    disturbances=(s.get("metadata") or {}).get("disturbances"),
                    coverage_pct=s.get("coverage_pct"),
                    rr_coverage_pct=s.get("rr_coverage_pct"),
                    resting_hr=s.get("resting_hr"),
                    avg_hrv=s.get("avg_hrv"),
                )
                for s in day_sessions_raw
            ]
            main_sess = next((s for s in day_sessions if not s.is_nap), None)
            day_workouts = _match_workouts_for_day(
                day=day_val,
                tz_offset_min=tz_off,
                main_sleep_start=main_sess.start_ts if main_sess else row.get("sleep_start"),
                metadata=meta,
                workouts=all_workouts,
            )

            items.append(
                DailyMetricsItemResponse(
                    device_id=device_id,
                    day=day_val,
                    formula_version=fv,
                    tz_offset_min=tz_off,
                    provisional=bool(row.get("provisional", False)),
                    calibrating=calibrating,
                    confidence=row.get("confidence"),
                    baseline_stale=bool(row.get("baseline_stale", False)),
                    worn_pct=row.get("worn_pct"),
                    recovery=recovery_val,
                    recovery_band=rec_band,
                    resting_hr=row.get("resting_hr"),
                    avg_hrv=row.get("avg_hrv"),
                    ln_rmssd=row.get("ln_rmssd"),
                    sleep_target_min=int(sleep_target),
                    sleep_performance_pct=sleep_perf,
                    total_sleep_min=total_sleep,
                    spt_min=meta.get("spt_min"),
                    waso_min=meta.get("waso_min"),
                    efficiency=row.get("efficiency"),
                    deep_min=row.get("deep_min"),
                    rem_min=row.get("rem_min"),
                    light_min=row.get("light_min"),
                    disturbances=row.get("disturbances"),
                    sleep_consistency=row.get("sleep_consistency"),
                    sri=row.get("sri") if row.get("sri") is not None else row.get("sleep_consistency"),
                    social_jetlag_min=row.get("social_jetlag_min"),
                    strain=row.get("strain"),
                    trimp=row.get("trimp"),
                    hybrid_load=row.get("hybrid_load"),
                    srpe_load_au=row.get("srpe_load_au"),
                    rr_coverage_pct=row.get("rr_coverage_pct"),
                    sleep_coverage_pct=row.get("sleep_coverage_pct"),
                    sleep_start=row.get("sleep_start"),
                    sleep_end=row.get("sleep_end"),
                    metadata=meta,
                    sleep_sessions=day_sessions,
                    workouts=day_workouts,
                    resp_rate_bpm=row.get("resp_rate_bpm"),
                    skin_temp_dev_z=row.get("skin_temp_dev_z"),
                    calories_kcal=row.get("calories_kcal"),
                    spo2_pct=row.get("spo2_pct"),
                    hybrid_steps=row.get("hybrid_steps"),
                )
            )

        return DailyMetricsListResponse(
            device_id=device_id,
            formula_version=fv,
            count=len(items),
            items=items,
        )

    def list_devices(self) -> DevicesListResponse:
        items: list[DeviceSummaryResponse] = []
        ordered_devs = sorted(
            self.devices.values(),
            key=lambda d: (d["last_seen"], d["device_id"]),
            reverse=True,
        )
        for dev in ordered_devs:
            dev_id = dev["device_id"]
            batt_keys = [ts for (d, ts) in self.battery_samples if d == dev_id]
            latest_battery: LatestBatteryResponse | None = None
            if batt_keys:
                b = self.battery_samples[(dev_id, max(batt_keys))]
                latest_battery = LatestBatteryResponse(
                    ts=b["ts"],
                    soc=b.get("soc"),
                    mv=b.get("mv"),
                    charging=b.get("charging"),
                )
            dev_batches = [
                (bid, b) for bid, b in self.raw_batches.items() if b["device_id"] == dev_id
            ]
            hist_received = [
                b["received_at"]
                for bid, b in dev_batches
                if not str(bid).startswith("ctrl-") and b.get("received_at") is not None
            ]
            latest_batch_at = max(hist_received) if hist_received else None
            hr_ts_list = [ts for (d, ts) in self.hr_samples if d == dev_id]
            latest_hr_ts = (
                datetime.fromtimestamp(max(hr_ts_list), tz=timezone.utc)
                if hr_ts_list
                else None
            )
            wk_count = sum(1 for w in self.manual_workouts.values() if w.device_id == dev_id)
            items.append(
                DeviceSummaryResponse(
                    device_id=dev_id,
                    mac=dev.get("mac"),
                    name=dev.get("name"),
                    firmware_version=dev.get("firmware_version"),
                    first_seen=dev.get("first_seen"),
                    last_seen=dev.get("last_seen"),
                    latest_battery=latest_battery,
                    latest_batch_received_at=latest_batch_at,
                    latest_hr_ts=latest_hr_ts,
                    raw_batches_count=len(dev_batches),
                    manual_workouts_count=wk_count,
                )
            )
        return DevicesListResponse(count=len(items), items=items)

    def get_baselines(
        self,
        device_id: str,
        start_day: date | None = None,
        end_day: date | None = None,
        limit: int = 90,
        formula_version: str | None = None,
        metric_id: str | None = None,
    ) -> BaselinesListResponse:
        fv = formula_version or FORMULA_VERSION
        matching_keys = [
            (dev, d, mid, row_fv)
            for (dev, d, mid, row_fv) in self.derived_baselines
            if dev == device_id
            and row_fv == fv
            and (start_day is None or d >= start_day)
            and (end_day is None or d <= end_day)
            and (metric_id is None or mid == metric_id)
        ]
        recent_days = set(sorted({d for (_, d, _, _) in matching_keys}, reverse=True)[:limit])
        filtered = [k for k in matching_keys if k[1] in recent_days]
        filtered.sort(key=lambda k: (-k[1].toordinal(), k[2]))
        items = [
            BaselineItemResponse(
                day=d,
                metric_id=mid,
                ewma_mean=self.derived_baselines[(dev, d, mid, row_fv)].get("ewma_mean"),
                mad_sigma=self.derived_baselines[(dev, d, mid, row_fv)].get("mad_sigma"),
                valid_nights=int(self.derived_baselines[(dev, d, mid, row_fv)]["valid_nights"]),
                days_since_last=self.derived_baselines[(dev, d, mid, row_fv)].get("days_since_last"),
                confidence=str(self.derived_baselines[(dev, d, mid, row_fv)]["confidence"]),
                stale=bool(self.derived_baselines[(dev, d, mid, row_fv)]["stale"]),
                formula_version=row_fv,
            )
            for (dev, d, mid, row_fv) in filtered
        ]
        return BaselinesListResponse(
            device_id=device_id,
            formula_version=fv,
            count=len(items),
            items=items,
        )

    @staticmethod
    def _dict_to_sleep_session(s: dict[str, Any]) -> DailySleepSessionResponse:
        meta = s.get("metadata") or {}
        return DailySleepSessionResponse(
            start_ts=s["start_ts"],
            end_ts=s["end_ts"],
            biometric_day=s.get("biometric_day"),
            is_nap=bool(s.get("is_nap", False)),
            spt_min=s.get("spt_min"),
            tst_min=s.get("tst_min"),
            waso_min=s.get("waso_min"),
            efficiency=s.get("efficiency"),
            deep_min=meta.get("deep_min"),
            rem_min=meta.get("rem_min"),
            light_min=meta.get("light_min"),
            unknown_min=s.get("unknown_min"),
            disturbances=meta.get("disturbances"),
            coverage_pct=s.get("coverage_pct"),
            rr_coverage_pct=s.get("rr_coverage_pct"),
            resting_hr=s.get("resting_hr"),
            avg_hrv=s.get("avg_hrv"),
        )

    def get_sleep_detail(
        self,
        device_id: str,
        start_ts: datetime | None = None,
        day: date | None = None,
        include_naps: bool = False,
        formula_version: str | None = None,
    ) -> SleepDetailResponse | None:
        fv = formula_version or FORMULA_VERSION
        selected: dict[str, Any] | None = None
        day_sessions: list[dict[str, Any]] = []
        if start_ts is not None:
            cand = self.derived_sleep_sessions.get((device_id, _to_epoch_int(start_ts), fv))
            if cand is not None and (day is None or cand.get("biometric_day") == day):
                selected = cand
        elif day is not None:
            day_sessions = sorted(
                [
                    s
                    for (s_dev, _, s_fv), s in self.derived_sleep_sessions.items()
                    if s_dev == device_id and s_fv == fv and s.get("biometric_day") == day
                ],
                key=lambda s: (bool(s.get("is_nap", False)), s["start_ts"]),
            )
            if day_sessions:
                selected = next((s for s in day_sessions if not bool(s.get("is_nap", False))), None)
        else:
            return None

        if selected is None:
            return None

        naps: list[DailySleepSessionResponse] = []
        if include_naps and selected.get("biometric_day") is not None:
            if not day_sessions:
                day_sessions = sorted(
                    [
                        s
                        for (s_dev, _, s_fv), s in self.derived_sleep_sessions.items()
                        if s_dev == device_id
                        and s_fv == fv
                        and s.get("biometric_day") == selected.get("biometric_day")
                    ],
                    key=lambda s: s["start_ts"],
                )
            naps = [
                self._dict_to_sleep_session(s)
                for s in day_sessions
                if bool(s.get("is_nap", False)) and s["start_ts"] != selected["start_ts"]
            ]

        start_ep = _to_epoch_int(selected["start_ts"])
        end_ep = _to_epoch_int(selected["end_ts"])
        buckets: dict[int, list[float]] = {}
        for (dev, ts), bpm in self.hr_samples.items():
            if dev == device_id and start_ep <= ts <= end_ep:
                b_ep = (ts // 60) * 60
                buckets.setdefault(b_ep, []).append(float(bpm))

        hr_series = [
            SleepHrPointResponse(
                ts=datetime.fromtimestamp(b_ep, tz=timezone.utc),
                avg_bpm=sum(vals) / len(vals),
                min_bpm=min(vals),
                max_bpm=max(vals),
            )
            for b_ep, vals in sorted(buckets.items())
        ]
        base = self._dict_to_sleep_session(selected)
        return SleepDetailResponse(
            **base.model_dump(),
            device_id=device_id,
            formula_version=fv,
            stages=_parse_sleep_stages(selected.get("stages")),
            hr_series_1m=hr_series,
            naps=naps,
        )

    def list_workouts(
        self,
        device_id: str,
        start_day: date | None = None,
        end_day: date | None = None,
        category: str | None = None,
        tag: str | None = None,
        limit: int = 100,
        formula_version: str | None = None,
    ) -> WorkoutsListResponse:
        fv = formula_version or FORMULA_VERSION
        ordered = sorted(
            [w for w in self.manual_workouts.values() if w.device_id == device_id],
            key=lambda w: w.start_ts,
            reverse=True,
        )
        items: list[DailyWorkoutSummaryResponse] = []
        for wk in ordered:
            if category is not None and wk.category != category:
                continue
            if tag is not None and tag not in wk.tags:
                continue
            if start_day is not None or end_day is not None:
                wk_day = resolve_local_day(wk.start_ts, wk.tz_offset_min)
                if start_day is not None and wk_day < start_day:
                    continue
                if end_day is not None and wk_day > end_day:
                    continue
            items.append(self._workout_to_summary(wk, fv))
            if len(items) >= limit:
                break
        return WorkoutsListResponse(
            device_id=device_id,
            formula_version=fv,
            count=len(items),
            items=items,
        )

    def get_workout_series(
        self,
        workout_id: str,
        device_id: str | None = None,
        post_window_s: int = 180,
        formula_version: str | None = None,
    ) -> WorkoutSeriesResponse | None:
        wk = self.manual_workouts.get(workout_id)
        if wk is None or (device_id is not None and wk.device_id != device_id):
            return None
        fv = formula_version or FORMULA_VERSION
        summary = self._workout_to_summary(wk, fv)
        start_ep = _to_epoch_int(wk.start_ts)
        end_ep = _to_epoch_int(wk.end_ts)
        series_end_ep = end_ep + post_window_s
        matching_hr = sorted(
            [
                (ts, bpm)
                for (dev, ts), bpm in self.hr_samples.items()
                if dev == wk.device_id and start_ep <= ts <= series_end_ep
            ],
            key=lambda item: item[0],
        )
        samples = [
            WorkoutHrSampleResponse(
                ts=datetime.fromtimestamp(ts, tz=timezone.utc),
                elapsed_s=ts - start_ep,
                bpm=float(bpm),
                phase="workout" if ts <= end_ep else "recovery",
            )
            for ts, bpm in matching_hr
        ]
        return WorkoutSeriesResponse(
            workout=summary,
            device_id=wk.device_id,
            formula_version=fv,
            calories_kcal=summary.calories_kcal,
            post_window_s=post_window_s,
            sample_count=len(samples),
            samples=samples,
        )

    def get_workout_hr_preview(
        self,
        device_id: str,
        start_ts: datetime,
        end_ts: datetime,
    ) -> WorkoutHrPreviewResponse:
        start_ep = _to_epoch_int(start_ts)
        end_ep = _to_epoch_int(end_ts)
        vals = [
            float(bpm)
            for (dev, ts), bpm in self.hr_samples.items()
            if dev == device_id and start_ep <= ts <= end_ep
        ]
        sample_count = len(vals)
        duration_s = int((end_ts - start_ts).total_seconds())
        expected_samples = max(1, duration_s)
        coverage_pct = min(100.0, 100.0 * sample_count / expected_samples) if sample_count > 0 else 0.0
        return WorkoutHrPreviewResponse(
            device_id=device_id,
            start_ts=start_ts,
            end_ts=end_ts,
            duration_s=duration_s,
            sample_count=sample_count,
            expected_samples=expected_samples,
            coverage_pct=coverage_pct,
            avg_hr=(sum(vals) / sample_count) if sample_count > 0 else None,
            peak_hr=int(round(max(vals))) if sample_count > 0 else None,
            min_hr=int(round(min(vals))) if sample_count > 0 else None,
            has_hr_data=sample_count > 0,
        )

    def get_hr_intraday(
        self,
        device_id: str,
        day: date,
        bucket_min: int = 5,
        tz_offset_min: int | None = None,
        now_utc: datetime | None = None,
    ) -> HrIntradayResponse:
        bucket_min_int = max(1, int(bucket_min))
        bucket_sec = bucket_min_int * 60

        effective_tz_offset = tz_offset_min
        if effective_tz_offset is None:
            default_row = self.derived_daily_metrics.get((device_id, day, FORMULA_VERSION))
            if default_row is not None and default_row.get("tz_offset_min") is not None:
                effective_tz_offset = int(default_row["tz_offset_min"])
            else:
                other_rows = sorted(
                    [
                        (row_fv, row)
                        for (dev, d, row_fv), row in self.derived_daily_metrics.items()
                        if dev == device_id and d == day and row.get("tz_offset_min") is not None
                    ],
                    key=lambda item: item[0],
                    reverse=True,
                )
                if other_rows:
                    effective_tz_offset = int(other_rows[0][1]["tz_offset_min"])

        window_start_ts, window_end_ts, resolved_tz_offset, tz = _resolve_intraday_window(
            day=day,
            tz_offset_min=effective_tz_offset,
        )
        start_epoch = int(window_start_ts.timestamp())
        end_epoch = int(window_end_ts.timestamp())

        buckets: dict[int, list[float]] = {}
        for (dev, ts), bpm in self.hr_samples.items():
            if dev == device_id and start_epoch <= ts < end_epoch:
                b_epoch = start_epoch + ((ts - start_epoch) // bucket_sec) * bucket_sec
                buckets.setdefault(b_epoch, []).append(float(bpm))

        points: list[HrIntradayPointResponse] = []
        total_samples = 0
        total_bpm_sum = 0.0
        overall_min: int | None = None
        overall_max: int | None = None

        for b_epoch, vals in sorted(buckets.items()):
            cnt_int = len(vals)
            avg_val = sum(vals) / cnt_int
            min_val = int(round(min(vals)))
            max_val = int(round(max(vals)))
            points.append(
                HrIntradayPointResponse(
                    ts=datetime.fromtimestamp(b_epoch, tz=tz),
                    avg_bpm=avg_val,
                    min_bpm=min_val,
                    max_bpm=max_val,
                    sample_count=cnt_int,
                )
            )
            total_samples += cnt_int
            total_bpm_sum += sum(vals)
            overall_min = min_val if overall_min is None else min(overall_min, min_val)
            overall_max = max_val if overall_max is None else max(overall_max, max_val)

        overall_avg = (total_bpm_sum / total_samples) if total_samples > 0 else None
        coverage_pct = _compute_intraday_coverage_pct(
            sample_count=total_samples,
            window_start_ts=window_start_ts,
            window_end_ts=window_end_ts,
            now_utc=now_utc,
        )
        return HrIntradayResponse(
            device_id=device_id,
            day=day,
            tz_offset_min=resolved_tz_offset,
            bucket_min=bucket_min_int,
            window_start_ts=window_start_ts,
            window_end_ts=window_end_ts,
            sample_count=total_samples,
            coverage_pct=coverage_pct,
            min_bpm=overall_min,
            avg_bpm=overall_avg,
            max_bpm=overall_max,
            points=points,
        )

    def summary(self) -> dict[str, Any]:
        return {
            "raw_batches": len(self.raw_batches),
            "manual_workouts": len(self.manual_workouts),
            "applied_migrations": ["in_memory"],
        }
