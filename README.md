# OpenStrap

**Local-first physiological signal processing & wearable telemetry platform — from 1 Hz BLE frames to 4-state Viterbi HMM sleep staging, Lomb-Scargle EDR, and Kubios-parity HRV inside a 512 MiB container.**

[![CI](https://github.com/DavideSigurta/openstrap/actions/workflows/ci.yml/badge.svg)](https://github.com/DavideSigurta/openstrap/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](src/backend/pyproject.toml)
[![Swift 5.9](https://img.shields.io/badge/Swift-5.9-F05138?logo=swift&logoColor=white)](src/ios/project.yml)
[![React 19 + TS](https://img.shields.io/badge/Web-React_19_+_TS-61DAFB?logo=react&logoColor=black)](src/web/package.json)
[![TimescaleDB](https://img.shields.io/badge/DB-TimescaleDB_PG16-FDB515?logo=postgresql&logoColor=black)](docker-compose.yml)

OpenStrap is an end-to-end, self-hosted biometrics stack compatible with **WHOOP 4.0 BLE hardware** (zero cloud subscriptions, zero paid Apple Developer Program). Raw sensor frames are archived immutably on disk, decoded into TimescaleDB hypertables, and processed by a versioned (`formula_version`) pure-NumPy scientific engine served to a bilingual (**EN / IT**) React Web App, a native SwiftUI iOS client, and a read-only AI Coach CLI.

![OpenStrap Today Dashboard and 24h Intraday Heart Rate](docs/assets/dashboard-today.png)

---

## Key Engineering Highlights

- **Pure-NumPy Scientific Signal Processing:** 4-state **Viterbi HMM** sleep staging (van Hees z-angle / HDCZA + autonomic features), **Lomb-Scargle** nocturnal respiratory rate (EDR), **Lipponen & Tarvainen (2019)** Kubios-parity HRV cleaning, zero-leakage **EWMA ± MAD** baselines, and **CoreMotion + wrist-strap** hybrid step fusion — zero runtime dependency on `scipy`, `pandas`, `matplotlib`, or `neurokit2`.
- **Bounded-Memory Streaming (`512 MiB` Cap):** Chunked Postgres cursor streaming keeps the FastAPI + Web SPA container inside an explicit `mem_limit: 512m` budget.
- **Immutable Raw Archive + Versioned Recomputation:** Append-only binary `.bin` batches (atomic `os.link` writes) + idempotent TimescaleDB hypertables + `formula_version`-keyed derived tables and an **in-memory read-only A/B Lab** (`≤ 90 days`, zero DB writes).
- **Offline-First iOS 3-Ring Sync + `FlightRecorder`:** CoreBluetooth collection, SQLite WAL outbox (`GRDB.swift`), wrap-safe content-addressed batching against 17-bit counter rollover, gzip bulk upload with poison-pill quarantine, and an isolated fail-silent diagnostic black-box SQLite store.
- **Independent Safe-Allowlist BLE Codec:** Minimal, safe-command-only wire codec (`0xAA` framing, CRC-8/SMBus + IEEE CRC-32) implemented in both Python and Swift with binary parity tests and zero destructive/firmware-mutating opcodes.
- **Verified Quality:** Automated backend (`pytest`) and Swift package (`WhoopProtocol` + `WhoopStore`) test suites, TypeScript/Vite CI verification, deterministic cross-platform design token parity (`design/generate_tokens.py --check`), and an unsigned arm64 iOS packaging script for SideStore.

---

## Visual Tour *(100% Synthetic Demo Data)*

| Sleep Hypnogram (30 s Viterbi HMM + Nocturnal HR) | Read-Only A/B Parameter Lab |
| :---: | :---: |
| ![OpenStrap Sleep Hypnogram](docs/assets/sleep-hypnogram.png) | ![OpenStrap Lab A/B Simulation](docs/assets/lab-simulation.png) |

| 1 Hz Workout Heart Rate & +180 s Post-Workout HRR Curve |
| :---: |
| ![OpenStrap Workout HR and HRR Detail](docs/assets/workout-hrr.png) |

---

## Algorithms & Signal Processing

All physiological formulas live exclusively in [`src/backend/app/analysis/`](src/backend/app/analysis/__init__.py) as a single versioned source of truth (`formula_version = v1.1.0-rc1`). Full equations, citations, and QC guardrails are documented in **[`docs/ALGORITHMS.md`](docs/ALGORITHMS.md)**.

| Metric | Method | Key Reference | QC / Safety Guardrail |
| :--- | :--- | :--- | :--- |
| **HRV (`ln(RMSSD)`)** | Strictly contiguous RR segmentation + pure-NumPy Lipponen & Tarvainen artifact correction + nocturnal median over 5-min windows | Lipponen & Tarvainen (2019); Plews et al. (2013) | Breaks segments on HR-present/RR-absent seconds & timing drift `> 300 ms`; tracks `rr_coverage_pct` |
| **Sleep Staging (4-Class)** | van Hees 5 s wrist z-angle + adaptive noon-to-noon HDCZA + multi-modal features + **4-state Viterbi HMM** + quiet-wakefulness `WASO` gate | van Hees et al. (2015, 2018); Walch et al. (2019) | BLE dropouts marked explicitly as `unknown` (never misclassified as `wake`) |
| **Sleep Consistency** | 24 h epoch-by-epoch Sleep Regularity Index (`0–100`) & weekend/weekday Social Jetlag | Phillips et al. (2017); Wittmann et al. (2006) | Requires multi-day continuous nocturnal grid before scoring |
| **Personal Baselines** | Zero-leakage EWMA (half-life `14` nights) + rolling MAD (`28–60` nights) + `±3σ` Winsorization | Plews et al. (2013) | Explicit cold-start states: `calibrating` (`< 4`), `low` (`4–13`), `trusted` (`≥ 14`), `stale` (`> 10 d` gap) |
| **Recovery (`0–100`)** | Weighted z-score composite (`0.55` HRV, `0.20` RHR, `0.25` sleep efficiency) mapped via logistic curve | Personal baseline z-scoring | Never emitted while `calibrating` |
| **Respiratory Rate (EDR)** | Pure-NumPy **Lomb-Scargle** periodogram on `[0.15, 0.45] Hz` over sliding `90 s` Kubios-cleaned RR windows | Scargle (1982); Charlton et al. (2016, 2018) | Spectral SNR `peak / median ≥ 3.0`, minimum `10` valid nocturnal windows |
| **Strain & Hybrid Load** | Edwards `%HRmax` 5-zone TRIMP + logarithmic `0–21` Strain + upward-only `HRmax` (`≥ 2` sessions) + `max(TRIMP, sRPE_load / 3)` | Edwards (1993); Foster et al. (2001); Tanaka (2001) | Strength sessions without `sRPE` flagged so neuromuscular load is not hidden |
| **Post-Workout HRR 1'/2'** | Auto-anchored robust end-of-workout peak vs `+60 s` / `+120 s` recovery window | Cole et al. (1999) | Strict `recovery_protocol` (`active` vs `passive`) separation; requires `≥ 65% HRmax` & `≥ 70%` coverage |
| **Hybrid Steps** | iPhone `CoreMotion` 15-min buckets (primary) + conservative wrist-strap auxiliary estimate on `0`-step phone-absent locomotor windows | Flex-HR + `median(\|dg/dt\|) ≥ 0.20 g` (`≥ 3 min`) | Zero double-counting by construction; excludes `strength`/`cycling`/`mobility` |
| **Skin Temp & Calories** | Nocturnal relative ADC z-score vs EWMA±MAD; Mifflin-St Jeor + continuous Flex-HR ramp + 2024 Compendium | Mifflin et al. (1990); Herrmann et al. (2024) | Skips first `30 min` sleep thermal transient; caps BMR-to-active transition smoothly |
| **SpO2 *(Observational)*** | Burst extraction (`raw_spo2_u86`) on nocturnal optical records | Observational telemetry | **Confined to Lab/Export only** — excluded from Today & AI Coach until external oximeter validation |

---

## System Architecture

```mermaid
flowchart LR
    Strap["BLE Wrist Strap<br/>(1 Hz HR/RR/Accel/Opt)"] -->|CoreBluetooth GATT| R1
    subgraph iOS["iOS Client (SwiftUI + GRDB SQLite WAL)"]
        R1["Ring 1: StrapLinkCoordinator<br/>FIFO GATT · RTC Guard · Safe-Trim"] --> DB[(SQLite WAL<br/>Outbox & Cache)]
        DB --> R2["Ring 2: OutboxSyncActor<br/>Gzip Bulk · BGTask · NWPathMonitor"]
        R3["Ring 3: MetricsRefreshService<br/>120fps LiveTelemetryStore"] --> DB
        FR["FlightRecorder<br/>Fail-Silent 2nd SQLite"] -.-> R2
    end

    R2 -->|"HTTPS Bearer + Gzip"| API
    subgraph Server["Self-Hosted Backend (Docker · 512 MiB / container)"]
        API["FastAPI + Pure-NumPy Engine<br/>Streamed Recompute · Selective Anti-CSRF"] --> RAW[("Append-Only<br/>.bin Archive")]
        API --> TS[("TimescaleDB PG16<br/>Hypertables + Derived")]
        API --> SPA["Static Web SPA<br/>(React + ECharts · EN/IT)"]
    end

    SPA -->|Same-Origin Browser Auth| User["Desktop Web Browser"]
    API -->|GET-only Bearer / Tailscale| CLI["AI Coach CLI<br/>scripts/coach_cli.py"]
```

Deep dives: **[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)** · **[`docs/DECISIONS.md`](docs/DECISIONS.md)** · **[`docs/DESIGN_SYSTEM.md`](docs/DESIGN_SYSTEM.md)**

---

## 2-Minute Demo Quickstart (Zero Hardware)

Try the full stack locally without owning a strap. The demo Compose profile builds the React SPA, launches TimescaleDB (`512 MiB`), seeds **21 deterministic days** (`--seed 42`) of synthetic 1 Hz telemetry + 10 workouts, and runs the **real Python metrics engine** so the last 7 days reach `confidence = "trusted"`.

```bash
git clone https://github.com/DavideSigurta/openstrap.git
cd openstrap
docker compose -f docker-compose.demo.yml up --build
```

1. Wait ~1–2 minutes for `demo-seed` to finish seeding & recomputing all 21 days and `demo-api` to report healthy.
2. Open **[http://127.0.0.1:8770](http://127.0.0.1:8770)** and sign in with the demo token: **`demo-token`**.
3. Explore **Today** (3 rings + 24h HR), **Sleep** (30 s Viterbi hypnogram + SRI), **Steps** (hybrid CoreMotion + strap fusion), **Workouts** (1 Hz HR + `+180 s` HRR), **Heart & Biometrics** (EWMA±MAD bands), **Lab** (read-only A/B simulation), and switch **EN / IT** in **Profile & Settings**.
4. When done, clean up containers and demo volumes:
   ```bash
   docker compose -f docker-compose.demo.yml down -v
   ```

---

## Self-Hosted Backend & iOS Hardware Setup

### 1. Self-Hosted Backend (Docker + HTTPS / Tailscale Serve)
```bash
cp src/backend/.env.example .env
# Edit .env with strong random values for WHOOP_DB_PASSWORD and WHOOP_API_TOKEN
cd src/web && npm ci && npm run build && cd ../..
mkdir -p web_dist && cp -R src/web/dist/. web_dist/
docker compose up -d --build
```
FastAPI binds strictly to `127.0.0.1:8770` and TimescaleDB exposes **no host ports**. Front `127.0.0.1:8770` with HTTPS via `tailscale serve --bg --https=8443 http://127.0.0.1:8770` or your reverse proxy (keeping `WHOOP_SESSION_COOKIE_SECURE=true`). For automated local TimescaleDB dumps (with SHA-256 checksums) and raw `.bin` archive mirroring on Linux hosts, see [`src/backend/scripts/backup.sh`](src/backend/scripts/backup.sh).

### 2. iOS App (Free Personal Team + SideStore)
OpenStrap uses a single-target iOS configuration (`iOS 16.0+`, zero paid capabilities — no HealthKit/CloudKit/Push entitlements required):

```bash
cd src/ios
cp Config/Secrets.example.xcconfig Config/Secrets.xcconfig
# Set WHOOP_BUNDLE_ID, WHOOP_DEVELOPMENT_TEAM, WHOOP_API_HOST, WHOOP_API_PORT, WHOOP_API_TOKEN, STRAP_DEVICE_ID
xcodegen generate
# Build directly in Xcode, or package an unsigned Release .ipa for SideStore:
./scripts/build_unsigned_ipa.sh
```
> **Note:** On first BLE pairing, if `STRAP_DEVICE_ID` is left at the `DEMO-STRAP-01` placeholder, OpenStrap automatically extracts and persists your strap's advertised serial locally.

---

## AI Coach CLI & Read-Only Lab Sandbox

- **Read-Only AI Coach CLI** (zero third-party dependencies, `GET` only, reads token from `WHOOP_API_TOKEN`, macOS Keychain, or `0600` token file):
  ```bash
  WHOOP_API_TOKEN=demo-token python3 scripts/coach_cli.py \
    --base-url http://127.0.0.1:8770 --days 14 --format markdown
  ```
  Single-workout HR/HRR deep dive:
  ```bash
  WHOOP_API_TOKEN=demo-token python3 scripts/coach_cli.py \
    --base-url http://127.0.0.1:8770 --workout-id demo-wk-09 --post-window-s 180
  ```
- **In-Memory Lab Sandbox (`POST /v1/lab/simulate`):** Compare custom EWMA half-life, Winsorization sigma, Strain `T_ref`, `sRPE` scaling, HDCZA threshold, and Recovery weights over up to 90 days in memory without ever mutating `derived_*` tables.

---

## Development & Test Verification

```bash
# Backend unit & integration tests
cd src/backend && uv sync --group dev && uv run pytest -q

# Cross-platform design tokens parity check
python3 design/generate_tokens.py --check

# Web App typecheck & production build
cd src/web && npm ci && npm run typecheck && npm run build

# Swift packages unit tests
swift test --package-path src/ios/Packages/WhoopProtocol
swift test --package-path src/ios/Packages/WhoopStore
```

---

## Honest Limitations & Safety Boundaries

- **Wrist-Only Sleep Staging:** `Deep`, `REM`, and `Light` classifications are inferred from 1 Hz wrist actigraphy, HR, and HRV without polysomnography/EEG ground truth. Anchor decisions primarily on Total Sleep Time (TST), Sleep Efficiency, `WASO`, `SRI`, and Social Jetlag.
- **Observational SpO2:** Extracted optical SpO2 values (`raw_spo2_u86`) are **unvalidated against a clinical pulse oximeter** and are intentionally hidden from consumer daily views and the AI Coach brief.
- **No `VO2max` Estimation:** OpenStrap deliberately avoids black-box `VO2max` guesses.
- **Safe BLE Allowlist:** Destructive and firmware-mutating BLE opcodes (DFU, reboot, ship-mode, force-trim, wipe, fuel-gauge reset) are deliberately excluded from both Python and Swift codecs.

---

## Disclaimer & License

> **Independent Interoperability & Non-Affiliation:** OpenStrap is an independent open-source research and personal-telemetry project compatible with WHOOP 4.0 BLE hardware. It is **not affiliated with, endorsed by, or sponsored by WHOOP, Inc.** All trademarks belong to their respective owners. OpenStrap is **not a medical device** and is provided strictly for educational and self-tracking purposes.

Licensed under the **[Apache License 2.0](LICENSE)**. See **[NOTICE](NOTICE)** and **[THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)** for bundled font licenses (`D-DIN` and `Plus Jakarta Sans`, both **SIL OFL-1.1**).
