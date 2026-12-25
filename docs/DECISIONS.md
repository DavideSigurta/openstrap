# Architecture Decision Records (ADR)

This document records the core architectural decisions behind **OpenStrap**, capturing the engineering context, chosen design, and resulting trade-offs.

---

## ADR-001: Immutable Append-Only Raw Storage + TimescaleDB Hypertables in 512 MiB

- **Status:** Accepted
- **Context:** Self-hosted biometrics deployments often run on memory-constrained Linux servers or single-board hosts alongside other personal services. Physiological algorithms evolve over time (sleep staging, HRV artifact rejection, hybrid training load), so losing raw BLE packets or overwriting previous calculations makes historical validation impossible. At the same time, loading multi-month 1 Hz telemetry into naive Python objects can exceed several gigabytes of RAM and trigger host-level OOM kills.
- **Decision:**
  - Persist raw BLE frame batches **append-only and immutably** on disk (`<raw_root>/<device_id>/<YYYY-MM-DD>/<batch_id>.bin`) using unique UUID temp files, `fsync`, and atomic `os.link` (create-if-absent with SHA-256 collision detection).
  - Store decoded time-series streams in **TimescaleDB (PostgreSQL 16)** hypertables with idempotent composite primary keys, and isolate all computed outputs in `derived_*` tables keyed by `formula_version`.
  - Stream raw windows during recomputation via `_PostgresRawChunkLoader` (`10,000`-row cursor fetches) into compact typed NumPy buffers (`CompactRawChunk` / `DenseHRStream`, reducing memory from ~163 MiB/day to ~4 MiB/day), with zero runtime dependency on `pandas` or `neurokit2`.
  - Enforce explicit container guardrails in `docker-compose.yml`: `mem_limit: 512m` on both `whoop-db` and `whoop-api`, tuned PostgreSQL memory flags (`shared_buffers=128MB`, `work_mem=4MB`, `max_connections=30`), `com.centurylinklabs.watchtower.enable="false"`, internal-only DB networking, and `127.0.0.1` API binding.
- **Consequences:**
  - Any historical period can be deterministically recomputed under a new `formula_version` directly from immutable raw data.
  - The full backend stack runs reliably inside `1 GiB` combined RAM without risking neighboring host services.
  - Disk usage grows monotonically with raw `.bin` files, though binary BLE frames are compact and trivially backed up incrementally.

---

## ADR-002: Single Source of Truth for Scientific Metrics (Backend Python Only) vs. Offline-Capable iOS Client

- **Status:** Accepted
- **Context:** Duplicating physiological algorithms (RR artifact filtering, EWMA + MAD baselines, HDCZA sleep detection, Edwards TRIMP, hybrid sRPE load, respiratory rate estimation) across both Swift (iOS) and Python (backend) inevitably causes numerical drift and doubles maintenance effort. Conversely, the iPhone regularly operates without VPN or server connectivity—during travel, workouts, or offline stretches—and must remain immediately usable.
- **Decision:**
  - **Backend Python as sole scientific engine:** All versioned physiological formulas (`formula_version`) execute exclusively in `src/backend/app/analysis/`.
  - **Fully usable offline iOS client:** The iOS app relies on local SQLite (GRDB) for raw BLE capture, backfill watermark tracking, viewing cached daily metrics and 7-day sleep details, toggling standard BLE **HR Broadcast (`0x180D`)**, and running **Manual Workouts** (live timer, live BLE HR, basic configurable-`HRmax` heart-rate zones, and offline post-workout logging of sRPE/tags/notes/recovery protocol into local outboxes).
- **Consequences:**
  - Zero algorithmic drift between iOS, Desktop Web SPA, and AI Coach exports—every surface renders the exact same server-computed metrics for a given `formula_version`.
  - Newly captured raw sleep or workout sessions show final versioned recovery/strain scores only after the iPhone reconnects to the backend and completes an outbox flush + recompute.

---

## ADR-003: Defense-in-Depth Auth (Bearer + Identity Header + HMAC Cookie) & Selective Browser Anti-CSRF

- **Status:** Accepted
- **Context:** iOS App Transport Security (ATS) requires HTTPS for network requests unless insecure exceptions are added to `Info.plist`. Even when deployed behind a private VPN mesh (such as Tailscale Serve) or a TLS reverse proxy, trusting network perimeter alone provides weak defense in depth. At the same time, embedding a static Bearer token inside a browser JavaScript bundle exposes credentials to XSS and browser history/cache inspection, while blindly requiring browser-only CSRF headers would break mobile and CLI clients.
- **Decision:**
  - Deploy strictly behind HTTPS (Tailscale Serve or TLS reverse proxy forwarding to `127.0.0.1:8770`) with no insecure ATS exceptions on iOS.
  - Implement a three-tier authentication dependency (`verify_api_auth`):
    1. **Static Bearer token** (`Authorization: Bearer`, constant-time comparison) for the iOS client, Read-Only AI Coach CLI, and programmatic scripts.
    2. **Optional reverse-proxy identity header** (`Tailscale-User-Login` verified against an explicit single-user allowlist `WHOOP_ALLOWED_TAILSCALE_USER`) as the primary zero-secret browser login path.
    3. **Stateless HMAC-SHA256 signed session cookie** (`HttpOnly; Secure; SameSite=Strict`, key derived via domain-separated HMAC from `WHOOP_API_TOKEN`) exchanged via `POST /v1/auth/session` as a browser fallback for local development or non-Tailscale reverse proxies.
  - Enforce **selective browser anti-CSRF**: require `Sec-Fetch-Site: same-origin` on mutating requests (`POST`, `PUT`, `PATCH`, `DELETE`) **only** when authenticated via browser mechanisms (identity header or HMAC cookie), keeping Bearer-authenticated mobile and CLI clients exempt.
- **Consequences:**
  - Zero credentials exist in the compiled frontend JavaScript bundle or browser `localStorage`.
  - Browser sessions are protected against cross-site request forgery without introducing brittle custom CSRF token handshakes or breaking native/CLI traffic.
  - Operators opting into header-based auth must ensure the reverse proxy strips and overwrites `Tailscale-User-Login` from untrusted callers.

---

## ADR-004: Single-Target Zero-Cost iOS Distribution (Free Personal Team + SideStore Compatibility)

- **Status:** Accepted
- **Context:** OpenStrap is designed to be self-hostable at zero recurring cost—no paid Apple Developer Program membership ($99/year). Free Apple Personal Team signing enforces strict constraints: a maximum of 3 active sideloaded apps per device, 7-day provisioning expiry (automated via SideStore's local loopback VPN refresh), and no paid entitlements (HealthKit, CloudKit, App Groups for extensions, or APNs Push Notifications).
- **Decision:**
  - Keep the iOS project (`src/ios/project.yml`) as a **single pure application target** with zero app extensions (no Home Screen widgets or Watch companions) and zero paid capabilities.
  - Use standard free-signing background primitives (`bluetooth-central`, `BGAppRefreshTask`, `BGProcessingTask`, and `URLSessionConfiguration.background` with `waitsForConnectivity = true` and a 1-hour resource timeout) so scheduled syncs survive periodic SideStore VPN refreshes without dropping queued batches.
  - Collect daily step data via CoreMotion (`CMPedometer`, which requires no paid entitlement) and fuse it on the backend instead of relying on HealthKit.
- **Consequences:**
  - Anyone with a Mac or SideStore setup can build, sign, and run OpenStrap on their own iPhone at zero cost.
  - Background uploads remain resilient across brief VPN interface switches (e.g., SideStore's automated 7-day re-signing window).
  - Native Apple Health two-way sync and lock-screen widgets remain out of scope for the free-signing target (though read-only exports and iOS Shortcuts can bridge external workflows).

---

## ADR-005: Static React SPA Served by FastAPI (Same-Origin, Zero Extra Containers) & In-Memory Lab Sandbox

- **Status:** Accepted
- **Context:** Multi-week trend exploration (`7d/30d/90d`), retroactive workout editing, structured AI Coach exports, and physiological A/B parameter tuning are far better suited to a desktop browser interface than a phone screen. However, adding a separate Node/Nginx container would consume extra memory, complicate deployment, and require cross-origin (CORS) configuration. Furthermore, allowing interactive formula experiments risks polluting production `derived_*` tables or spiking RAM on large date ranges.
- **Decision:**
  - Build the Desktop Web SPA in **React 19 + Vite + TypeScript + Tailwind CSS + ECharts**, compile it to static assets (`web_dist`), and mount it read-only (`/app/web_dist:ro`) into the existing `whoop-api` container. FastAPI serves static assets with immutable caching under `/assets/*` while hard-guarding `/v1/*` to always return JSON `404` on unknown routes.
  - Maintain cross-platform visual consistency via a single token source (`design/tokens.json`) and zero-dependency generator (`design/generate_tokens.py --check`) emitting both Web CSS custom properties (`tokens.css`) and SwiftUI tokens (`DesignTokens.generated.swift`).
  - Implement the Laboratory sandbox (`POST /v1/lab/simulate`) strictly **read-only in memory** over the streaming chunk loader (`recompute_streamed_multi`), enforcing a `60`-day baseline warmup, a hard `90`-day simulation window cap, and zero database writes.
- **Consequences:**
  - Zero extra containers, negligible RAM overhead (`~0–5 MiB`), and a strictly same-origin security model with no CORS exposure.
  - Users can safely compare candidate physiological parameters side-by-side against production defaults without risking database mutations or exceeding the `512 MiB` memory ceiling.
  - Deploying frontend updates only requires refreshing the mounted `web_dist` directory without rebuilding the backend image.

---

## ADR-006: Decoupled 3-Ring Sync Pipeline, Wrap-Safe Content-Addressed Batching & Fail-Silent `FlightRecorder`

- **Status:** Accepted
- **Context:** Early coupled sync designs (blocking network pre-drains during active BLE offload) suffered from fragile disconnect handling, head-of-line blocking when the server was unreachable, and slow UI stalls. Real-world operation also exposed three subtle edge cases: (1) the strap's 17-bit historical trim counter wraps around over multi-week usage, causing naive trim-based batch IDs to collide with immutable archive files; (2) writing battery/control frames (`ctrl-*`) into `raw_outbox` created unnecessary upload churn; and (3) diagnosing overnight BLE stalls or background wake expirations required field telemetry without risking primary database locks.
- **Decision:**
  - **Decouple sync into 3 SQLite-mediated rings:**
    - *Ring 1 (`StrapLinkCoordinator` + `WhoopSessionEngine`):* Strict FIFO `.withResponse` GATT queue (`4.5s` safety timeout), RTC validation guard before backfill, atomic SQLite transaction (`raw_outbox` + `backfill_cursors`) prior to `cmd 23` ACK, read-safe `cmd 20` recovery, and bounded multi-window `cmd 22` catch-up (`BackfillWindowLoopPolicy`).
    - *Ring 2 (`OutboxSyncActor` + `BackgroundSyncCoordinator`):* Single-owner foreground/background serializer (`OutboxOwnershipCoordinator`), `<2.0s` foreground reachability fast-gate (bypassed in background), `NWPathMonitor` debounced auto-flush, gzipped `raw-bulk` uploads with per-batch poison-pill quarantine (`RawBulkResultClassifier`), and paginated `URLSession.background` transfers (`BackgroundOutboxPager`).
    - *Ring 3 (`MetricsRefreshService`):* Conditional `/v1/recompute` (skipped when nothing mutated) + parallel GET cache pulls, with high-frequency BLE ticks isolated in `LiveTelemetryStore` for smooth 120fps rendering across the 4-tab shell (`Today · Sleep · Health · Workouts`).
  - **Wrap-safe content-addressed `batchId`:** Identify historical batches as `hist-<deviceId>-<endDataHex16>-<sha256_8>` (full 8-byte `endData` including `wrap_count` + 8-char canonical SHA-256 of the frame sequence), and stop enqueuing `ctrl-*` battery packets to `raw_outbox`.
  - **Fail-silent `FlightRecorder`:** Persist privacy-safe operational diagnostics (zero raw biometric samples) in a separate SQLite WAL database (`whoop_flight_recorder.sqlite`) that degrades silently to in-memory on failure and uploads opportunistically to `POST /v1/ingest/diagnostics` (`client_flight_events`, 30-day bounded retention).
- **Consequences:**
  - Foreground syncs remain fast and predictable while offline captures never fail or stall when the backend is unreachable.
  - Historical batch ingestion stays strictly idempotent and collision-free across 17-bit strap counter wraps.
  - Field diagnostics are queryable server-side in read-only fashion without ever risking contention or corruption in the primary `whoop_local.sqlite` pipeline.
