"""OpenStrap local-first biometrics API — compatible with WHOOP 4.0 BLE hardware."""
from __future__ import annotations

import asyncio
import base64
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import gzip
import io
import json
import logging
from pathlib import Path
import struct
import threading
import time
from typing import Any, Literal
import uuid
import zlib

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse
from pydantic import AwareDatetime, ValidationError

from whoop_protocol import extract_historical_streams, extract_streams, parse_frame

from .analysis.steps import PedometerBucket
from .archive import write_raw_batch
from .auth import (
    SESSION_COOKIE_NAME,
    AuthContext,
    create_session_cookie_value,
    reject_cross_site_if_present,
    safe_compare,
    verify_api_auth,
)
from .config import Settings
from .export import (
    CoachBriefResponse,
    build_attachment_filename,
    build_coach_brief,
    build_daily_export,
    build_workouts_export,
    content_disposition_header,
    render_coach_brief_markdown,
    render_daily_export_csv,
    render_workouts_export_csv,
)
from .lab import LabSimulateRequest, LabSimulateResponse, run_lab_simulation
from .migrations import apply_migrations
from .models import (
    AuthLogoutResponse,
    AuthMeResponse,
    AuthSessionRequest,
    AuthSessionResponse,
    BaselinesListResponse,
    DailyMetricsListResponse,
    DeleteManualWorkoutResponse,
    DevicesListResponse,
    DiagnosticsIngestRequest,
    DiagnosticsIngestResponse,
    HrIntradayResponse,
    ManualWorkoutRequest,
    ManualWorkoutResponse,
    PedometerIngestRequest,
    PedometerIngestResponse,
    RawBatchRequest,
    RawBatchResponse,
    RawBulkBatchResult,
    RawBulkIngestResponse,
    RecomputeRequest,
    RecomputeResponse,
    SleepDetailResponse,
    UserProfileHistoryResponse,
    UserProfileRequest,
    UserProfileResponse,
    WorkoutHrPreviewResponse,
    WorkoutSeriesResponse,
    WorkoutsListResponse,
)
from .store import (
    PHYSIOLOGICAL_STREAM_KEYS,
    BatchConflictError,
    PostgresStore,
    StoreProtocol,
    extract_stream_time_bounds,
    resolve_local_day,
)

logger = logging.getLogger(__name__)


_HTTP_413 = getattr(status, "HTTP_413_CONTENT_TOO_LARGE", 413)
_HTTP_422 = getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", 422)


@dataclass
class _PendingRecompute:
    min_day: date
    max_day: date
    tz_offset_min: int | None
    task: asyncio.Task[None] | None = None


def _pack_length_prefixed(frames: list[bytes]) -> bytes:
    """Pack raw BLE frames into a simple deterministic binary container: [u32 LE len][frame]..."""
    parts: list[bytes] = []
    for frame in frames:
        parts.append(struct.pack("<I", len(frame)))
        parts.append(frame)
    return b"".join(parts)


def _decode_raw_frames(
    frames: list[bytes],
    device_clock_ref: int,
    wall_epoch: int,
) -> dict[str, list[dict[str, Any]]]:
    """Decode raw BLE frames via shared whoop_protocol extractors (realtime + historical)."""
    parsed = [parse_frame(frame) for frame in frames]
    rt_streams = extract_streams(parsed, device_clock_ref, wall_epoch)
    hist_streams = extract_historical_streams(parsed, device_clock_ref, wall_epoch)
    return {
        "hr": rt_streams["hr"] + hist_streams["hr"],
        "rr": rt_streams["rr"] + hist_streams["rr"],
        "spo2": hist_streams["spo2"],
        "skin_temp": hist_streams["skin_temp"],
        "resp": hist_streams["resp"],
        "gravity": hist_streams["gravity"],
        # Both extractors emit events/battery from the same frames; take once from hist_streams
        "events": hist_streams["events"],
        "battery": hist_streams["battery"],
    }


async def _read_body_limited(request: Request, max_bytes: int) -> bytes:
    """Read request body incrementally while enforcing a strict byte ceiling before full buffering."""
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > max_bytes:
                raise HTTPException(
                    status_code=_HTTP_413,
                    detail=f"Payload exceeds limit of {max_bytes} bytes",
                )
        except ValueError:
            pass

    buf = bytearray()
    async for chunk in request.stream():
        if not chunk:
            continue
        if len(buf) + len(chunk) > max_bytes:
            raise HTTPException(
                status_code=_HTTP_413,
                detail=f"Payload exceeds limit of {max_bytes} bytes",
            )
        buf.extend(chunk)
    return bytes(buf)


def _decompress_gzip_limited(
    data: bytes,
    max_bytes: int,
    chunk_size: int = 65536,
) -> bytes:
    """Decompress gzip payload in chunks while enforcing `max_bytes` (zip-bomb protection)."""
    buf = bytearray()
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(data), mode="rb") as gz:
            while True:
                chunk = gz.read(chunk_size)
                if not chunk:
                    break
                if len(buf) + len(chunk) > max_bytes:
                    raise HTTPException(
                        status_code=_HTTP_413,
                        detail=f"Decompressed payload exceeds limit of {max_bytes} bytes",
                    )
                buf.extend(chunk)
    except HTTPException:
        raise
    except (OSError, EOFError, zlib.error) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid gzip-compressed payload",
        ) from exc
    return bytes(buf)


def _cancel_debounced_recompute(app: FastAPI, device_id: str) -> bool:
    """Cancel any pending debounced recompute task for `device_id` and clear its pending range."""
    pending: dict[str, _PendingRecompute] = app.state.pending_recomputes
    entry = pending.pop(device_id, None)
    if entry is None:
        return False
    if entry.task is not None and not entry.task.done():
        entry.task.cancel()
        return True
    return False


def create_app(
    settings: Settings | None = None,
    store: StoreProtocol | None = None,
    run_migrations_on_startup: bool = True,
) -> FastAPI:
    cfg = settings or Settings.from_env()
    active_store: StoreProtocol = store or PostgresStore(
        cfg.db_connect_kwargs(),
        pool_min_size=cfg.db_pool_min_size,
        pool_max_size=cfg.db_pool_max_size,
    )

    async_locks: dict[str, asyncio.Lock] = {}
    thread_locks_guard = threading.Lock()
    thread_locks: dict[str, threading.Lock] = {}
    pending_recomputes: dict[str, _PendingRecompute] = {}

    def _get_async_lock(device_id: str) -> asyncio.Lock:
        lock = async_locks.get(device_id)
        if lock is None:
            lock = asyncio.Lock()
            async_locks[device_id] = lock
        return lock

    def _get_thread_lock(device_id: str) -> threading.Lock:
        with thread_locks_guard:
            lock = thread_locks.get(device_id)
            if lock is None:
                lock = threading.Lock()
                thread_locks[device_id] = lock
            return lock

    def _sync_recompute_locked(
        device_id: str,
        start_day: date | None,
        end_day: date | None,
        formula_version: str | None,
        tz_offset_min: int | None,
    ) -> RecomputeResponse:
        with _get_thread_lock(device_id):
            return app.state.store.recompute_device_metrics(
                device_id=device_id,
                start_day=start_day,
                end_day=end_day,
                formula_version=formula_version,
                tz_offset_min=tz_offset_min,
            )

    async def _run_recompute_locked(
        device_id: str,
        start_day: date | None = None,
        end_day: date | None = None,
        formula_version: str | None = None,
        tz_offset_min: int | None = None,
    ) -> RecomputeResponse:
        async with _get_async_lock(device_id):
            return await asyncio.to_thread(
                _sync_recompute_locked,
                device_id,
                start_day,
                end_day,
                formula_version,
                tz_offset_min,
            )

    async def _debounced_worker(device_id: str, entry: _PendingRecompute) -> None:
        try:
            await asyncio.sleep(app.state.settings.ingest_recompute_debounce_s)
            if pending_recomputes.get(device_id) is entry:
                pending_recomputes.pop(device_id, None)
            await _run_recompute_locked(
                device_id=device_id,
                start_day=entry.min_day,
                end_day=entry.max_day,
                tz_offset_min=entry.tz_offset_min,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception(
                "Background debounced recompute failed for device_id=%s", device_id
            )

    def _schedule_debounced_recompute(
        device_id: str,
        win_start: date,
        win_end: date,
        tz_offset_min: int | None,
    ) -> None:
        debounce_s = app.state.settings.ingest_recompute_debounce_s
        if debounce_s <= 0:
            return
        existing = pending_recomputes.get(device_id)
        if existing is not None:
            if existing.task is not None and not existing.task.done():
                existing.task.cancel()
            merged_start = min(existing.min_day, win_start)
            merged_end = max(existing.max_day, win_end)
            merged_tz = tz_offset_min if tz_offset_min is not None else existing.tz_offset_min
        else:
            merged_start = win_start
            merged_end = win_end
            merged_tz = tz_offset_min

        entry = _PendingRecompute(
            min_day=merged_start,
            max_day=merged_end,
            tz_offset_min=merged_tz,
        )
        pending_recomputes[device_id] = entry
        entry.task = asyncio.create_task(_debounced_worker(device_id, entry))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if run_migrations_on_startup and isinstance(active_store, PostgresStore):
            import psycopg

            with psycopg.connect(**cfg.db_connect_kwargs()) as conn:
                apply_migrations(conn, cfg.migrations_dir)
        if isinstance(active_store, PostgresStore):
            active_store.open()
        try:
            yield
        finally:
            tasks = [
                entry.task
                for entry in pending_recomputes.values()
                if entry.task is not None and not entry.task.done()
            ]
            pending_recomputes.clear()
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            if isinstance(active_store, PostgresStore):
                active_store.close()

    docs_url = "/docs" if cfg.enable_openapi_docs else None
    redoc_url = "/redoc" if cfg.enable_openapi_docs else None
    openapi_url = "/openapi.json" if cfg.enable_openapi_docs else None
    app = FastAPI(
        title="OpenStrap Biometrics API",
        version="0.3.0",
        lifespan=lifespan,
        docs_url=docs_url,
        redoc_url=redoc_url,
        openapi_url=openapi_url,
    )
    app.state.settings = cfg
    app.state.store = active_store
    app.state.pending_recomputes = pending_recomputes

    lab_semaphore = asyncio.Semaphore(2)
    login_failures_lock = threading.Lock()
    login_failures: dict[str, deque[float]] = {}

    @app.middleware("http")
    async def add_security_headers(request: Request, call_next: Any) -> Response:
        response: Response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; font-src 'self'; connect-src 'self'; "
            "frame-ancestors 'none'; base-uri 'self'; form-action 'self'",
        )
        return response

    # ── Health & Auth ─────────────────────────────────────────────────────────

    @app.get("/health")
    def health() -> dict[str, Any]:
        db_ok = app.state.store.ping()
        return {"status": "ok" if db_ok else "degraded", "db": db_ok}

    @app.post("/v1/auth/session", response_model=AuthSessionResponse)
    def create_auth_session(
        req: AuthSessionRequest,
        request: Request,
        response: Response,
    ) -> AuthSessionResponse:
        reject_cross_site_if_present(request)
        settings_obj: Settings = app.state.settings
        client_key = request.client.host if request.client else "unknown"
        now_mono = time.monotonic()
        window_s = settings_obj.auth_login_rate_limit_window_s
        max_failures = settings_obj.auth_login_rate_limit_max_failures

        with login_failures_lock:
            attempts = login_failures.get(client_key)
            if attempts is not None:
                while attempts and (now_mono - attempts[0]) > window_s:
                    attempts.popleft()
                if len(attempts) >= max_failures:
                    raise HTTPException(
                        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                        detail="Too many failed authentication attempts; try again later",
                    )

        if not settings_obj.api_token or not safe_compare(
            req.token, settings_obj.api_token
        ):
            with login_failures_lock:
                attempts = login_failures.setdefault(client_key, deque())
                attempts.append(now_mono)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid token",
                headers={"WWW-Authenticate": "Bearer"},
            )

        with login_failures_lock:
            login_failures.pop(client_key, None)
        cookie_val, exp = create_session_cookie_value(
            api_token=settings_obj.api_token,
            ttl_s=settings_obj.session_ttl_s,
        )
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=cookie_val,
            max_age=settings_obj.session_ttl_s,
            expires=exp,
            httponly=True,
            secure=settings_obj.session_cookie_secure,
            samesite="strict",
            path="/",
        )
        return AuthSessionResponse(
            authenticated=True,
            auth_method="cookie",
            expires_at=datetime.fromtimestamp(exp, tz=timezone.utc),
        )

    @app.post("/v1/auth/logout", response_model=AuthLogoutResponse)
    def logout_auth_session(
        response: Response,
        _auth: AuthContext = Depends(verify_api_auth),
    ) -> AuthLogoutResponse:
        settings_obj: Settings = app.state.settings
        response.delete_cookie(
            key=SESSION_COOKIE_NAME,
            path="/",
            httponly=True,
            secure=settings_obj.session_cookie_secure,
            samesite="strict",
        )
        return AuthLogoutResponse(authenticated=False, status="logged_out")

    @app.get("/v1/auth/me", response_model=AuthMeResponse)
    def auth_me(auth: AuthContext = Depends(verify_api_auth)) -> AuthMeResponse:
        return AuthMeResponse(
            authenticated=True,
            auth_method=auth.method,
            user=auth.user,
        )

    # ── Status & Devices ──────────────────────────────────────────────────────

    @app.get("/v1/status")
    def api_status(_auth: AuthContext = Depends(verify_api_auth)) -> dict[str, Any]:
        return {"status": "ok", **app.state.store.summary()}

    @app.get("/v1/devices", response_model=DevicesListResponse)
    async def list_devices(
        _auth: AuthContext = Depends(verify_api_auth),
    ) -> DevicesListResponse:
        return await asyncio.to_thread(app.state.store.list_devices)

    # ── Raw Ingest ────────────────────────────────────────────────────────────

    @app.post("/v1/ingest/raw", response_model=RawBatchResponse)
    async def ingest_raw(
        req: RawBatchRequest,
        _auth: AuthContext = Depends(verify_api_auth),
    ) -> RawBatchResponse:
        frames: list[bytes] = []
        for idx, b64_item in enumerate(req.frames_b64):
            try:
                raw = base64.b64decode(b64_item, validate=True)
            except Exception as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Invalid base64 frame at index {idx}",
                ) from exc
            frames.append(raw)

        # Archive immutable raw bytes on disk first (idempotent for identical retries)
        payload = _pack_length_prefixed(frames)
        try:
            archived = await asyncio.to_thread(
                write_raw_batch,
                raw_root=app.state.settings.raw_root,
                device_id=req.device_id,
                batch_id=req.batch_id,
                payload=payload,
                received_at=req.wall_clock_ref,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=str(exc),
            ) from exc

        # Decode valid frames via shared whoop_protocol decoder (realtime + historical)
        wall_epoch = int(req.wall_clock_ref.timestamp())
        decoded = _decode_raw_frames(frames, req.device_clock_ref, wall_epoch)

        try:
            duplicate = await asyncio.to_thread(
                app.state.store.record_raw_batch,
                req=req,
                archived=archived,
                decoded_streams=decoded,
                packet_count=len(frames),
            )
        except BatchConflictError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=str(exc),
            ) from exc

        if not duplicate:
            min_ts, max_ts = extract_stream_time_bounds(
                decoded, keys=PHYSIOLOGICAL_STREAM_KEYS
            )
            if min_ts is not None and max_ts is not None:
                min_day = resolve_local_day(min_ts, req.tz_offset_min)
                max_day = resolve_local_day(max_ts, req.tz_offset_min)
                _schedule_debounced_recompute(
                    device_id=req.device_id,
                    win_start=min_day - timedelta(days=1),
                    win_end=max_day,
                    tz_offset_min=req.tz_offset_min,
                )

        return RawBatchResponse(
            batch_id=req.batch_id,
            duplicate=duplicate,
            packet_count=len(frames),
            sha256=archived.sha256,
            byte_size=archived.byte_size,
            file_path=archived.file_path,
        )

    @app.post("/v1/ingest/raw-bulk", response_model=RawBulkIngestResponse)
    async def ingest_raw_bulk(
        request: Request,
        _auth: AuthContext = Depends(verify_api_auth),
    ) -> RawBulkIngestResponse:
        settings_obj: Settings = app.state.settings
        raw_body = await _read_body_limited(
            request, settings_obj.raw_bulk_max_decompressed_bytes
        )
        content_encoding = (request.headers.get("content-encoding") or "").lower()
        if "gzip" in content_encoding:
            body_bytes = await asyncio.to_thread(
                _decompress_gzip_limited,
                raw_body,
                settings_obj.raw_bulk_max_decompressed_bytes,
            )
        else:
            body_bytes = raw_body

        try:
            payload_obj = json.loads(body_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid JSON payload",
            ) from exc

        if not isinstance(payload_obj, dict) or not isinstance(
            payload_obj.get("batches"), list
        ):
            raise HTTPException(
                status_code=_HTTP_422,
                detail="Payload must be a JSON object containing a 'batches' list",
            )

        batches: list[Any] = payload_obj["batches"]
        if not (1 <= len(batches) <= settings_obj.raw_bulk_max_batches):
            raise HTTPException(
                status_code=_HTTP_422,
                detail=(
                    f"'batches' length must be between 1 and "
                    f"{settings_obj.raw_bulk_max_batches}"
                ),
            )

        results: list[RawBulkBatchResult] = []
        accepted = 0
        duplicates = 0
        errors = 0
        # device_id -> [min_ts, max_ts, tz_offset_min]
        device_bounds: dict[str, list[Any]] = {}

        for idx, item in enumerate(batches):
            fallback_batch_id = (
                item.get("batch_id")
                if isinstance(item, dict) and isinstance(item.get("batch_id"), str) and item.get("batch_id")
                else f"index-{idx}"
            )
            try:
                batch_req = RawBatchRequest.model_validate(item)
                frames: list[bytes] = []
                for frame_idx, b64_item in enumerate(batch_req.frames_b64):
                    try:
                        frames.append(base64.b64decode(b64_item, validate=True))
                    except Exception as exc:
                        raise ValueError(f"Invalid base64 frame at index {frame_idx}") from exc

                packed = _pack_length_prefixed(frames)
                archived = await asyncio.to_thread(
                    write_raw_batch,
                    raw_root=settings_obj.raw_root,
                    device_id=batch_req.device_id,
                    batch_id=batch_req.batch_id,
                    payload=packed,
                    received_at=batch_req.wall_clock_ref,
                )

                wall_epoch = int(batch_req.wall_clock_ref.timestamp())
                decoded = _decode_raw_frames(
                    frames, batch_req.device_clock_ref, wall_epoch
                )

                duplicate = await asyncio.to_thread(
                    app.state.store.record_raw_batch,
                    req=batch_req,
                    archived=archived,
                    decoded_streams=decoded,
                    packet_count=len(frames),
                    synchronous_commit_off=True,
                )

                if duplicate:
                    duplicates += 1
                    results.append(
                        RawBulkBatchResult(
                            batch_id=batch_req.batch_id,
                            status="duplicate",
                            frames_received=len(frames),
                            streams_written=0,
                        )
                    )
                else:
                    accepted += 1
                    streams_written = sum(len(rows) for rows in decoded.values())
                    results.append(
                        RawBulkBatchResult(
                            batch_id=batch_req.batch_id,
                            status="ok",
                            frames_received=len(frames),
                            streams_written=streams_written,
                        )
                    )
                    min_ts, max_ts = extract_stream_time_bounds(
                        decoded, keys=PHYSIOLOGICAL_STREAM_KEYS
                    )
                    if min_ts is not None and max_ts is not None:
                        bounds = device_bounds.get(batch_req.device_id)
                        if bounds is None:
                            device_bounds[batch_req.device_id] = [
                                min_ts,
                                max_ts,
                                batch_req.tz_offset_min,
                            ]
                        else:
                            if min_ts < bounds[0]:
                                bounds[0] = min_ts
                            if max_ts > bounds[1]:
                                bounds[1] = max_ts
                            if batch_req.tz_offset_min is not None:
                                bounds[2] = batch_req.tz_offset_min
            except (ValidationError, BatchConflictError, ValueError) as exc:
                errors += 1
                logger.warning(
                    "Raw bulk batch %s rejected permanently: %s",
                    fallback_batch_id,
                    exc,
                )
                results.append(
                    RawBulkBatchResult(
                        batch_id=fallback_batch_id,
                        status="error",
                        error=str(exc),
                    )
                )
            except Exception:
                errors += 1
                logger.exception(
                    "Raw bulk batch %s failed with a transient error",
                    fallback_batch_id,
                )
                results.append(
                    RawBulkBatchResult(
                        batch_id=fallback_batch_id,
                        status="transient_error",
                        error="Transient server error",
                    )
                )

        for device_id, (min_ts, max_ts, tz_offset_min) in device_bounds.items():
            min_day = resolve_local_day(min_ts, tz_offset_min)
            max_day = resolve_local_day(max_ts, tz_offset_min)
            _schedule_debounced_recompute(
                device_id=device_id,
                win_start=min_day - timedelta(days=1),
                win_end=max_day,
                tz_offset_min=tz_offset_min,
            )

        return RawBulkIngestResponse(
            status="ok",
            accepted=accepted,
            duplicates=duplicates,
            errors=errors,
            results=results,
        )

    @app.post("/v1/ingest/diagnostics", response_model=DiagnosticsIngestResponse)
    async def ingest_diagnostics(
        request: Request,
        _auth: AuthContext = Depends(verify_api_auth),
    ) -> DiagnosticsIngestResponse:
        settings_obj: Settings = app.state.settings
        raw_body = await _read_body_limited(
            request, settings_obj.raw_bulk_max_decompressed_bytes
        )
        content_encoding = (request.headers.get("content-encoding") or "").lower()
        if "gzip" in content_encoding:
            body_bytes = await asyncio.to_thread(
                _decompress_gzip_limited,
                raw_body,
                settings_obj.raw_bulk_max_decompressed_bytes,
            )
        else:
            if len(raw_body) > settings_obj.raw_bulk_max_decompressed_bytes:
                raise HTTPException(
                    status_code=_HTTP_413,
                    detail=(
                        "Payload exceeds limit of "
                        f"{settings_obj.raw_bulk_max_decompressed_bytes} bytes"
                    ),
                )
            body_bytes = raw_body

        try:
            payload_obj = json.loads(body_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid JSON payload",
            ) from exc

        try:
            req = DiagnosticsIngestRequest.model_validate(payload_obj)
        except ValidationError as exc:
            raise HTTPException(
                status_code=_HTTP_422,
                detail=str(exc),
            ) from exc

        return await asyncio.to_thread(app.state.store.ingest_flight_events, req)

    @app.post("/v1/ingest/pedometer", response_model=PedometerIngestResponse)
    async def ingest_pedometer(
        req: PedometerIngestRequest,
        _auth: AuthContext = Depends(verify_api_auth),
    ) -> PedometerIngestResponse:
        domain_buckets = [
            PedometerBucket(
                start_ts=int(b.start_ts.timestamp()),
                end_ts=int(b.end_ts.timestamp()),
                steps=b.steps,
                distance_m=b.distance_m,
                source=b.source,
            )
            for b in req.buckets
        ]
        upserted = await asyncio.to_thread(
            app.state.store.record_pedometer_buckets,
            req.device_id,
            domain_buckets,
        )
        if upserted > 0:
            min_day = min(resolve_local_day(b.start_ts, req.tz_offset_min) for b in domain_buckets)
            max_day = max(resolve_local_day(b.start_ts, req.tz_offset_min) for b in domain_buckets)
            _schedule_debounced_recompute(
                device_id=req.device_id,
                win_start=min_day,
                win_end=max_day,
                tz_offset_min=req.tz_offset_min,
            )
        return PedometerIngestResponse(
            status="ok",
            device_id=req.device_id,
            upserted=upserted,
        )

    # ── Workouts (Read, Drill-Down, Preview, Manual Upsert/Delete) ────────────

    @app.get("/v1/workouts/hr-preview", response_model=WorkoutHrPreviewResponse)
    async def get_workout_hr_preview(
        device_id: str = Query(..., min_length=1, max_length=64),
        start_ts: AwareDatetime = Query(...),
        end_ts: AwareDatetime = Query(...),
        _auth: AuthContext = Depends(verify_api_auth),
    ) -> WorkoutHrPreviewResponse:
        if end_ts <= start_ts:
            raise HTTPException(
                status_code=_HTTP_422,
                detail="end_ts must be strictly after start_ts",
            )
        if (end_ts - start_ts).total_seconds() > 86400:
            raise HTTPException(
                status_code=_HTTP_422,
                detail="Preview window cannot exceed 24 hours",
            )
        return await asyncio.to_thread(
            app.state.store.get_workout_hr_preview,
            device_id=device_id,
            start_ts=start_ts,
            end_ts=end_ts,
        )

    @app.get("/v1/workouts", response_model=WorkoutsListResponse)
    async def list_workouts(
        device_id: str = Query(..., min_length=1, max_length=64),
        start_day: date | None = None,
        end_day: date | None = None,
        category: str | None = None,
        tag: str | None = None,
        limit: int = Query(default=100, ge=1, le=500),
        formula_version: str | None = None,
        _auth: AuthContext = Depends(verify_api_auth),
    ) -> WorkoutsListResponse:
        if start_day is not None and end_day is not None and end_day < start_day:
            raise HTTPException(
                status_code=_HTTP_422,
                detail="end_day must be on or after start_day",
            )
        return await asyncio.to_thread(
            app.state.store.list_workouts,
            device_id=device_id,
            start_day=start_day,
            end_day=end_day,
            category=category,
            tag=tag,
            limit=limit,
            formula_version=formula_version,
        )

    @app.get("/v1/workouts/{workout_id}/series", response_model=WorkoutSeriesResponse)
    async def get_workout_series(
        workout_id: str,
        device_id: str | None = Query(default=None, min_length=1, max_length=64),
        post_window_s: int = Query(default=180, ge=0, le=600),
        formula_version: str | None = None,
        _auth: AuthContext = Depends(verify_api_auth),
    ) -> WorkoutSeriesResponse:
        series = await asyncio.to_thread(
            app.state.store.get_workout_series,
            workout_id=workout_id,
            device_id=device_id,
            post_window_s=post_window_s,
            formula_version=formula_version,
        )
        if series is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Workout not found",
            )
        return series

    @app.post("/v1/workouts/manual", response_model=ManualWorkoutResponse)
    async def upsert_manual_workout(
        req: ManualWorkoutRequest,
        _auth: AuthContext = Depends(verify_api_auth),
    ) -> ManualWorkoutResponse:
        had_explicit_id = req.workout_id is not None
        resolved_workout_id = req.workout_id or str(uuid.uuid4())
        resolved_req = (
            req
            if had_explicit_id
            else req.model_copy(update={"workout_id": resolved_workout_id})
        )

        existing_meta = (
            await asyncio.to_thread(
                app.state.store.get_manual_workout_meta, resolved_workout_id
            )
            if had_explicit_id
            else None
        )
        old_day = (
            resolve_local_day(
                existing_meta["start_ts"], existing_meta.get("tz_offset_min")
            )
            if existing_meta is not None
            else None
        )
        new_day = resolve_local_day(resolved_req.start_ts, resolved_req.tz_offset_min)
        recompute_start = (
            min(old_day, new_day) if old_day is not None else new_day
        ) - timedelta(days=1)
        recompute_end = max(old_day, new_day) if old_day is not None else new_day

        before_hrmax = await asyncio.to_thread(
            app.state.store.get_device_hrmax_state,
            resolved_req.device_id,
            recompute_end,
        )
        latest_computed_day: date | None = before_hrmax["latest_computed_day"]
        prev_hrmax: float | None = before_hrmax["max_hrmax_upto_day"]
        min_future_hrmax: float | None = before_hrmax["min_hrmax_after_day"]

        result = await asyncio.to_thread(
            app.state.store.upsert_manual_workout, resolved_req
        )
        await _run_recompute_locked(
            device_id=resolved_req.device_id,
            start_day=recompute_start,
            end_day=recompute_end,
            tz_offset_min=resolved_req.tz_offset_min,
        )

        wk_metrics = await asyncio.to_thread(
            app.state.store.get_workout_summary, resolved_workout_id
        )
        after_hrmax = await asyncio.to_thread(
            app.state.store.get_device_hrmax_state,
            resolved_req.device_id,
            recompute_end,
        )
        new_hrmax: float | None = after_hrmax["max_hrmax_upto_day"]

        if latest_computed_day is not None and latest_computed_day > recompute_end:
            hrmax_increased = (
                (
                    new_hrmax is not None
                    and prev_hrmax is not None
                    and new_hrmax > prev_hrmax + 1e-6
                )
                or (
                    new_hrmax is not None
                    and min_future_hrmax is not None
                    and new_hrmax > min_future_hrmax + 1e-6
                )
                or (
                    wk_metrics is not None
                    and wk_metrics.robust_peak_hr is not None
                    and min_future_hrmax is not None
                    and wk_metrics.robust_peak_hr > min_future_hrmax + 1e-6
                )
            )
            if hrmax_increased:
                await _run_recompute_locked(
                    device_id=resolved_req.device_id,
                    start_day=recompute_end + timedelta(days=1),
                    end_day=latest_computed_day,
                    tz_offset_min=resolved_req.tz_offset_min,
                )
                recompute_end = latest_computed_day

        return ManualWorkoutResponse(
            workout_id=resolved_workout_id,
            status=result,
            metrics=wk_metrics,
            recomputed_start_day=recompute_start,
            recomputed_end_day=recompute_end,
        )

    @app.delete("/v1/workouts/manual/{workout_id}", response_model=DeleteManualWorkoutResponse)
    async def delete_manual_workout(
        workout_id: str,
        _auth: AuthContext = Depends(verify_api_auth),
    ) -> DeleteManualWorkoutResponse:
        deleted_info = await asyncio.to_thread(
            app.state.store.delete_manual_workout, workout_id
        )
        if deleted_info is None:
            return DeleteManualWorkoutResponse(
                workout_id=workout_id,
                deleted=False,
                recomputed_day=None,
            )

        wk_day = resolve_local_day(
            deleted_info["start_ts"], deleted_info.get("tz_offset_min")
        )
        await _run_recompute_locked(
            device_id=deleted_info["device_id"],
            start_day=wk_day - timedelta(days=1),
            end_day=wk_day,
            tz_offset_min=deleted_info.get("tz_offset_min"),
        )
        return DeleteManualWorkoutResponse(
            workout_id=workout_id,
            deleted=True,
            recomputed_day=wk_day,
        )

    # ── Metrics, Baselines, Sleep Detail & Recompute ──────────────────────────

    @app.post("/v1/recompute", response_model=RecomputeResponse)
    async def recompute_metrics(
        req: RecomputeRequest,
        _auth: AuthContext = Depends(verify_api_auth),
    ) -> RecomputeResponse:
        _cancel_debounced_recompute(app, req.device_id)
        return await _run_recompute_locked(
            device_id=req.device_id,
            start_day=req.start_day,
            end_day=req.end_day,
            formula_version=req.formula_version,
            tz_offset_min=req.tz_offset_min,
        )

    @app.get("/v1/metrics/daily", response_model=DailyMetricsListResponse)
    async def get_daily_metrics(
        device_id: str = Query(..., min_length=1, max_length=64),
        start_day: date | None = None,
        end_day: date | None = None,
        limit: int = Query(default=30, ge=1, le=365),
        formula_version: str | None = None,
        _auth: AuthContext = Depends(verify_api_auth),
    ) -> DailyMetricsListResponse:
        if start_day is not None and end_day is not None and end_day < start_day:
            raise HTTPException(
                status_code=_HTTP_422,
                detail="end_day must be on or after start_day",
            )
        return await asyncio.to_thread(
            app.state.store.get_daily_metrics,
            device_id=device_id,
            start_day=start_day,
            end_day=end_day,
            limit=limit,
            formula_version=formula_version,
        )

    @app.get("/v1/metrics/baselines", response_model=BaselinesListResponse)
    async def get_baselines(
        device_id: str = Query(..., min_length=1, max_length=64),
        start_day: date | None = None,
        end_day: date | None = None,
        limit: int = Query(default=90, ge=1, le=365),
        formula_version: str | None = None,
        metric_id: str | None = None,
        _auth: AuthContext = Depends(verify_api_auth),
    ) -> BaselinesListResponse:
        if start_day is not None and end_day is not None and end_day < start_day:
            raise HTTPException(
                status_code=_HTTP_422,
                detail="end_day must be on or after start_day",
            )
        return await asyncio.to_thread(
            app.state.store.get_baselines,
            device_id=device_id,
            start_day=start_day,
            end_day=end_day,
            limit=limit,
            formula_version=formula_version,
            metric_id=metric_id,
        )

    @app.get("/v1/metrics/hr-intraday", response_model=HrIntradayResponse)
    async def get_hr_intraday(
        device_id: str = Query(..., min_length=1, max_length=64),
        day: date = Query(...),
        bucket_min: int = Query(default=5, ge=1, le=60),
        tz_offset_min: int | None = Query(default=None, ge=-840, le=840),
        _auth: AuthContext = Depends(verify_api_auth),
    ) -> HrIntradayResponse:
        return await asyncio.to_thread(
            app.state.store.get_hr_intraday,
            device_id=device_id,
            day=day,
            bucket_min=bucket_min,
            tz_offset_min=tz_offset_min,
        )

    @app.get("/v1/sleep/detail", response_model=SleepDetailResponse)
    async def get_sleep_detail(
        device_id: str = Query(..., min_length=1, max_length=64),
        start_ts: AwareDatetime | None = None,
        day: date | None = None,
        include_naps: bool = False,
        formula_version: str | None = None,
        _auth: AuthContext = Depends(verify_api_auth),
    ) -> SleepDetailResponse:
        if start_ts is None and day is None:
            raise HTTPException(
                status_code=_HTTP_422,
                detail="Either day or start_ts must be provided",
            )
        detail = await asyncio.to_thread(
            app.state.store.get_sleep_detail,
            device_id=device_id,
            start_ts=start_ts,
            day=day,
            include_naps=include_naps,
            formula_version=formula_version,
        )
        if detail is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Sleep session not found",
            )
        return detail

    # ── User Profile ──────────────────────────────────────────────────────────

    @app.post("/v1/profile", response_model=UserProfileResponse)
    async def upsert_profile(
        req: UserProfileRequest,
        _auth: AuthContext = Depends(verify_api_auth),
    ) -> UserProfileResponse:
        return await asyncio.to_thread(app.state.store.upsert_user_profile, req)

    @app.get("/v1/profile", response_model=UserProfileResponse)
    async def get_profile(
        device_id: str = Query(..., min_length=1, max_length=64),
        as_of: date | None = None,
        _auth: AuthContext = Depends(verify_api_auth),
    ) -> UserProfileResponse:
        profile = await asyncio.to_thread(
            app.state.store.get_latest_user_profile, device_id, as_of
        )
        if profile is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="User profile not found",
            )
        return profile

    @app.get("/v1/profile/history", response_model=UserProfileHistoryResponse)
    async def get_profile_history(
        device_id: str = Query(..., min_length=1, max_length=64),
        limit: int = Query(default=50, ge=1, le=200),
        _auth: AuthContext = Depends(verify_api_auth),
    ) -> UserProfileHistoryResponse:
        return await asyncio.to_thread(
            app.state.store.get_user_profile_history,
            device_id=device_id,
            limit=limit,
        )

    # ── AI Coach Brief, Data Exports & Laboratory Dry-Run (Slice 5.2) ─────────

    def _validate_optional_day_range(start_day: date | None, end_day: date | None) -> None:
        if start_day is not None and end_day is not None and end_day < start_day:
            raise HTTPException(
                status_code=_HTTP_422,
                detail="end_day must be on or after start_day",
            )

    @app.get("/v1/coach/brief", response_model=None)
    async def get_coach_brief(
        device_id: str = Query(..., min_length=1, max_length=64),
        days: int = Query(default=14, ge=1, le=90),
        format: Literal["json", "markdown"] = Query(default="json"),
        formula_version: str | None = None,
        _auth: AuthContext = Depends(verify_api_auth),
    ) -> CoachBriefResponse | Response:
        brief = await asyncio.to_thread(
            build_coach_brief,
            app.state.store,
            device_id=device_id,
            days=days,
            formula_version=formula_version,
        )
        if format == "markdown":
            md_body = render_coach_brief_markdown(brief)
            return Response(content=md_body, media_type="text/markdown; charset=utf-8")
        return brief

    @app.get("/v1/export/daily.json")
    async def export_daily_json(
        device_id: str = Query(..., min_length=1, max_length=64),
        start_day: date | None = None,
        end_day: date | None = None,
        formula_version: str | None = None,
        _auth: AuthContext = Depends(verify_api_auth),
    ) -> Response:
        _validate_optional_day_range(start_day, end_day)
        export_data = await asyncio.to_thread(
            build_daily_export,
            app.state.store,
            device_id=device_id,
            start_day=start_day,
            end_day=end_day,
            formula_version=formula_version,
        )
        filename = build_attachment_filename("daily", device_id, "json", start_day, end_day)
        return Response(
            content=export_data.model_dump_json(indent=2),
            media_type="application/json",
            headers=content_disposition_header(filename),
        )

    @app.get("/v1/export/daily.csv")
    async def export_daily_csv(
        device_id: str = Query(..., min_length=1, max_length=64),
        start_day: date | None = None,
        end_day: date | None = None,
        formula_version: str | None = None,
        _auth: AuthContext = Depends(verify_api_auth),
    ) -> Response:
        _validate_optional_day_range(start_day, end_day)
        export_data = await asyncio.to_thread(
            build_daily_export,
            app.state.store,
            device_id=device_id,
            start_day=start_day,
            end_day=end_day,
            formula_version=formula_version,
        )
        csv_body = render_daily_export_csv(export_data)
        filename = build_attachment_filename("daily", device_id, "csv", start_day, end_day)
        return Response(
            content=csv_body,
            media_type="text/csv; charset=utf-8",
            headers=content_disposition_header(filename),
        )

    @app.get("/v1/export/workouts.json")
    async def export_workouts_json(
        device_id: str = Query(..., min_length=1, max_length=64),
        start_day: date | None = None,
        end_day: date | None = None,
        category: str | None = None,
        tag: str | None = None,
        formula_version: str | None = None,
        _auth: AuthContext = Depends(verify_api_auth),
    ) -> Response:
        _validate_optional_day_range(start_day, end_day)
        export_data = await asyncio.to_thread(
            build_workouts_export,
            app.state.store,
            device_id=device_id,
            start_day=start_day,
            end_day=end_day,
            category=category,
            tag=tag,
            formula_version=formula_version,
        )
        filename = build_attachment_filename("workouts", device_id, "json", start_day, end_day)
        return Response(
            content=export_data.model_dump_json(indent=2),
            media_type="application/json",
            headers=content_disposition_header(filename),
        )

    @app.get("/v1/export/workouts.csv")
    async def export_workouts_csv(
        device_id: str = Query(..., min_length=1, max_length=64),
        start_day: date | None = None,
        end_day: date | None = None,
        category: str | None = None,
        tag: str | None = None,
        formula_version: str | None = None,
        _auth: AuthContext = Depends(verify_api_auth),
    ) -> Response:
        _validate_optional_day_range(start_day, end_day)
        export_data = await asyncio.to_thread(
            build_workouts_export,
            app.state.store,
            device_id=device_id,
            start_day=start_day,
            end_day=end_day,
            category=category,
            tag=tag,
            formula_version=formula_version,
        )
        csv_body = render_workouts_export_csv(export_data)
        filename = build_attachment_filename("workouts", device_id, "csv", start_day, end_day)
        return Response(
            content=csv_body,
            media_type="text/csv; charset=utf-8",
            headers=content_disposition_header(filename),
        )

    @app.post("/v1/lab/simulate", response_model=LabSimulateResponse)
    async def simulate_lab(
        req: LabSimulateRequest,
        _auth: AuthContext = Depends(verify_api_auth),
    ) -> LabSimulateResponse:
        async with lab_semaphore:
            return await asyncio.to_thread(run_lab_simulation, app.state.store, req)

    # ── Hard /v1/* 404 JSON Guard & Defensive Conditional SPA Static Serving ──

    @app.api_route(
        "/v1",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
        include_in_schema=False,
    )
    @app.api_route(
        "/v1/{rest:path}",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
        include_in_schema=False,
    )
    def api_not_found(rest: str = "") -> Response:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Not found",
        )

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_web_spa(full_path: str) -> FileResponse:
        # Hard guarantee: unknown /v1/* paths ALWAYS return 404 JSON, never index.html
        if full_path == "v1" or full_path.startswith("v1/"):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Not found",
            )
        if not app.state.settings.enable_openapi_docs and full_path in {
            "docs",
            "docs/oauth2-redirect",
            "redoc",
            "openapi.json",
        }:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Not found",
            )

        dist_root = app.state.settings.web_dist_dir.resolve()
        index_file = dist_root / "index.html"
        if not index_file.is_file():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Not found",
            )

        if full_path:
            # Guard against path traversal and absolute-path injection
            if full_path.startswith("/") or Path(full_path).is_absolute():
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Not found",
                )
            candidate = (dist_root / full_path).resolve()
            if not candidate.is_relative_to(dist_root):
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Not found",
                )
            if candidate.is_file():
                if full_path.startswith("assets/") or candidate.is_relative_to(dist_root / "assets"):
                    headers = {"Cache-Control": "public, max-age=31536000, immutable"}
                elif candidate == index_file:
                    headers = {"Cache-Control": "no-cache"}
                else:
                    headers = {}
                return FileResponse(candidate, headers=headers)
            if full_path.startswith("assets/"):
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Not found",
                )

        return FileResponse(index_file, headers={"Cache-Control": "no-cache"})

    return app


app = create_app()
