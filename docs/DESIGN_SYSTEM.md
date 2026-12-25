# OpenStrap Design System

> **Single Source of Truth:** All visual design tokens live in [`design/tokens.json`](../design/tokens.json) (W3C DTCG-inspired schema) and compile deterministically via Python 3 standard-library tooling (`python3 design/generate_tokens.py`) into:
> - **Web (React + CSS):** `src/web/src/styles/tokens.css`
> - **iOS (SwiftUI):** `src/ios/WhoopApp/Design/DesignTokens.generated.swift`
>
> CI and local workflows verify zero drift across platforms without mutating files via `python3 design/generate_tokens.py --check`.

---

## 1. Visual Principles & Dark-First Slate Hierarchy

OpenStrap is designed as a calm, high-legibility dark-first biometric instrument that prioritizes physiological clarity over visual decoration:

- **90 / 10 Chromatic Discipline:** Roughly 90% of the viewport consists of opaque cool-slate neutral surfaces (`#101518` → `#171E23` → `#1F272D` → `#283239`). The remaining ~10% is reserved for high-contrast semantic accents used surgically on biometric rings, recovery bands, key telemetry curves, in-range status pills, and heart-rate zones — never as decorative full-card fills.
- **Continuous Viewport Gradient (`#283339 → #101518`):** The primary canvas renders a vertical linear gradient from `bg.canvasTop` (`#283339`) to `bg.canvasBottom` (`#101518`), creating subtle atmospheric depth beneath headers while avoiding pure `#000000` halation against crisp white typography.
- **Opaque Surfaces & `1px` Hairline Borders:** Cards, drawers, sheets, and tooltips rely on opaque surface stepping (`bg.surface` `#171E23`, `bg.surfaceElevated` `#1F272D`, `bg.surfaceSubtle` `#283239`) paired with crisp `1px` translucent white hairlines (`0.06` / `0.09` / `0.14` alpha). Heavy glassmorphism, artificial drop shadows, and neon glows are explicitly avoided.
- **Consumer vs. Diagnostic Separation:** Daily readiness, sleep, heart, steps, and workout surfaces exclude internal technical metadata (`formula_version`, BLE service UUIDs, raw ADC counts, packet counters, debug badges). Engineering diagnostics live strictly inside **Lab**, **Export**, and the iOS **Diagnostics** sheet.

---

## 2. Cross-Platform Token Pipeline & Semantic Color System

### 2.1 Deterministic Generation Pipeline
```text
design/tokens.json  ──▶  python3 design/generate_tokens.py  ──▶  src/web/src/styles/tokens.css
                                                            ──▶  src/ios/WhoopApp/Design/DesignTokens.generated.swift
```

Verification command (non-zero exit if generated artifacts diverge from `design/tokens.json`):
```bash
python3 design/generate_tokens.py --check
```

### 2.2 Semantic Color Tokens (`tokens.json` → CSS → SwiftUI `WH.Color`)

| Token Path (`design/tokens.json`) | CSS Variable (`tokens.css`) | SwiftUI (`WH.Color`) | Value | Semantic Role |
| :--- | :--- | :--- | :--- | :--- |
| `color.bg.canvasTop` | `--color-bg-canvas-top` | `bgCanvasTop` | `#283339` | Top stop of the dark viewport gradient |
| `color.bg.canvasBottom` | `--color-bg-canvas-bottom` | `bgCanvasBottom` | `#101518` | Bottom stop of the dark viewport gradient |
| `color.bg.canvas` | `--color-bg-canvas` | `bgCanvas` | `#101518` | Primary opaque dark slate canvas |
| `color.bg.surface` | `--color-bg-surface` | `bgSurface` | `#171E23` | Default opaque card, sidebar, and tab-bar surface |
| `color.bg.surfaceElevated` | `--color-bg-surface-elevated` | `bgSurfaceElevated` | `#1F272D` | Elevated cards, drawers, sheets, tooltips (alias: `bgElevated`) |
| `color.bg.surfaceSubtle` | `--color-bg-surface-subtle` | `bgSurfaceSubtle` | `#283239` | Nested surfaces, hover/selected states (alias: `bgInteractive`) |
| `color.border.subtle` | `--color-border-subtle` | `borderSubtle` | `rgba(255, 255, 255, 0.06)` | `1px` hairline layout dividers and secondary cards |
| `color.border.default` | `--color-border-default` | `borderDefault` | `rgba(255, 255, 255, 0.09)` | Standard `1px` card border |
| `color.border.strong` | `--color-border-strong` | `borderStrong` | `rgba(255, 255, 255, 0.14)` | Focused, active, or elevated container border |
| `color.text.primary` | `--color-text-primary` | `textPrimary` | `#FFFFFF` | Primary titles, KPIs, and active controls |
| `color.text.secondary` | `--color-text-secondary` | `textSecondary` | `#A3B1BA` | Secondary labels, chart axes, supporting copy |
| `color.text.tertiary` | `--color-text-tertiary` | `textTertiary` | `#6E7E88` | Hints, placeholders, inactive metadata (alias: `textMuted`) |
| `color.recovery.high` | `--color-recovery-high` | `recoveryHigh` | `#16EC06` | High recovery band (`≥ 67%`), translucent pill `highBg` (`12%`) |
| `color.recovery.mid` | `--color-recovery-mid` | `recoveryMid` | `#FFDE00` | Moderate recovery band (`34–66%`), pill `midBg` (`12%`) |
| `color.recovery.low` | `--color-recovery-low` | `recoveryLow` | `#FF0026` | Low recovery band (`< 34%`), pill `lowBg` (`12%`) |
| `color.recovery.calibrating` | `--color-recovery-calibrating` | `recoveryCalibrating` | `#5A6572` | Cold-start calibration (`< 4` valid nights), pill `calibratingBg` (`12%`) |
| `color.pillar.strain` | `--color-pillar-strain` | `pillarStrain` | `#0093E7` | Cardiovascular Strain and workout pillar accent |
| `color.pillar.sleep` | `--color-pillar-sleep` | `pillarSleep` | `#7BA1BB` | Sleep pillar accent |
| `color.pillar.hrv` | `--color-pillar-hrv` | `pillarHrv` | `#00F19F` | HRV / autonomic telemetry pillar accent |
| `color.accent.teal` | `--color-accent-teal` | `accentTeal` | `#00F19F` | Positive status and in-range indicator text/icon |
| `color.accent.tealSoft` | `--color-accent-teal-soft` | `accentTealSoft` | `rgba(0, 241, 159, 0.12)` | Translucent fill for in-range status pills |
| `color.accent.tealBorder` | `--color-accent-teal-border` | `accentTealBorder` | `rgba(0, 241, 159, 0.24)` | `1px` border for in-range status pills |
| `color.accent.recoveryBlue` | `--color-accent-recovery-blue` | `accentRecoveryBlue` | `#67AEE6` | Neutral HR waveforms and secondary telemetry curves |
| `color.sleep.deep` / `rem` / `light` / `wake` / `unknown` | `--color-sleep-*` | `sleepDeep`..`sleepUnknown` | `#6E56CF` / `#00C4B4` / `#7BA1BB` / `#E59535` / `white 6%` | 30-second hypnogram stages (`unknown` BLE gaps are never painted as wake) |
| `color.zone.z1..z5` | `--color-zone-z1..z5` | `zoneZ1`..`zoneZ5` | `#A3B1BA` / `#0093E7` / `#16EC06` / `#FFDE00` / `#FF0026` | `%HRmax` heart-rate zones Z1 (`50–60%`) through Z5 (`≥ 90%`) |
| `color.chart.*` | `--color-chart-*` | `chartGridline`, `chartBaselineBand`, `chartRingTrack` | `white 6%` / `white 6%` / `white 8%` | Subtle horizontal gridlines, EWMA ± MAD bands, and ring tracks |

---

## 3. Self-Hosted Typography (SIL OFL-1.1) & Geometric Scale

OpenStrap bundles all font files locally — zero external font CDNs, zero runtime network calls — under the **SIL Open Font License 1.1 (OFL-1.1)**:

- **UI, Headings, Labels & Body (`Plus Jakarta Sans`):** Clean geometric sans-serif in `400 / 500 / 600 / 700` weights. Section headers and metric labels use **UPPERCASE** with `+0.10em` letter spacing (`--letter-spacing-label` / `--tracking-label` / `WH.Tracking.label`).
- **Numeric KPIs, Percentages, Timestamps & Chart Axes (`D-DIN`):** Condensed technical numeral family in `400 / 700` weights with mandatory **`tabular-nums lining-nums`** (`font-variant-numeric: var(--tabular-nums)` on Web; `.monospacedDigit()` on SwiftUI) so live numbers, tables, and ring readouts never jitter horizontally.

### 3.1 Bundled Font Files & Verified OpenType PostScript Names
Fonts are self-hosted in `src/web/public/fonts/` (declared via `@font-face` in `src/web/src/styles/app.css`) and `src/ios/WhoopApp/Resources/Fonts/` (registered via `UIAppFonts` in `Info.plist`):

| Font Asset | PostScript Name (`nameID 6`) | SwiftUI Token (`WH.FontFamily`) | Role |
| :--- | :--- | :--- | :--- |
| `PlusJakartaSans-Regular.ttf` | `PlusJakartaSans-Regular` | `sansRegular` | Body copy and descriptions |
| `PlusJakartaSans-Medium.ttf` | `PlusJakartaSans-Medium` | `sansMedium` | Subtitles, list rows, metadata |
| `PlusJakartaSans-SemiBold.ttf` | `PlusJakartaSans-SemiBold` | `sansSemibold` | Uppercase `+0.10em` labels, card titles |
| `PlusJakartaSans-Bold.ttf` | `PlusJakartaSans-Bold` | `sansBold` | Section headers, CTAs, status badges |
| `D-DIN.otf` | `D-DIN` | `numericRegular` | Secondary values, chart axes, compact durations |
| `D-DIN-Bold.otf` | `D-DIN-Bold` | `numericBold` | Hero KPIs, rings, percentages, Strain scores |

### 3.2 Geometric Tokens (Type, Rings, Charts, Spacing, Radii, Layout)

| Category | Key Tokens & Values | SwiftUI Namespace |
| :--- | :--- | :--- |
| **Font Size** | `hero` `44px`, `kpi` `30px`, `metric` `22px`, `title` `20px`, `subtitle` `16px`, `body` `14px`, `caption` `12px`, `label` `11px` | `WH.Font.size*` |
| **Letter Spacing** | `tight` `-0.02em`, `normal` `0em`, `wide` `0.06em`, `label` `0.10em` | `WH.Tracking.*` (`label = 1.1pt`) |
| **Line Height** | `tight` `1.1`, `snug` `1.3`, `normal` `1.5` | Applied per text style |
| **Biometric Ring** | `strokeWidth` `8px`, `strokeWidthCompact` `5px`, `trackColor` `rgba(255,255,255,0.08)` | `WH.Ring.*` |
| **Charts** | `lineWidth` `2px`, `barRadius` `4px`, `gridColor` `rgba(255,255,255,0.06)` | `WH.Chart.*` |
| **Spacing Grid** | `8px` base scale (`0, 4, 8, 12, 16, 20, 24, 32, 40, 48px`; card padding & gaps `16–24px`) | `WH.Space.s0..s12` |
| **Radii** | `sm` `8px`, `md` `12px`, `lg` `16px`, `pill` `9999px` | `WH.Radius.*` |
| **Desktop Layout** | `sidebarWidth` `220px`, `drawerWidth` `500px`, `maxContentWidth` `1120px` | Web desktop only |

---

## 4. Core Components & Cross-Platform Layout Architecture

### 4.1 Core UI Primitives
- **Biometric Rings (`MetricRing`):** Circular arc over `ring.trackColor` (`white 8%`), `8px` hero / `5px` compact rounded-cap stroke, centered `D-DIN-Bold` (`tabular-nums`) value, and uppercase `+0.10em` secondary label. During cold-start (`< 4` valid nights), Recovery renders in `recovery.calibrating` (`#5A6572`) with `X/4 nights`.
- **Monolithic Iconography:** Uniform `1.5–1.75px` stroke vector icons (Lucide on Web, non-filled SF Symbols on iOS) styled in `text.secondary` or the active pillar accent; no emoji in navigation controls or status indicators.
- **Activity Rows:** Opaque `bg.surface` container (`1px` `border.default`, `16px` radius) with a left sport badge, centered activity title + timestamp/duration, and right-aligned `D-DIN-Bold` Strain/load readout with a subtle disclosure chevron.
- **Naked Charts:** Minimal ECharts (Web) and Swift Charts (iOS) visualizations without heavy inner frames — horizontal `white 6%` guide lines, `2px` curves (`accent.recoveryBlue` for HR), `4px` bar corner radii, and `chart.baselineBand` shaded EWMA ± MAD personal ranges.
- **In-Range Status Pills:** Compact `radius.pill` capsules styled with `accent.tealSoft` fill, `1px` `accent.tealBorder`, and `accent.teal` (`#00F19F`) text.
- **Honest Empty & Cold-Start States:** Metrics lacking sufficient data or pending calibration render transparent empty/calibrating states — never synthetic `0` placeholders. `VO2max` is intentionally omitted from all surfaces until an approved physiological specification exists.

### 4.2 Desktop 3-Layer Progressive Disclosure (Web)
The desktop Web App uses a fixed `220px` left sidebar (`#141A1F`) and a centered `1120px` max-width workspace organized into three progressive disclosure layers:

```mermaid
flowchart LR
    SB["Sidebar 220px\nDaily · Tools · Footer"] --> L1["Layer 1: Today\n3 Hero Rings · Activity Rows · Intraday HR"]
    SB --> L2["Layer 2: Pillar Trends (7d · 30d · 90d)\nSleep · Steps · Workouts · Heart & Biometrics"]
    SB --> TOOLS["Tools & Utility Views\nLab · Export & AI Coach · Settings · Metric Guide ?"]
    L1 -->|"click card / pillar"| L2
    L1 -->|"click activity / day"| L3["Layer 3: Detail Drawer 500px\n1 Hz HR + 180 s HRR · Z1-Z5 · Edit/Delete"]
    L2 -->|"click row / session"| L3
```

- **Sidebar Navigation:**
  - *Daily Pillars:* `Today` (`/`), `Sleep` (`/sleep`), `Steps` (`/steps`), `Workouts` (`/workouts`), `Heart & Biometrics` (`/heart`) — pillar views expose the shared `7d · 30d · 90d` timeframe switcher in the sticky top bar.
  - *Tools:* `Lab` (`/lab` — parameter simulation & observational telemetry), `Export & AI Coach` (`/export` — CSV/JSON & structured coaching briefs).
  - *Footer:* `Settings` (`/settings` — profile history, `HRmax`, sleep target, `EN`/`IT` language switcher) and `Metric Guide ?` (`/guide` — full bilingual metric glossary).
- **Detail Drawer (`500px`):** Slides over Layer 1/2 on `bg.surfaceElevated` (`#1F272D`) with `border.strong`, displaying 1 Hz workout HR + `180 s` post-workout recovery tail (`HR_peak_end`, `HRR 1'`/`2'`), Z1–Z5 distribution bars, `TRIMP` / `sRPE` / `Hybrid Load`, and edit/delete controls.

### 4.3 iOS 4-Tab Navigation Architecture (`RootTabView`)
The SwiftUI companion app condenses daily consumption and live BLE capture into a **4-tab bottom bar** paired with a shared fixed top header (`< TODAY >` day switcher + compact strap/battery status pill visible on `Today`, `Sleep`, and `Health`):

| Tab | Title | SF Symbol | Primary Content |
| :---: | :--- | :--- | :--- |
| **1** | **Today** | `house` | 3 Hero Rings (Sleep · Recovery · Strain), in-range status pill, daily activities, intraday HR, quick biometrics |
| **2** | **Sleep** | `moon` | 30-second hypnogram, SPT / TST / WASO / Efficiency breakdown, SRI & Social Jetlag |
| **3** | **Health** | `heart.text.square` | Nocturnal HRV & RHR trends (`EWMA ± MAD` bands), respiratory rate, relative skin temp, hybrid steps |
| **4** | **Workouts** | `figure.run` | Live BLE workout tracker, retroactive logging, workout list, and Detail Sheet (1 Hz HR + HRR + Z1–Z5) |

> **Device Control Sheet:** Strap connectivity, battery level, charging state, manual sync triggers, and the **HR Broadcast** toggle live in the top-bar strap pill (`DeviceControlSheet`) rather than occupying a dedicated bottom navigation tab. Low-level BLE diagnostics are tucked inside that sheet to keep daily views uncluttered.

---

## 5. Canonical Sport Slugs

Workout categories are stored in `manual_workouts.category` (`TEXT`) using stable, locale-independent slugs shared across the backend, Web App (`src/web/src/lib/sports.ts`), and iOS app (`WorkoutCategory`):

| Priority | Canonical Slug | English (`EN`) | Italian (`IT`) | Notes |
| :---: | :--- | :--- | :--- | :--- |
| 1 | `padel` | **Padel** | **Padel** | Intermittent racquet sport (`6.5 MET` fallback) |
| 2 | `strength` | **Strength** | **Pesi** | Resistance training (2024 Compendium MET + `sRPE`) |
| 3 | `cycling` | **Cycling** | **Cyclette** | Stationary or road cycling (`6.8 MET` fallback) |
| 4 | `walking` | **Walking** | **Camminata** | Locomotor activity (`3.8 MET` fallback) |
| 5 | `hiit` | **HIIT** | **HIIT** | High-intensity intervals (`7.5 MET` fallback) |
| 6 | `mobility` | **Mobility** | **Mobilità** | Mobility / stretching (`2.3 MET` Compendium) |
| 7 | `other` | **Other** | **Altro** | General fallback category (`4.0 MET` fallback) |
| 8 | `running` | **Running** | **Corsa** | Locomotor aerobic training (`8.3 MET` fallback) |

> **Backward-Compatible Legacy Slug (`cardio`):** Historical records stored with `category = "cardio"` are decoded and displayed cleanly as **Cardio** in both `EN` and `IT` without schema migration or forced relabeling, while new workout creation offers the 8 canonical slugs above.

---

## 6. Bilingual `EN` / `IT` Localization Architecture

OpenStrap supports **English (`en`, default)** and **Italian (`it`)** with zero third-party i18n runtime bloat:

- **Typed Dictionary Provider (`src/web/src/lib/i18n.tsx` & `translations.ts`):**
  - `I18nProvider` exposes `{ locale, intlLocale, setLocale, t }` through `useI18n()`.
  - All translation keys are compile-time type-checked against `TranslationKey` across `EN_MESSAGES` and `IT_MESSAGES`, with `{variable}` interpolation and automatic English fallback.
  - Selected locale persists in `localStorage` under `openstrap.lang` (defaulting to `'en'`), updates `document.documentElement.lang`, and maps to `IntlLocale` (`'en-US'` or `'it-IT'`) for locale-aware dates, numbers, and 24-hour timestamps (`src/web/src/lib/format.ts`).
  - Users switch languages instantly via the `EN | IT` segmented control in **Settings** (`SettingsView.tsx`).
- **Localized Domain Catalogs:**
  - Canonical sport labels resolve dynamically via `getCanonicalSports(locale)` and `getSportLabel(slug, locale)` in `src/web/src/lib/sports.ts`.
  - Standardized physiological acronyms (`HRV`, `RHR`, `REM`, `sRPE`, `TRIMP`, `HRR`, `SRI`, `SPT`, `TST`, `WASO`, `EWMA`, `MAD`) remain invariant across locales for scientific clarity.
- **Two-Tier Bilingual Metric Literacy Glossary (`src/web/src/lib/glossary.ts`):**
  - Every core metric (`recovery`, `hrv`, `rhr`, `strain`, `trimp`, `hybrid_load`, `srpe`, `sleep_metrics`, `sri`, `social_jetlag`, `hrr`, `time_above_85`, `resp_rate`, `skin_temp`, `calories`, `hybrid_steps`, `baselines_calibrating`) provides localized contextual education at two levels:
    1. **Inline `ⓘ` Tooltip:** 1–2 line plain-language definition right next to the metric.
    2. **Expandable Guide Card & `/guide` Reference:** Fixed three-part structure — **What it is**, **How to read it**, and **When to pay attention** — organized across four categories (*Readiness & Heart*, *Load & Training*, *Sleep & Rhythm*, *Baselines & Calibration*).
