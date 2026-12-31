# OpenStrap Architecture

OpenStrap is a local-first, self-hosted biometrics platform built for raw BLE telemetry capture (compatible with WHOOP 4.0 hardware), deterministic physiological recomputation, and interactive multi-week analysis.

The system is designed around five non-negotiable engineering invariants:

1. **Immutable raw truth:** Raw BLE frames are stored append-only on disk before decoding. Every derived metric is recomputable from raw streams and versioned by `formula_version`.
2. **Single scientific source of truth:** All versioned physiological models live exclusively in Python on the backend (`src/backend/app/analysis/`). Clients never duplicate complex physiological algorithms.
3. **Offline-first mobile resilience:** The iOS client captures BLE telemetry, logs manual workouts, broadcasts standard BLE Heart Rate (`0x180D`), and renders cached metrics indefinitely with zero network connectivity.
4. **Strict hardware safety:** Both the Swift and Python BLE codecs expose only a curated allowlist of safe read/telemetry commands. Firmware-mutating and destructive opcodes are absent by construction.
5. **Bounded-memory self-hosting:** The entire backend stack (FastAPI + TimescaleDB + static Web SPA) runs comfortably inside strict container memory limits (`512 MiB` per container).

---

## 1. End-to-End System Topology

```mermaid
flowchart LR
    subgraph Strap["BLE Wrist Strap (WHOOP 4.0)"]
        GATT["Custom GATT 61080001\n+ Std HR 0x180D"]
    end

    subgraph iOS["iOS Offline-First Client (SwiftUI + GRDB)"]
        R1["Ring 1: StrapLinkCoordinator\n+ WhoopSessionEngine\n(FIFO GATT Queue + Safe-Trim ACK)"]
        DB1[("whoop_local.sqlite\n(SQLite WAL)")]
        R2["Ring 2: OutboxSyncActor\n+ BackgroundSyncCoordinator\n(Gzip Bulk + NWPathMonitor)"]
        R3["Ring 3: MetricsRefreshService\n(Conditional Recompute + GET Cache)"]
        UI["4-Tab SwiftUI Shell\n+ LiveTelemetryStore (120fps)"]
        FR["FlightRecorder\n(Isolated Fail-Silent WAL)"]
    end

    subgraph Server["Self-Hosted Backend (Docker, 512 MiB/container)"]
        Proxy["HTTPS Terminator\n(Tailscale Serve / Reverse Proxy)"]
        API["FastAPI (whoop-api)\nAuth + Anti-CSRF + Static SPA"]
        RAW[("Append-Only Raw Archive\n/data/raw/.../*.bin")]
        TSDB[("TimescaleDB (PostgreSQL 16)\nHypertables + derived_* + flight_events")]
        ENG["Streaming Metrics Engine\n(Pure NumPy, formula_version)\n+ Read-Only Lab Sandbox"]
    end

    subgraph Clients["Desktop & Programmatic Consumers"]
        SPA["Desktop Web SPA\n(React + TypeScript + ECharts)"]
        CLI["Read-Only AI Coach CLI\n& Export Consumers (JSON/CSV/MD)"]
    end

    GATT <-->|"0xAA Framed BLE\n(.withResponse)"| R1
    R1 -->|"Atomic TX:\nraw_outbox + cursor"| DB1
    R1 -.->|"Live HR / Battery"| UI
    DB1 --> R2
    R2 -->|"HTTPS + Bearer\nPOST /v1/ingest/raw-bulk (gzip)"| Proxy
    FR -->|"Fail-Silent\nPOST /v1/ingest/diagnostics"| Proxy
    R3 <-->|"POST /v1/recompute\n+ Parallel GETs"| Proxy
    R3 --> DB1
    DB1 --> UI

    Proxy -->|"127.0.0.1:8770"| API
    API -->|"UUID tmp + os.link"| RAW
    API <--> TSDB
    API <--> ENG
    ENG <-->|"Chunked 10k-row cursors"| TSDB

    SPA <-->|"Same-Origin HTTPS\n(Identity Header / HMAC Cookie)"| Proxy
    CLI -->|"HTTPS + Bearer\nGET /v1/coach/brief & /v1/export/*"| Proxy
```

### Repository Layout Mapping

| Layer | Path | Primary Responsibility |
| :--- | :--- | :--- |
| Safe-Allowlist BLE Codec (Python) | `src/backend/whoop_protocol/` | Wire framing, CRC-8/CRC-32, reassembly, realtime & historical decoders |
| Safe-Allowlist BLE Codec (Swift) | `src/ios/Packages/WhoopProtocol/` | Binary-identical Swift codec and safe `WhoopCommand` allowlist |
| Local Store & Session Engine | `src/ios/Packages/WhoopStore/` | GRDB SQLite WAL store, `WhoopSessionEngine`, `GattCommandQueue`, `FlightRecorder` |
| iOS Application | `src/ios/WhoopApp/` | 3-Ring sync orchestration, CoreBluetooth adapter, CoreMotion pedometer, 4-tab UI |
| Backend API & Metrics Engine | `src/backend/app/` | FastAPI service, immutable archive, TimescaleDB store, streaming metrics, Lab sandbox |
| Desktop Web SPA | `src/web/` | React 19 + Vite + TypeScript + Tailwind + ECharts static bundle served by FastAPI |
| Shared Design Tokens | `design/` | `tokens.json` + deterministic stdlib generator (`generate_tokens.py --check`) |

---

## 2. Safe-Allowlist BLE Protocol Layer (`whoop_protocol` / `WhoopProtocol`)

Both Python (`src/backend/whoop_protocol/`) and Swift (`src/ios/Packages/WhoopProtocol/`) implement the same independent interoperability binary wire codec over the strap's GATT service (`61080001-8d6d-82b8-614a-1c8cb0f8dcc6`).

### Wire Envelope Format

Every packet exchanged over GATT characteristics (`61080002` write, `61080003` command notify, `61080004` event notify, `61080005` data notify) uses the `0xAA` binary envelope:

```text
Byte Offset   Size     Field           Specification
-----------   ------   -------------   --------------------------------------------------
0             1 B      SOF             Start-of-frame marker = 0xAA
1..2          2 B      length          uint16 LE = len(inner) + 4 (min 7, max 4096)
3             1 B      header_crc8     CRC-8/SMBus (poly 0x07, init 0x00) over bytes 1..2
4..L-1        L-4 B    inner           [packet_type, seq, cmd_or_payload...]
L..L+3        4 B      body_crc32      IEEE 802.3 CRC-32 (uint32 LE) over `inner`
```

- **Total frame size:** `length + 4` bytes.
- **Checksums:** CRC-8/SMBus (`poly = 0x07`, `init = 0x00`, non-reflected) validates header length integrity before allocating or waiting for the body; IEEE 802.3 CRC-32 (`reflected poly = 0xEDB88320`) validates payload integrity.
- **Packet types decoded:** `COMMAND` (`35`), `COMMAND_RESPONSE` (`36`), `REALTIME_DATA` (`40`), `HISTORICAL_DATA` (`47`, versions `5, 7, 9, 12, 24`), `EVENT` (`48`), and `METADATA` (`49`: `HISTORY_START=1`, `HISTORY_END=2`, `HISTORY_COMPLETE=3`).

### Fragment Reassembly

BLE notifications fragment large frames across MTU boundaries. The stateful `Reassembler` accumulates incoming byte chunks and:

1. Scans for `0xAA` (discarding leading noise bytes).
2. Waits until 4 header bytes are buffered, then validates `crc8(bytes[1..2]) == byte[3]` and `7 <= length <= 4096`.
3. On a false `0xAA` marker inside noisy/corrupted traffic, advances the buffer by 1 byte and resynchronizes without dropping subsequent valid frames.
4. Emits a complete frame once `length + 4` bytes are buffered; callers verify `body_crc32` via `verify_frame` / `verifyFrame`.

### Strict Safe-Command Allowlist

To prevent accidental device bricking, firmware modification, or data loss, `CommandCode` (Python) and `WhoopCommand` (Swift) expose **only 14 vetted read/telemetry opcodes**:

| Opcode | Name | Purpose |
| :---: | :--- | :--- |
| `3` | `TOGGLE_REALTIME_HR` | Enable/disable live HR + RR notifications |
| `7` | `REPORT_VERSION_INFO` | Read strap firmware versions |
| `10` | `SET_CLOCK` | Set strap RTC (9-byte `<IIB`: `uint32 LE` epoch + `0x00000439` LE + `0x00`) |
| `11` | `GET_CLOCK` | Read strap RTC for drift validation |
| `14` | `TOGGLE_GENERIC_HR_PROFILE` | Toggle standard BLE Heart Rate Service (`0x180D`) broadcast |
| `20` | `ABORT_HISTORICAL_TRANSMITS` | Read-safe abort of an active historical stream (no trim mutation) |
| `22` | `SEND_HISTORICAL_DATA` | Request next historical offload window |
| `23` | `HISTORICAL_DATA_RESULT` | Safe-trim ACK (`[0x01] + endData`) after durable persistence |
| `26` | `GET_BATTERY_LEVEL` | Read explicit battery percentage and voltage |
| `35` | `GET_HELLO_HARVARD` | Initial post-connect bond handshake |
| `63` | `SEND_R10_R11_REALTIME` | Disable high-rate raw debug flood (`[0x00]`) on connect |
| `96` | `ENTER_HIGH_FREQ_SYNC` | Request high-throughput BLE connection interval |
| `97` | `EXIT_HIGH_FREQ_SYNC` | Return to low-power BLE connection interval |
| `98` | `GET_EXTENDED_BATTERY_INFO` | Read extended battery telemetry |

Firmware-mutating and destructive opcodes (DFU, reboot, ship-mode, wipe, force-trim, fuel-gauge reset — e.g., opcodes `25, 29, 31, 32, 36, 37, 38, 45, 49, 50, 51, 52, 99`) are excluded at the type level and explicitly asserted absent in both test suites.

### Cross-Language Binary Parity Tests

`src/backend/tests/test_protocol.py` and `src/ios/Packages/WhoopProtocol/Tests/WhoopProtocolTests/WhoopProtocolTests.swift` enforce byte-for-byte parity across Swift and Python:

- Standard checksum vectors (`"123456789"` -> `crc8 == 0xF4`, `crc32 == 0xCBF43926`).
- Identical synthetic binary frames for `REALTIME_DATA`, `HISTORICAL_DATA` v24 (including 3-axis gravity floats, SpO2 optical channels, `resp_rate_raw`, and observational `raw_spo2_u86`), `METADATA` (`HISTORY_END`), `COMMAND_RESPONSE` (`GET_CLOCK`), and `EVENT` (`BATTERY_LEVEL` with explicit charging bit verification rather than voltage inference).
- Explicit disjointness assertion against the forbidden destructive opcode set.

---

## 3. iOS Offline-First 3-Ring Sync Pipeline

The iOS client decouples BLE link management, HTTP outbox upload, and metrics cache refresh into **three independent rings** communicating strictly through a local SQLite WAL database (`whoop_local.sqlite`, managed via GRDB).

- **Durability & Lock-Screen Compatibility:** SQLite runs with `PRAGMA journal_mode = WAL;` and `PRAGMA synchronous = NORMAL;`. Both the database directory and SQLite/WAL/SHM files are stamped with `FileProtectionType.completeUntilFirstUserAuthentication` so overnight `bluetooth-central`, `BGAppRefreshTask`, and `BGProcessingTask` wakes can safely read and write while the device is locked.
- **No Blocking Pre-Drain:** Ring 1 writes directly to SQLite and never waits on network I/O; Ring 2 drains SQLite whenever the backend is reachable; Ring 3 recomputes and refreshes cached views only after meaningful mutations.

### Ring 1 — Strap Link & Durable Capture (`StrapLinkCoordinator` + `WhoopSessionEngine`)

Ring 1 owns the CoreBluetooth link (`WhoopBLEManager`) and deterministic protocol state machine (`WhoopSessionEngine`):

- **Strict FIFO `.withResponse` GATT Queue (`GattCommandQueue`):** Every command written to `cmdWriteChar` (`61080002`) is serialized through a strict single-write-in-flight FIFO queue using `.withResponse` exclusively (zero `.withoutResponse` bypasses). A `4.5s` per-write safety timeout guarantees that a lost CoreBluetooth `didWriteValueFor` callback advances the FIFO and logs a warning rather than deadlocking the BLE session.
- **Single-Shot Post-Bond Handshake:** On bonding, `WhoopSessionEngine.onBonded()` executes once per connection: `exitHighFreqSync (97)`, disable `R10/R11` raw debug flood (`63`), read firmware (`7`), read battery (`26`), read clock (`11`), and enable live HR (`3`).
- **RTC Clock Validation Guard:** Before any historical backfill is permitted, `GET_CLOCK (11)` is checked against wall-clock time (`clockDriftThresholdSeconds = 10s`). If the strap RTC is outside the valid epoch range (`2020–2100`) or drifted beyond `10s`, the engine sends the 9-byte `SET_CLOCK (10)` payload, waits for `COMMAND_RESPONSE(cmd=10)` (with a `250ms` settle delay and a `2.0s` timeout fallback), and then re-reads `GET_CLOCK (11)`. Backfill stays hard-blocked only for corrupted/reset epochs outside `2020–2100` or residual drift `> 300s`; small residual drifts (`<= 300s`) on a valid epoch log a `ble_clock_residual_drift` warning and allow backfill to proceed.
- **Strict Burst Integrity & Atomic Safe-Trim ACK:**
  1. During an open burst (`HISTORY_START` -> `HISTORICAL_DATA` frames -> `HISTORY_END`), any CRC failure on the data channel sets `chunkCorrupted = true`, poisoning the burst so ACK is withheld.
  2. When `HISTORY_END` arrives on an intact burst, `WhoopStore.enqueueRawBatchAndSaveCursor` persists both the `raw_outbox` row and the updated `backfill_cursors` watermark in **one atomic SQLite transaction**.
  3. **Only after SQLite commits** does Ring 1 enqueue `HISTORICAL_DATA_RESULT (23)` with `[0x01] + endData` (`.withResponse`) so the strap can safely reclaim flash pages.
  4. Valid intact empty bursts (`HISTORY_START` -> `HISTORY_END` with zero data frames and zero CRC errors) advance `backfill_cursors` and send `cmd 23` without inserting empty rows into `raw_outbox`. Battery/control packets (`ctrl-*`) are never written to `raw_outbox`.
  5. Disconnecting mid-burst discards uncommitted in-RAM frames while leaving the last committed trim cursor intact.
- **Wrap-Safe Content-Addressed `batchId`:** The strap's internal historical trim counter wraps around at 17 bits. To prevent batch ID collisions across wrap boundaries, `WhoopSessionEngine.makeHistoricalBatchId` constructs:
  ```text
  hist-<deviceId>-<endDataHex16>-<sha256_8>
  ```
  where `<endDataHex16>` encodes all 8 bytes of `HISTORY_END`'s `endData` (`trim_page` + `wrap_count`) and `<sha256_8>` is the first 8 hex characters of SHA-256 over the length-prefixed (`uint32 LE`) frame sequence. Duplicate deliveries are idempotently ignored before inserting into `raw_outbox`.
- **Two-Threshold Watchdog & Read-Safe `cmd 20` Recovery:** `StrapLinkCoordinator` monitors active backfill windows with conservative thresholds (`7.0s` startup pre-first-signal, `13.5s` inter-chunk inactivity, `1.0s` poll). If a window stalls, Ring 1 performs at most **one automatic read-safe recovery** per sync cycle by issuing `ABORT_HISTORICAL_TRANSMITS (20)` (which stops transmission without mutating trim cursors), settling for `300ms`, and retrying `cmd 22`. Users can also trigger an explicit manual `forceAbortFirst` recovery from diagnostics.
- **Multi-Window Catch-Up Loop (`BackfillWindowLoopPolicy`):** Because a single `cmd 22` window transfers a bounded slice of strap history, Ring 1 loops automatically only when **all five invariants** hold:
  1. The previous window closed cleanly via `HISTORY_COMPLETE (meta 3)`.
  2. At least one valid `HISTORICAL_DATA` (type `47`) frame was committed (`histFrameCount > 0`).
  3. The window's `maxSampleTs` is plausible (`> 1_700_000_000` and `<= now + 300s`) and strictly greater than the previous window's `maxSampleTs`.
  4. Remaining lag exceeds `90s` (`now - maxSampleTs > 90s`).
  5. Completed windows remain below the hard safety cap (`36` windows).

### Ring 2 — Single-Owner Outbox Upload (`OutboxSyncActor` + `BackgroundSyncCoordinator`)

Ring 2 drains local outboxes (`raw_outbox`, `manual_workouts`, `deleted_workouts` tombstones, and 15-minute aligned CoreMotion `pedometer_outbox` buckets) to the backend:

- **Single-Owner Serialization (`OutboxOwnershipCoordinator`):** A Swift actor with a FIFO waiter queue guarantees that foreground and background drains never race on the same outbox rows. When a foreground drain starts, `BackgroundSyncCoordinator.beginForegroundSync()` immediately cancels/yields any active background `URLSession` upload tasks.
- **Foreground Fast-Gate (`<2.0s`) vs. Background Bypass:** `NetworkReachabilityGate` wraps `NWPathMonitor` with a 0 ms lock-protected `currentPath` snapshot and a `GET /health` micro-probe (`2.0s` request timeout, `5.0s` TTL cache invalidated on every path change). In **foreground** mode, unreachable networks short-circuit cleanly in `<2.0s` so the UI immediately reflects "saved offline on phone" instead of hanging. In **background** mode, `OutboxOwnershipCoordinator.evaluateFastGate` skips the fast-gate so slow VPN/tunnel wakes from iOS standby are never prematurely aborted.
- **Automatic Flush on Connectivity Recovery:** `NetworkReachabilityGate` debounces `NWPathMonitor` transitions (`2.0s`) and triggers an outbox drain automatically when connectivity or a VPN tunnel becomes satisfied while outbox rows are pending.
- **Gzip Bulk Upload & Per-Batch Poison-Pill Quarantine:** `SyncEngine` compresses chunks of up to `30` raw batches into a gzipped JSON request (`POST /v1/ingest/raw-bulk`). `RawBulkResultClassifier` evaluates each per-batch server result independently:
  - `ok` / `duplicate` -> marked `syncedAt` in SQLite.
  - `transient_error` (or transport/401/429/5xx envelope failure) -> left pending in queue for automatic retry.
  - Permanent `error` (schema validation failure, immutable SHA-256 `409 Conflict`, corrupt local base64) -> quarantined per-batch (`failedAt`, `lastError`) so one poison pill can never block subsequent valid batches.
- **Free-Signing Background Tasks & Paginated Background Uploads:**
  - `BGAppRefreshTask` (`<bundleId>.refresh`) and `BGProcessingTask` (`<bundleId>.sync`) coordinate scheduled strap pulls and outbox drains under a single-shot `BGTaskCompletionGuard`.
  - Background uploads write gzipped 30-batch payloads to `Caches/WhoopBgUploads/` and dispatch via `URLSessionConfiguration.background` (`waitsForConnectivity = true`, `timeoutIntervalForResource = 3600s`) so transfers survive transient VPN switches.
  - `BackgroundOutboxPager` chains up to `50` consecutive pages on `2xx` completions, halts immediately on the first transport/HTTP error or foreground handoff, and deletes temp files on completion, error, expiration, and app launch (zero orphan files).

### Ring 3 — Conditional Recompute & UI Cache Refresh (`MetricsRefreshService`)

Ring 3 synchronizes server-computed physiological metrics back into SQLite for offline viewing:

- **Conditional Recompute:** `POST /v1/recompute` is invoked **only** when Ring 2 actually uploaded historical `hist-*` batches, created/edited/deleted manual workouts, or upserted positive pedometer step buckets. Idle refreshes skip recomputation entirely.
- **Parallel GET Cache Pull:** After optional recomputation, Ring 3 fetches daily metrics (`/v1/metrics/daily`), user profile (`/v1/profile`), workouts (`/v1/workouts`), device summary (`/v1/devices`, providing the honest wrist-data timestamp from `MAX(hr_samples.ts)`), and incrementally caches the latest 7 nights of 30-second sleep details (`cached_sleep_details`).
- **120fps UI Decoupling (`LiveTelemetryStore`):** High-frequency 0.5–1 Hz BLE updates (live HR, RR intervals, battery ticks, GATT queue depth, sync progress phases) publish exclusively to `LiveTelemetryStore`. Leaf components (such as `DeviceStatusPill`) observe `LiveTelemetryStore` directly, while the 4-tab shell (`Today · Sleep · Health · Workouts`) observes `WhoopBLEManager` for daily cached metrics—preventing full view-tree invalidation during live telemetry bursts.

---

## 4. `FlightRecorder` Black-Box Observability

Troubleshooting field BLE stalls, background wake expirations, and tunnel handoffs requires structured telemetry without ever risking data loss or leaking biometric values.

- **Isolated Second SQLite WAL Database:** `FlightRecorder` (a Swift `actor`) writes to a dedicated database (`whoop_flight_recorder.sqlite`) completely separate from `whoop_local.sqlite`, also configured with WAL mode and `completeUntilFirstUserAuthentication`.
- **Strictly Fail-Silent Contract:** If disk initialization fails, `FlightRecorder` silently degrades to an ephemeral in-memory database. Recording, flushing, and network uploading never throw or block Ring 1, Ring 2, or Ring 3.
- **Privacy-Safe State Snapshots:** Each `FlightEventRecord` (`ring`: `ble | outbox | metrics | lifecycle`, `level`: `debug | info | warn | error`) attaches a compact `FlightStateSnapshot` containing **zero raw biometric data**—only operational metadata (`bleState`, `clockOk`, `trimPage`, `wrapCount`, `wristLagSec`, `gattQueueDepth`, `outboxPending`, `outboxFailed`, `appState`, `bgTimeRemainingSec`, `netPath`, probe latency).
- **Buffered Persistence & Immediate Error Flush:** Routine events buffer in RAM and flush to SQLite every `5.0s` or `25` events; `warn` and `error` events flush immediately. Local storage is bounded to `5,000` rows / `14` days.
- **Server-Side Ingestion & Bounded Retention:** Ring 2 periodically uploads unsynced events (`limit = 200`, gzip-supported) via `POST /v1/ingest/diagnostics` into the TimescaleDB/PostgreSQL `client_flight_events` table (`004_client_flight_events.sql`), deduplicated by `UNIQUE (device_id, session_id, client_event_id)` and pruned automatically to a **30-day bounded retention window**.

---

## 5. Backend Storage, Bounded-Memory Streaming & Lab Sandbox

### Immutable Append-Only Raw Archive (`archive.py`)

Before any frame touches PostgreSQL, `write_raw_batch` packs the batch into a deterministic length-prefixed binary container (`[u32 LE len][frame]...`) at:

```text
<WHOOP_RAW_ROOT>/<device_id>/<YYYY-MM-DD>/<batch_id>.bin
```

Atomic write protocol:
1. Write full bytes to a unique UUID temporary file (`<batch_id>.bin.<uuid>.tmp`) in the target directory, `flush()`, and `os.fsync()`.
2. Create the final file via `os.link(tmp_path, full_path)` (atomic create-if-absent, never overwrites an existing `.bin`) and unlink the temp file in `finally`.
3. On `FileExistsError`: compute SHA-256 of the existing `.bin`. If identical, return `already_existed=True` (idempotent retry); if different, raise `ValueError` -> HTTP `409 Conflict` (immutability violation guard).

### TimescaleDB Schema & Versioned Derived Tables

Schema migrations (`src/backend/migrations/001`–`004`) run automatically on startup and separate immutable/idempotent inputs from recomputable outputs:

| Category | Tables | Keying / Properties |
| :--- | :--- | :--- |
| Device & Raw Index | `devices`, `raw_batches` | `batch_id` PK, SHA-256, byte size, relative archive path, `tz_offset_min` |
| Raw Stream Hypertables | `hr_samples`, `rr_intervals`, `spo2_samples`, `skin_temp_samples`, `resp_samples`, `gravity_samples`, `battery_samples`, `device_events`, `ios_pedometer_buckets` | TimescaleDB hypertables partitioned on timestamp; idempotent composite PKs (`ON CONFLICT DO NOTHING` / upsert) |
| User Context | `user_profile_history`, `manual_workouts` | Temporal profile snapshots (`effective_from`, `sleep_target_min`, `hrmax_override`); workouts with `srpe`, `recovery_protocol`, `active_duration_s`, `tags` |
| Versioned Derived Outputs | `derived_sleep_sessions`, `derived_daily_metrics`, `derived_workout_metrics`, `derived_baselines` | All composite PKs include `formula_version` (currently `v1.1.0-rc1`); zero-leakage EWMA + MAD baselines stored per day |
| Client Diagnostics | `client_flight_events` | Idempotent `(device_id, session_id, client_event_id)`, 30-day retention |

### Bounded-Memory Streaming Recompute (`mem_limit: 512m`)

Multi-week physiological recomputation (requiring up to 65 days of baseline warmup) would easily OOM a `512 MiB` container if raw 1 Hz streams were materialized as Python dicts/dataclasses (~163 MiB/day). OpenStrap eliminates this bottleneck with three architectural choices:

1. **Chunked Cursor Streaming (`_PostgresRawChunkLoader`):** Queries TimescaleDB in bounded `10,000`-row `fetchmany` cursor batches over narrow sliding time windows rather than loading an entire multi-month range at once.
2. **Compact Typed NumPy Buffers (`CompactRawChunk` / `DenseHRStream`):** Converts raw rows directly into dense typed arrays (`int64` timestamps, `float32` HR/gravity, `int32` RR/skin-temp, `int16` RR seq/SpO2), shrinking per-day memory footprint from ~163 MiB/day to **~4 MiB/day**.
3. **Zero Heavy Runtime Dependencies:** Production runtime dependencies (`src/backend/pyproject.toml`) are strictly `fastapi`, `uvicorn`, `psycopg`, `psycopg-pool`, `pydantic`, and `numpy`—with **zero `scipy`, `pandas`, or `neurokit2` at runtime** (`neurokit2` is isolated to the `dev` dependency group for offline test validation).
4. **Database, Backups & Concurrency Guardrails:** Both `whoop-api` and `whoop-db` enforce `mem_limit: 512m` (with `whoop-db` tuned to `shared_buffers=128MB`, `work_mem=4MB`, `maintenance_work_mem=64MB`, `max_connections=30`, and `com.centurylinklabs.watchtower.enable="false"`). Recomputes are serialized per `device_id` via paired `asyncio.Lock` + `threading.Lock`, while raw ingest schedules an `8.0s` debounced background recompute that is automatically cancelled whenever an explicit `POST /v1/recompute` arrives. Scheduled local dumps and raw archive mirroring are supported via [`src/backend/scripts/backup.sh`](../src/backend/scripts/backup.sh).

### Read-Only In-Memory Lab Sandbox (`POST /v1/lab/simulate`)

The Laboratory endpoint (`src/backend/app/lab.py`) enables safe A/B experimentation with physiological algorithm parameters (e.g., EWMA half-life, winsorization sigma, TRIMP `t_ref`, sRPE scaling `c`, recovery weights, HDCZA sleep thresholds) directly from the Desktop Web SPA:

- Opens a single read-only streaming snapshot (`store.open_recompute_stream`) with a `60`-day baseline warmup (`LAB_WARMUP_DAYS = 60`).
- Runs `recompute_streamed_multi` in-memory over both production defaults and candidate overrides simultaneously in a single pass through the chunked raw streams.
- Enforces a strict **`90`-day window cap** (`LAB_MAX_WINDOW_DAYS = 90`) and weight-sum validation (`|w_hrv + w_rhr + w_sleep - 1.0| <= 1e-4`).
- Performs **zero database writes**, guaranteeing production `derived_*` tables can never be contaminated by experimental runs.

---

## 6. Security, Defense-in-Depth Auth & Safe Exports

OpenStrap assumes private self-hosted deployment over HTTPS (e.g., Tailscale Serve or a TLS reverse proxy) while enforcing application-layer authentication even inside a trusted network.

### Network & Container Hardening

- **No Direct LAN/Public Exposure:** `whoop-db` has zero host-published ports (reachable only over the `whoop-internal` Docker bridge). `whoop-api` binds strictly to `127.0.0.1:${WHOOP_API_PORT:-8770}`.
- **HTTPS-Only Transport:** Fronting `127.0.0.1:8770` with Tailscale Serve or a TLS reverse proxy satisfies iOS App Transport Security (ATS) with zero insecure `NSAllowsArbitraryLoads` exceptions.
- **Same-Origin Static SPA Serving:** The compiled React bundle (`web_dist`) is mounted read-only (`/app/web_dist:ro`) into `whoop-api`, eliminating CORS surfaces and extra frontend containers. Unknown `/v1/*` routes are hard-guarded to always return JSON `404` (never falling back to `index.html`), and static file resolution rejects path-traversal and absolute-path injection.

### Three-Tier Authentication (`src/backend/app/auth.py`)

`verify_api_auth` evaluates credentials in deterministic priority order:

| Priority | Mechanism | Intended Client | CSRF Check? |
| :---: | :--- | :--- | :---: |
| 1 | `Authorization: Bearer <WHOOP_API_TOKEN>` (`hmac.compare_digest`) | iOS app, Read-Only AI Coach CLI, automation scripts | Exempt |
| 2 | `Tailscale-User-Login` header matched against explicit `WHOOP_ALLOWED_TAILSCALE_USER` allowlist (opt-in via `WHOOP_ALLOW_TAILSCALE_USER_HEADER=true`) | Desktop Web SPA over Tailscale Serve | Enforced |
| 3 | Stateless HMAC-SHA256 signed cookie (`whoop_session`, `HttpOnly; Secure; SameSite=Strict`, TTL 7 days) issued by `POST /v1/auth/session` | Desktop Web SPA (local dev or non-Tailscale HTTPS proxy) | Enforced |

- **Zero Secrets in Frontend JS:** The Bearer token is never bundled into `src/web/` assets or persisted in `localStorage`. The cookie signing key is domain-separated (`HMAC-SHA256(WHOOP_API_TOKEN, "whoop-session-v1")`) so the raw API token is never placed in cookie bytes.

### Selective Browser Anti-CSRF

- All mutating HTTP methods (`POST`, `PUT`, `PATCH`, `DELETE`) authenticated via browser mechanisms (identity header or HMAC cookie) must present `Sec-Fetch-Site: same-origin`; otherwise FastAPI rejects the request with `403 Forbidden`.
- Bearer-authenticated requests (iOS client, CLI, scripts) remain completely exempt from `Sec-Fetch-Site`.
- `POST /v1/auth/session` additionally calls `reject_cross_site_if_present`, rejecting any browser request carrying `Sec-Fetch-Site: cross-site`.

### Safe Data Exports & AI Coach Brief (`src/backend/app/export.py`)

- **CSV Formula-Injection Neutralization:** `neutralize_csv_text` and `neutralize_csv_tags` inspect every free-text CSV cell (notes, workout categories, tags) and prefix a leading single quote (`'`) whenever the raw or whitespace-trimmed value starts with `=`, `+`, `-`, `@`, `\t`, or `\r`. Numeric columns (`_csv_num`) are never prefixed so spreadsheet math remains intact.
- **Attachment Filename Sanitization:** `Content-Disposition` filenames are stripped strictly to `[A-Za-z0-9._-]` with `..` sequences neutralized.
- **Signal Hygiene for AI Coaching:** `GET /v1/coach/brief` (`json` or compact `markdown`) strips 1 Hz arrays for token efficiency and deliberately excludes observational unvalidated SpO2 fields (`COACH_BRIEF_UNITS`) so unvalidated readings never reach coaching workflows.
- **Gzip Zip-Bomb Protection:** Both `/v1/ingest/raw-bulk` and `/v1/ingest/diagnostics` decompress gzip bodies incrementally in `64 KiB` chunks and abort with HTTP `413` if decompressed size exceeds `10 MiB`.
