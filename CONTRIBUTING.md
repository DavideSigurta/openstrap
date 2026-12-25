# Contributing to OpenStrap

Thank you for your interest in contributing to **OpenStrap**. This guide covers the local development workflow, physiological formula conventions, design token generation, BLE safety boundaries, and pull request expectations.

---

## 1. Local Development Setup

### Backend (Python 3.12 + `uv`)
```bash
cd src/backend
uv sync --locked --group dev
uv run pytest -q
```
- The backend requires Python 3.12+ and uses `uv` for deterministic lockfile resolution (`src/backend/uv.lock`).
- Runtime physiological algorithms rely strictly on **NumPy** (no runtime dependency on `scipy`, `pandas`, `matplotlib`, or `neurokit2`). `neurokit2` is included only in the `dev` dependency group for Kubios-parity verification tests.

### Web App (Node 22 + React 19 + TypeScript)
```bash
cd src/web
npm ci
npm run typecheck
npm run build
```
- For hot-reload development against a running backend (`http://127.0.0.1:8770`), run `npm run dev`.
- All user-facing strings must be added in both **English (`en`)** and **Italian (`it`)** inside `src/web/src/lib/translations.ts`.

### iOS Swift Packages & App (`swift test` + `xcodegen`)
The core BLE codec (`WhoopProtocol`) and offline SQLite store (`WhoopStore`) are standalone Swift packages testable directly on macOS without Xcode signing:
```bash
swift test --package-path src/ios/Packages/WhoopProtocol
swift test --package-path src/ios/Packages/WhoopStore
```
To generate and build the full SwiftUI app locally on macOS with Xcode:
```bash
cd src/ios
cp Config/Secrets.example.xcconfig Config/Secrets.xcconfig
xcodegen generate
```
> Never commit `src/ios/Config/Secrets.xcconfig`, `.xcodeproj`, or `.ipa` files.

### Zero-Hardware Local Demo
To test UI, API, and recomputation changes end-to-end without hardware:
```bash
docker compose -f docker-compose.demo.yml up --build
```
The deterministic seeder (`scripts/seed_demo_data.py --days 21 --seed 42`) populates 21 synthetic days and runs the real `PostgresStore.recompute_device_metrics` pipeline.

---

## 2. Scientific Formulas & `formula_version` Policy

1. **Single Source of Truth:** All physiological signal-processing and scoring logic lives exclusively in `src/backend/app/analysis/`. Do not duplicate complex physiological formulas in Swift or TypeScript.
2. **Immutable Raw Archive:** Raw `.bin` telemetry archives and decoded raw hypertables (`hr_samples`, `rr_intervals`, `gravity_samples`, `skin_temp_samples`, `spo2_samples`, `ios_pedometer_buckets`) are strictly append-only. Any derived metric must be deterministically recomputable from raw data.
3. **Versioned Changes (`FORMULA_VERSION`):**
   - `FORMULA_VERSION` is defined in `src/backend/app/analysis/__init__.py`.
   - Prototype parameter tweaks in the read-only in-memory Lab (`POST /v1/lab/simulate`) first.
   - Any change that alters derived outputs in `derived_daily_metrics`, `derived_sleep_sessions`, or `derived_baselines` must bump `FORMULA_VERSION`, update [`docs/ALGORITHMS.md`](docs/ALGORITHMS.md), and include deterministic unit tests covering edge cases and QC guardrails.
4. **Zero-Leakage & Honesty Rules:**
   - Personal baselines (`EWMA ± MAD`) must strictly exclude the target day `t` (use `days < t` only).
   - Never fabricate values across BLE dropouts (`unknown` epochs must remain explicit).
   - Unvalidated observational metrics (such as `raw_spo2_u86`) must stay out of consumer daily readiness/recovery views until validated against reference hardware.

---

## 3. Cross-Platform Design Tokens

`design/tokens.json` is the single source of truth for colors, typography, spacing, and radii across Web CSS and SwiftUI (`DesignTokens.generated.swift`).

After editing `design/tokens.json`, regenerate derived outputs and verify parity:
```bash
python3 design/generate_tokens.py
python3 design/generate_tokens.py --check
```
CI runs `python3 design/generate_tokens.py --check` on every pull request and rejects out-of-sync token files.

---

## 4. BLE Protocol & Hardware Safety Boundaries

- **Safe Command Allowlist Only:** Both `src/backend/whoop_protocol/` and `src/ios/Packages/WhoopProtocol/` intentionally expose only read/sync/diagnostic opcodes. Pull requests adding destructive, reboot, DFU/firmware-update, ship-mode, wipe, or fuel-gauge-reset opcodes will be rejected.
- **Cross-Language Parity:** Any change to packet framing, CRC, or record decoding must be implemented in both Python and Swift with matching binary-parity unit tests.

---

## 5. Pre-PR Verification Checklist

Before opening a pull request, run the full local check suite:

```bash
# 1. Backend tests & token parity
(cd src/backend && uv run pytest -q)
python3 design/generate_tokens.py --check

# 2. Web typecheck & build
(cd src/web && npm run typecheck && npm run build)

# 3. Swift package tests (on macOS)
swift test --package-path src/ios/Packages/WhoopProtocol
swift test --package-path src/ios/Packages/WhoopStore

# 4. Repository hygiene (relative Markdown links + privacy/artifact checks)
python3 scripts/check_public_hygiene.py
```

### Pull Request Expectations
- Keep PRs focused on a single feature, fix, or refactor with a clear description of *what* changed and *why*.
- Never commit real biometric exports, personal device serial numbers, private hostnames/Tailscale domains, `.env` files, `Secrets.xcconfig`, or local credentials.
- All code, comments, documentation, and commit messages should be written in **English**.
