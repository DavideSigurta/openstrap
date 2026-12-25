# OpenStrap Physiological Algorithms & Signal Processing Specification

> **Design Principle:** All physiological calculations live exclusively in the backend analytics engine (`src/backend/app/analysis/`), operating on immutable, append-only raw BLE telemetry streams and emitting versioned, recomputable derived metrics (`formula_version = v1.1.0-rc1`). User-specific parameters (anthropometrics, `HRmax` override, sleep target) are stored solely in `user_profile_history` — never hardcoded in algorithms.
>
> Throughout this specification, **literature-validated physiology** is explicitly distinguished from **composite UX mappings and tunable heuristics**.

---

## 1. Global Conventions (`formula_version = v1.1.0-rc1`)

### 1.1 Biometric Day, Timezones, and Provisional Strain
- **Main sleep anchoring:** Each main sleep episode (duration `≥ 180 min` after wake/gap border trimming) is assigned to the **local calendar date of wake (`sleep_end`)** using the effective local timezone offset (`tz_offset_min` associated with the session/samples). This ensures cross-timezone travel does not fragment a Biometric Day.
- **Episode merging and naps (`is_nap`):**
  - Adjacent candidate sleep blocks (`≥ 20 min`) separated by a gap `< 60 min` are merged into a single episode (subject to the physiological wake-tail merge gate in §3.3), with the internal gap contributing to `WASO`.
  - When multiple distinct episodes `≥ 180 min` fall on the same Biometric Day, the longest episode is designated as **main sleep** (`is_nap = false`) and all others are marked `is_nap = true`.
  - Secondary sleep episodes between `20 min` and `180 min` are stored in `derived_sleep_sessions` with `is_nap = true` without overwriting main-sleep `RHR`, `HRV`, `SPT`, or `sleep_consistency`.
- **Strain accumulation window and `provisional` state:** Cardiovascular Strain for Biometric Day $D$ accumulates from `sleep_end(D)` to `sleep_start(D+1)` (falling back to local `04:00 → 04:00` when no sleep session is available). While day $D$ is still in progress and `sleep_start(D+1)` is not yet observed, the daily row is flagged `provisional = true` and recomputed definitively once the next night closes.
- **Local calendar day metrics:** 24-hour energy expenditure (`calories`) and step aggregation (`hybrid_steps`) are aligned to the local calendar day (`00:00 → 24:00`).

### 1.2 Non-Wear Detection (`worn`), BLE Dropouts (`unknown`), and RR Coverage
- **30-second epoch `worn` gate:** An epoch is classified as `worn = false` when, for at least `5 min` consecutively, the 1 Hz gravity-vector magnitude variance is near zero ($\sigma(\|\mathbf{g}\|) < 0.005\,g$ and $|\Delta \mathbf{g}| < 0.003\,g$) **and** `hr_samples` is absent or outside the physiological range `[30, 220] bpm`. Epochs with `worn = false` are excluded from all physiological metrics and surfaced via `worn_pct`.
- **Explicit BLE gap preservation (`unknown`):** Intervals lacking transmitted BLE packets are explicitly labeled **`unknown`** — never imputed as wakefulness or physical motion. Every sleep session and daily record reports `coverage_pct`.
- **RR interval coverage (`rr_coverage_pct`):** Because optical wrist PPG streams can experience intermittent beat-to-beat dropouts even when smoothed 1 Hz HR is present, every sleep window and 5-minute analysis window computes:

  $$\text{rr\_coverage\_pct} = \min\!\left(100,\; 100 \cdot \frac{N_{\text{RR\_received}}}{\sum_{t} \text{HR}_t / 60}\right)$$

  defined as the ratio of received RR intervals to the expected beat count obtained by integrating 1 Hz HR over the same interval.

### 1.3 Cold-Start Confidence Policy & Baseline Staleness
Personal baselines and composite readiness scores enforce strict data-sufficiency guardrails:

| Valid Nights Observed | `baselines` & `recovery` Output | `confidence` | Notes |
| :--- | :--- | :--- | :--- |
| `< 4` | `NULL` | `"calibrating"` | Point metrics (`rhr`, `hrv_rmssd`, `sleep_staging`, `strain`) still compute normally. |
| `4 – 13` | Computed | `"low"` | Unbiased arithmetic mean initialization before steady-state EWMA transition. |
| `≥ 14` | Computed | `"trusted"` | Steady-state EWMA (`H = 14` valid nights) + rolling MAD dispersion. |
| `> 10` calendar days gap | Preserved (`baseline_stale = true`) | Last state + `stale` | Baseline does **not** decay toward zero during extended non-wear gaps. |

---

## 2. Algorithm Summary Table

| Metric | Method | Key Literature | QC Guardrail | Formula Version |
| :--- | :--- | :--- | :--- | :---: |
| **`rhr`** | Nocturnal 5-min rolling mean HR, 10th percentile (`P10`) | Nocturnal PPG steady-state convention | `≥ 70%` (`≥ 210 s`) valid samples per 5-min window in `[30, 120] bpm`; `≥ 60 min` total valid HR | `v1.0.0` |
| **`hrv_rmssd`** | Strict contiguous RR segmentation + pure-NumPy Kubios correction + nocturnal median `ln(RMSSD)` | Task Force (1996); Plews et al. (2013); Lipponen & Tarvainen (2019) | Break on dropout or `\|ΣRR − Δt\| > 300 ms`; `≥ 60` pairs & `rr_coverage ≥ 50%` per 5-min window; `≥ 6` windows & `artifact_pct ≤ 25%` | `v1.0.0` |
| **`sleep_staging`** | 1 Hz gravity z-angle + adaptive Noon-to-Noon HDCZA + multi-modal features + 4-state Viterbi HMM | van Hees et al. (2015, 2018); Beattie et al. (2017); Fonseca et al. (2017); Walch et al. (2019) | `≥ 16 h` completeness gate for adaptive threshold (`0.35°` fallback); quiet-wake merge & block gates; BLE gaps preserved as `unknown` | `v1.1.0-rc1` |
| **`sleep_consistency`** | Epoch-by-epoch Sleep Regularity Index (`SRI`) + circular Social Jetlag | Phillips et al. (2017); Wittmann et al. (2006) | `≥ 4` consecutive day pairs with `≥ 80%` coverage (`unknown` excluded); `≥ 2` weekday + `≥ 1` weekend nights for Social Jetlag | `v1.0.0` |
| **`baselines`** | Zero-leakage EWMA (`H = 14` valid nights) + rolling MAD (`28–60` nights) + `±3σ` Winsorization | Plews et al. (2013) | Strictly causal (`t-1` only); metric-specific `σ_floor`; cold-start `< 4` nights → `NULL`; `stale` if gap `> 10` days | `v1.0.0` |
| **`recovery`** | Weighted z-score composite (`0.55 HRV / 0.20 RHR / 0.25 Sleep`) + logistic 0–100 map | Plews et al. (2013) *(z-score base)*; composite UX weights | Per-component clip `[-3, +3]`; sleep duration capped at `1.15 × target`; `NULL` during cold-start (`< 4` nights) | `v1.0.0` |
| **`strain`** | Edwards `%HRmax` 5-zone TRIMP + logarithmic 0–21 compression (`T_ref = 600`) | Edwards (1993); Tanaka et al. (2001) | Upward-only `HRmax` auto-update requiring 30 s rolling median peak confirmed across `≥ 2` distinct workouts; `worn = true` only | `v1.0.0` |
| **`hybrid_load`** | Per-workout `max(TRIMP_k, c · sRPE_Load_k)` + non-workout TRIMP (`c = 1/3`) | Foster et al. (2001); Edwards (1993) | Invariant `hybrid_load ≥ trimp_day`; reduces identically to `trimp_day` when `sRPE` is absent | `v1.0.0` |
| **`hrr_zones`** | `%HRmax` Z0–Z5 breakdown, `time ≥ 85% HRmax`, robust peak-anchored `HRR1` / `HRR2` | Cole et al. (1999); Shetler et al. (2001) | `HR_peak_end ≥ 0.65 · HRmax`; `≥ 70%` post-peak HR coverage; protocol-matched (`active` / `passive` / `unknown`) | `v1.0.0` |
| **`resp_rate`** | EDR via RSA: degree-2 detrended pure-NumPy Lomb-Scargle periodogram on `[0.15, 0.45] Hz` | Scargle (1982); Task Force (1996); Schäfer & Vagedes (2013); Charlton et al. (2016, 2018) | 90 s windows (`≥ 63 s` HR, `≥ 45` Kubios beats); spectral `SNR ≥ 3.0`; `≥ 10` valid windows/night | `v1.1.0-rc1` |
| **`skin_temp`** | Relative nocturnal ADC median (post 30-min transient) vs. EWMA±MAD baseline (`z-score`) | Kräuchi & Wirz-Justice (1994); Sarabia et al. (2008); Maijala et al. (2019); Smarr et al. (2020) | Excludes initial 30 min; `≥ 60 min` (`≥ 3,600` samples, `raw > 0`, `worn = true`); `σ_floor = 8.0` ADC counts; `skin_temp_dev_c = NULL` | `v1.1.0-rc1` |
| **`calories`** | Mifflin-St Jeor BMR + continuous Flex-HR ramp (`0.50·HRmax → Keytel(HRmax)`) + 2024 Compendium | Mifflin et al. (1990); Spurr et al. (1988); Keytel et al. (2005); Herrmann et al. (2024) | Continuous at `HR_flex` (zero step discontinuity); BMR imputed on gaps; zero double-counting between workouts and 24h TEE | `v1.1.0-rc1` |
| **`hybrid_steps`** | iPhone `CoreMotion` 15-min buckets (primary) + conservative Flex-HR & motion-gated wrist auxiliary | Case et al. (2015); Duncan et al. (2018); Nyquist–Shannon limit (`0.5 Hz` at 1 Hz sampling) | Explicit `0`-step buckets distinguish stationary phone from unsynced gaps; zero double-counting; `HR ≥ 0.50·HRmax` & `\|Δg\| ≥ 0.20 g` for `≥ 3` min; `NULL` if no iOS buckets | `v1.1.0-rc1` |
| **`spo2`** | Spot-check burst segmentation + acquisition bitmask rejection + two-level median *(observational)* | Mannheimer (2007); Lauterbach et al. (2020); Pipek et al. (2021) | Rejects values outside `[85, 100]`; `≥ 5` valid samples/burst & `≥ 5` valid bursts/night; restricted to Lab/Export pending oximeter validation | `v1.1.0-rc1` |

---

## 3. Detailed Metric Specifications

### 3.1 `rhr` — Resting Heart Rate (`v1.0.0`)
- **Module:** `src/backend/app/analysis/rhr.py`
- **Inputs:** 1 Hz `hr_samples` (`worn = true`) within main sleep `SPT` (`sleep_start → sleep_end`).
- **Definition & Equation:**
  Slide a 5-minute (`300 s`) window $W_t$ across the main sleep `SPT`. Retain windows containing at least `70%` valid samples (`|W_t| ≥ 210` points in `[30, 120] bpm`), compute each window's arithmetic mean $\bar{h}_t$, and take the **10th percentile**:

  $$\bar{h}_t = \frac{1}{|W_t|} \sum_{i \in W_t} \text{HR}_i, \qquad \text{RHR} = P_{10}\!\left(\{\bar{h}_t : |W_t| \ge 210\}\right)$$

  Using `P10` rather than the absolute nocturnal minimum provides robustness against brief optical PPG motion artifacts or transient bradycardic outliers. Auxiliary diagnostics `min_5m_rhr` (strict 5-minute minimum) and `lowest_30m_rhr` (mean of the lowest 30 minutes) are persisted in `metadata` for Lab comparison.
- **Guardrails:** Returns `NULL` if fewer than `60 min` of valid HR samples exist during main sleep.

---

### 3.2 `hrv_rmssd` — Nocturnal Heart Rate Variability (`v1.0.0`)
- **Module:** `src/backend/app/analysis/hrv.py`
- **Inputs:** Beat-to-beat `rr_intervals` (`device_id, ts, seq, rr_ms`) and 1 Hz `hr_samples` (for coverage/dropout verification) across the full main sleep `SPT` (`worn = true`). **Completely decoupled from 4-class sleep staging** to eliminate circular dependencies.
- **Literature:** Task Force ESC/NASPE (1996), *Circulation*, 93(5), 1043–1065; Lipponen & Tarvainen (2019), *J. Med. Eng. Technol.*, 43(3), 173–181; Plews et al. (2013), *Sports Medicine*, 43(9), 773–781.
- **Algorithm:**
  1. **Strict RR contiguity segmentation:** Ordered `(ts, seq)` intervals are split into a new contiguous segment whenever any of three conditions occurs:
     - **(a) Confirmed RR dropout:** An intermediate integer second carries valid 1 Hz HR but zero RR intervals.
     - **(b) Wall-clock timing drift:** The discrepancy between cumulative RR duration and elapsed wall-clock time exceeds `300 ms`: $\left|\sum \text{RR}_i - \Delta t\right| > 300\text{ ms}$.
     - **(c) Unrecoverable physiological outlier:** A beat remains outside `[300, 2000] ms` after artifact correction.
  2. **Pure-NumPy Lipponen & Tarvainen (2019) Kubios-parity artifact correction:**
     For every contiguous segment with `≥ 60` beats, cumulative peak indices at `1000 Hz` (`peaks_ms = cumsum(rr_ms)`) are constructed and cleaned using a pure-NumPy implementation of Lipponen & Tarvainen (2019) validated to `< 0.01 ms` parity against `neurokit2.signal_fixpeaks(method="kubios")` (zero heavy runtime dependencies).
     Crucially, Kubios correction executes **before** hard `[300, 2000] ms` clamping so missed beats (`~2 × RR`) and ectopic beats can be accurately identified and interpolated rather than discarded prematurely. Residual intervals outside `[300, 2000] ms` split the segment. Both `artifact_pct` and `rr_coverage_pct` are recorded.
  3. **Multi-segment 5-minute window aggregation:**
     For each standard 5-minute window $w$, successive squared differences are summed strictly within contiguous segments $s \in w$ — **never across a segment boundary**:

     $$\text{RMSSD}_w = \sqrt{\frac{\sum_{s \in w} \sum_{i=1}^{N_s - 1} \left(\text{RR}_{s,i+1} - \text{RR}_{s,i}\right)^2}{\sum_{s \in w} (N_s - 1)}}$$

     A window is accepted if it contains `≥ 60` valid successive beat pairs and `rr_coverage_pct ≥ 50%`.
  4. **Nocturnal log-transformed summary:**

     $$\text{ln\_RMSSD}_{\text{night}} = \text{median}_{w}\!\left(\ln(\text{RMSSD}_w)\right), \qquad \text{RMSSD}_{\text{night}} = \exp\!\left(\text{ln\_RMSSD}_{\text{night}}\right)$$

     Taking the median across valid 5-minute windows suppresses bias from localized micro-arousals or residual motion. `ln_rmssd` feeds personal baselines; `avg_hrv = exp(ln_rmssd)` is exposed in milliseconds.
- **Guardrails:** Returns `NULL` if fewer than `6` valid 5-minute windows are available or `artifact_pct > 25%`.

---

### 3.3 `sleep_staging` — Actigraphy + Multi-Modal 4-State Viterbi HMM (`v1.1.0-rc1`)
- **Modules:** `src/backend/app/analysis/sleep.py`, `src/backend/app/analysis/sleep_features.py`
- **Inputs:** 1 Hz `gravity_samples` (in $g$), 1 Hz `hr_samples`, `rr_intervals`, plus `worn` and `unknown` masks.
- **Literature:** van Hees et al. (2015), *PLoS One*, 10(11), e0142533; van Hees et al. (2018), *Scientific Reports*, 8, 12975 (HDCZA); Beattie et al. (2017), *Physiol. Meas.*, 38(11), 1968–1979; Fonseca et al. (2017), *Sleep*, 40(7), zsx097; Walch et al. (2019), *Sleep*, 42(12), zsz180.
- **Three-Layer Architecture:**
  1. **Wrist z-angle and adaptive Noon-to-Noon HDCZA (`sleep_start`, `sleep_end`):**
     Using the low-frequency 1 Hz gravity vector (rather than high-frequency Cole–Kripke counts):

     $$\theta_z(t) = \arctan\!\left(\frac{g_z(t)}{\sqrt{g_x(t)^2 + g_y(t)^2}}\right) \cdot \frac{180}{\pi}$$

     Consecutive 5-second block medians yield $|\Delta \theta_z|$ across 30-second boundaries (skipping gaps `> 5 s`), smoothed via a 5-minute (`60 × 5 s`) rolling median and aggregated onto 30-second epochs.
     Per local Noon-to-Noon window (`12:00 D-1 → 12:00 D`), the adaptive stillness threshold is:

     $$\tau_{\text{HDCZA}} = \text{clip}\!\left(P_{10}(|\Delta \theta_z|) \times 15,\; 0.1^{\circ},\; 5.0^{\circ}\right)$$

     computed only on complete windows with `≥ 16 h` (`≥ 1,920` valid worn 30-second epochs). Partial windows (`< 16 h`) borrow the nearest valid `≥ 16 h` window's threshold, falling back deterministically to `0.35°` when no complete historical window exists yet.
  2. **Physiological merge gate, block-level quiet-wakefulness rejection, and border trimming:**
     - **Wake-tail merge gate:** Two candidate blocks (`≥ 20 min`) separated by a gap `< 60 min` are merged **unless** the gap exhibits sustained active wakefulness (`≥ 15 min` with mean HR `≥ +6.5 bpm` above the first block's nadir) followed by a post-gap block lacking cardiac re-entry into sleep (`median HR ≥ nadir + 6.5 bpm` and `< 20%` calm epochs `≤ nadir + 4.5 bpm`). In that case, the sedentary post-gap tail is rejected rather than merged into `WASO` or emitted as a false nap.
     - **Consolidated border trimming:** `sleep_start` and `sleep_end` are anchored to the first and last consolidated sleep bout (`≥ 2 min`, i.e., `4` consecutive epochs in `{"light", "deep", "rem"}`, with fallback to first/last sleep epoch on very short naps).
     - **Block-level quiet-wakefulness gate:** Replaces crude per-epoch hard HR cutoffs (which falsely relabel intra-night REM HR surges as wake). Short blocks (`< 180 min`) are rejected as sedentary false naps if `P25(HR) ≥ RHR_ref + 11 bpm`; long blocks (`≥ 180 min`) are rejected as prolonged quiet wakefulness if `P10(HR) ≥ RHR_ref + 15 bpm` (using calibrated `rhr_baseline` or nocturnal fallback).
  3. **Night-centered multi-modal feature layer and 4-state Viterbi HMM decoder:**
     All cardiac features are centered per night so acute systemic HR shifts (fever, alcohol, travel) do not collapse stage separation:
     - `d_hr = HR_30s − HR_nadir_night`, where `HR_nadir_night` is the 10th percentile of 5-minute rolling HR across low-motion epochs of the current night.
     - `hr_sd_5m`: centered 5-minute (`300 s`) rolling standard deviation of 1 Hz HR (captures REM autonomic variability vs. SWS stability).
     - `d_ln_rmssd = ln(RMSSD)_5m − median_night(ln(RMSSD))` extracted via Kubios-cleaned `hrv.iter_window_ln_rmssd`, gracefully omitted when RR coverage is `< 50%` or `< 3` valid windows exist.
     - `ang_ch`: 30-second mean $|\Delta \theta_z|$; `elapsed_h`: hours since sleep onset providing a soft ultradian prior (early-night NREM SWS bias, initial REM latency).
     - **Pure-NumPy Viterbi decoder (`wake`, `light`, `deep`, `rem`):** Multi-feature Gaussian log-emissions coupled with a physiological transition matrix (strong state persistence, low wake entry rates `p(light/rem → wake) = 0.005`, `p(deep → wake) = 0.003`, `p(rem → light) = 0.063`, and near-zero direct `Deep ↔ REM` or `Wake → Deep` transitions). Isolated single-epoch postural rolls with calm HR stay `light` (with an explicit REM penalty `r -= 6.0` for `ang_ch ≥ 2.0°` to prevent REM inflation). Hard `wake` overrides require sustained motion (`≥ 2` adjacent epochs with `ang_ch ≥ max(still_threshold × 1.5, 4.5°)`), motion coupled with strong cardiac arousal (`d_hr ≥ 12 bpm`), or marked HR surges (`d_hr ≥ 20 bpm`, or `d_hr ≥ 14 bpm` paired with `ang_ch ≥ 2°` or `rr_cov < 75%`).
     - **Post-trimming micro-bout absorption (`≤ 60 s`):** After `SPT` borders are finalized, isolated 1–2 epoch (`30–60 s`) motor micro-arousals flanked by sleep on both sides are absorbed into `light`, keeping `sleep_start`/`sleep_end` invariant while preserving all true awakenings `≥ 90 s` in `WASO` and `disturbances`.
  4. **BLE gap handling and AASM maintenance efficiency:**
     Missing epochs receive uniform neutral emissions and retain the explicit stage **`unknown`**, excluded from the efficiency denominator:

     $$\text{Efficiency}_{\text{SPT}} = 100 \cdot \frac{\text{TST}}{\text{SPT} - \text{unknown\_min}}, \qquad \text{TST} = \text{deep\_min} + \text{rem\_min} + \text{light\_min}$$

---

### 3.4 `sleep_consistency` — Sleep Regularity Index (SRI) & Social Jetlag (`v1.0.0`)
- **Module:** `src/backend/app/analysis/consistency.py`
- **Inputs:** Binary sleep/wake epoch grids (`30 s` or `1 min` resolution, with `unknown` masked out) over the trailing 7–14 days, plus main sleep `sleep_start`/`sleep_end`.
- **Literature:** Phillips et al. (2017), *Scientific Reports*, 7, 3216 (SRI); Wittmann et al. (2006), *Chronobiology International*, 23(1–2), 497–509 (Social Jetlag).
- **Equations:**
  1. **Sleep Regularity Index (`SRI`, range `0–100`):**

     $$\text{SRI} = -100 + \frac{200}{M(N - 1)} \sum_{j=1}^{N-1} \sum_{i=1}^{M} \delta\!\left(s_{i,j},\; s_{i,j+1}\right)$$

     where $\delta(s_{i,j}, s_{i,j+1}) = 1$ if epoch $i$ has the identical sleep/wake state at the exact same clock time on consecutive days $j$ and $j+1$, and $0$ otherwise (`unknown` epochs excluded from both numerator and denominator). Identical daily timing yields `SRI = 100`; random sleep/wake timing yields `0`. Unlike weekend/weekday splits, SRI requires no work-schedule labels.
  2. **Circular Social Jetlag & timing dispersion (`metadata`):**
     - **`social_jetlag_min`:** Minimum circular distance modulo 24h between the circular mean sleep midpoint ($\text{MS} = \text{sleep\_start} + \text{SPT}/2$) on **Sat–Sun** wake dates (Friday/Saturday nights) and **Mon–Fri** wake dates over the trailing 14 days.
     - **Circular population SD (`ddof = 0`)** of sleep onset and wake times in minutes over 7 days.
- **Guardrails:** `SRI` requires `≥ 4` consecutive day pairs with `≥ 80%` coverage; `social_jetlag_min` requires `≥ 2` weekday and `≥ 1` weekend main sleeps.

---

### 3.5 `baselines` — Zero-Leakage Dynamic Personal Baselines (`v1.0.0`)
- **Module:** `src/backend/app/analysis/baselines.py`
- **Inputs:** Historical daily series of `ln_rmssd`, `rhr`, `efficiency_spt`, `resp_rate`, and `skin_temp`.
- **Literature:** Plews et al. (2013), *Sports Medicine*, 43(9), 773–781.
- **Equations:**
  1. **EWMA on valid nights (half-life $H = 14$ valid nights, not calendar days):**

     $$\alpha = 1 - 2^{-1/14} \approx 0.0483$$

     To prevent cold-start initialization bias, the first `n ≤ 14` valid nights use the unweighted arithmetic mean; from the 15th valid night onward, the recursion updates as:

     $$\mu_n = \alpha \cdot x_n^{\text{wins}} + (1 - \alpha) \cdot \mu_{n-1}$$

  2. **Rolling MAD dispersion & `±3σ` Winsorization (strictly causal — zero data leakage):**
     For day $t$, both $\mu_{t-1}$ and $\hat{\sigma}_{t-1}$ are computed strictly from history through `t-1`:

     $$\hat{\sigma}_{t-1} = \max\!\left(\sigma_{\text{floor}},\; 1.4826 \cdot \text{MAD}(W_{t-1})\right)$$

     over a rolling window $W_{t-1}$ of the trailing `28–60` valid nights. Minimum dispersion floors prevent hyper-sensitive z-scores during low-variance streaks:
     - `ln_rmssd`: $\sigma_{\text{floor}} = 0.08$
     - `rhr`: $\sigma_{\text{floor}} = 1.5\text{ bpm}$
     - `efficiency_spt`: $\sigma_{\text{floor}} = 3.0\%$
     - `resp_rate`: $\sigma_{\text{floor}} = 0.5\text{ breaths/min}$
     - `skin_temp`: $\sigma_{\text{floor}} = 8.0\text{ ADC counts}$

     Before updating $\mu_n$, each observation is Winsorized to $[\mu_{n-1} - 3\hat{\sigma}_{n-1},\; \mu_{n-1} + 3\hat{\sigma}_{n-1}]$ so acute illness or single-night outliers cannot corrupt the long-term baseline.
  3. **Standardized deviation and staleness:**

     $$z_t = \frac{x_t - \mu_{t-1}}{\hat{\sigma}_{t-1}}$$

     If more than `10` calendar days elapse since the last valid night, `baseline_stale = true` is set without decaying $\mu$ toward zero.

---

### 3.6 `recovery` — Composite Readiness Score (`v1.0.0`)
- **Module:** `src/backend/app/analysis/recovery.py`
- **Inputs:** `ln_rmssd`, `rhr`, `tst_min`, `efficiency_spt`, `user_profile_history.sleep_target_min` (default `450 min`), and causal `baselines`.
- **Science vs. UX boundary:**
  - *Validated physiology:* Directional deviations of `ln(RMSSD)` (positive) and `RHR` (negative) from personal baseline, plus sleep adequacy. Note that `HRV` and `RHR` share partial vagal covariance rather than acting as strictly independent orthogonal axes.
  - *Tunable UX mapping:* Component weights and logistic 0–100 compression.
- **Equations:**
  1. **Clipped z-score components (`[-3, +3]`):**

     $$z_{\text{HRV}} = \text{clip}\!\left(+\frac{\ln\text{RMSSD} - \mu_{\ln\text{RMSSD}}}{\hat{\sigma}_{\ln\text{RMSSD}}},\; -3,\; +3\right), \qquad z_{\text{RHR}} = \text{clip}\!\left(-\frac{\text{RHR} - \mu_{\text{RHR}}}{\hat{\sigma}_{\text{RHR}}},\; -3,\; +3\right)$$

     $$z_{\text{dur}} = \text{clip}\!\left(\frac{\min(\text{TST},\; 1.15 \cdot T_{\text{target}}) - T_{\text{target}}}{60\text{ min}},\; -3,\; +1.2\right), \qquad z_{\text{eff}} = \text{clip}\!\left(\frac{\text{Eff}_{\text{SPT}} - \mu_{\text{Eff}}}{\hat{\sigma}_{\text{Eff}}},\; -3,\; +3\right)$$

     $$z_{\text{sleep}} = 0.70 \cdot z_{\text{dur}} + 0.30 \cdot z_{\text{eff}}$$

     Capping `TST` at `1.15 × T_target` prevents illness-induced hypersomnia from inflating Recovery. When no efficiency baseline is yet available, `z_sleep = z_dur`.
  2. **Weighted composite and logistic 0–100 scale:**

     $$Z = \frac{\sum_j w_j z_j}{\sum_j w_j}, \qquad \left(w_{\text{HRV}},\; w_{\text{RHR}},\; w_{\text{sleep}}\right) = \left(0.55,\; 0.20,\; 0.25\right)$$

     *(When respiratory rate matures past `≥ 14` stable nights in a future release, the candidate weight split is `0.55 / 0.20 / 0.20 / 0.05`.)*

     $$\text{Recovery} = \frac{100}{1 + e^{-1.6\,(Z + 0.20)}}$$

     - **Documented operating thresholds:**
       - Baseline neutral (`Z = 0`) → **`57.9%`** (upper-middle yellow)
       - **Green (`≥ 67%`):** $Z \ge +0.243$
       - **Yellow (`34–66%`):** $-0.615 \le Z < +0.243$
       - **Red (`< 34%`):** $Z < -0.615$
- **Guardrails:** Strictly `NULL` during cold-start (`< 4` valid nights).

---

### 3.7 `strain` & `hrr_zones` — Cardiovascular Load, Zones & Heart Rate Recovery (`v1.0.0`)
- **Modules:** `src/backend/app/analysis/strain.py`, `src/backend/app/analysis/workouts.py`
- **Inputs:** 1 Hz `hr_samples` (`worn = true`) over the Biometric Day or workout (`start_ts → end_ts` plus `180 s` post-workout), personalized `HRmax`, and `manual_workouts.recovery_protocol` (`active` | `passive` | `unknown`).
- **Literature:** Edwards (1993), *The Heart Rate Monitor Book*; Tanaka et al. (2001), *JACC*, 37(1), 153–156; Cole et al. (1999), *NEJM*, 341(18), 1351–1357; Shetler et al. (2001), *JACC*, 38(7), 1980–1987.
- **Equations:**
  1. **Personalized `HRmax` (upward-only auto-calibration):**
     Initialized from `user_profile_history.hrmax_override` when set, otherwise Tanaka's equation $\text{HR}_{\max} = 208 - 0.7 \times \text{age}$. Automatic updates are strictly **upward-only**:

     $$\text{HR}_{\max} = \max\!\left(\text{HR}_{\max,\text{current}},\; \text{HR}_{\text{peak\_confirmed}}\right)$$

     where `HR_peak_confirmed` is the maximum **30-second rolling median** HR observed during workouts and confirmed across at least **2 distinct sessions** (protecting zone thresholds from single-session optical motion spikes).
  2. **Edwards `%HRmax` TRIMP (independent of nocturnal RHR):**
     Zones are anchored to `%HRmax`: `<50%` (Z0, weight `0`), `50–60%` (Z1, `1`), `60–70%` (Z2, `2`), `70–80%` (Z3, `3`), `80–90%` (Z4, `4`), `≥90%` (Z5, `5`).

     $$\text{TRIMP} = \sum_{z=1}^{5} z \cdot \text{minutes}_z$$

  3. **Logarithmic 0–21 Strain compression (tunable UX heuristic):**

     $$\text{Strain} = \text{clip}\!\left(21 \cdot \frac{\ln(1 + \text{TRIMP} / 10)}{\ln(1 + T_{\text{ref}} / 10)},\; 0,\; 21\right), \qquad T_{\text{ref}} = 600$$

     Reference points at $T_{\text{ref}} = 600$: `TRIMP = 50` → `~9.1`, `TRIMP = 150` → `~14.1`, `TRIMP = 350` → `~18.3`, `TRIMP ≥ 600` saturates at `21.0`. `T_ref` can be explored against personal 99th-percentile load in Lab simulations.
  4. **Workout zones, high-intensity time, and peak-anchored `HRR1` / `HRR2`:**
     - `zone_time_pct`: Percentage distribution across Z0–Z5 summing to `100%`.
     - `metadata.time_above_85_hrmax_s`: Total workout seconds with $\text{HR}_t \ge 0.85 \cdot \text{HR}_{\max}$.
     - **Robust `HR_peak_end` anchoring:** Within the final `120 s` of a workout (`[end_ts − 120 s, end_ts]`), locate $t_{\text{peak}}$ maximizing the **10-second rolling median** HR ($\text{HR}_{\text{peak\_end}}$). This removes sensitivity to delayed manual stop taps.

     $$\text{HRR}_1 = \text{HR}_{\text{peak\_end}} - \text{median}\!\left(\text{HR}[t_{\text{peak}} + 55\text{ s},\; t_{\text{peak}} + 65\text{ s}]\right)$$

     $$\text{HRR}_2 = \text{HR}_{\text{peak\_end}} - \text{median}\!\left(\text{HR}[t_{\text{peak}} + 115\text{ s},\; t_{\text{peak}} + 125\text{ s}]\right)$$

- **Guardrails:** `HRR1`/`HRR2` require $\text{HR}_{\text{peak\_end}} \ge 0.65 \cdot \text{HR}_{\max}$ and `≥ 70%` post-peak HR coverage, and should only be compared longitudinally within the same `recovery_protocol` (`active` vs. `passive`).

---

### 3.8 `hybrid_load` — Integrated Cardio + Session-RPE Internal Load (`v1.0.0`)
- **Module:** `src/backend/app/analysis/workouts.py`
- **Inputs:** Non-workout `TRIMP`, per-workout `TRIMP_k`, and `manual_workouts` (`start_ts`, `end_ts`, `srpe` on 1–10 scale).
- **Literature:** Foster et al. (2001), *J. Strength Cond. Res.*, 15(1), 109–115 (`sRPE_Load = sRPE × duration_min` in AU).
- **Equation:**

  $$\text{sRPE\_Load}_k = \text{sRPE}_k \times \text{duration\_min}_k$$

  $$\text{Hybrid\_Load}_{\text{day}} = \text{TRIMP}_{\text{non\_workout}} + \sum_{k} \max\!\left(\text{TRIMP}_k,\; c \cdot \text{sRPE\_Load}_k\right), \qquad c = \frac{1}{3}$$

  Taking the per-workout maximum avoids double-counting while capturing neuromuscular stress during modalities where heart rate under-represents total load:
  - *Strength session (60 min, `TRIMP = 45`, `sRPE = 7` → `420 AU`):* `c · 420 = 140 > 45` → contributes `140`.
  - *High-intensity intervals (40 min, `TRIMP = 145`, `sRPE = 8` → `320 AU`):* `145 > 106.7` → measured cardio `145` dominates.
  - *Intermittent racquet/field sport (75 min, `TRIMP = 160`, `sRPE = 7` → `525 AU`):* `175 > 160` → modest neuromuscular lift to `175`.
  - *Unrated walk (`sRPE = NULL`, `TRIMP = 55`):* unchanged at `55`.

  `strain` (0–21) always remains pure cardiovascular load; `trimp`, `srpe_load_au`, and `hybrid_load` are persisted as separate columns.

---

### 3.9 `resp_rate` — Nocturnal Respiratory Rate via RSA / Lomb-Scargle (`v1.1.0-rc1`)
- **Module:** `src/backend/app/analysis/resp_rate.py`
- **Inputs:** `rr_intervals` and `hr_samples` over main sleep `SPT` (`worn = true`), reusing `segment_contiguous_rr` and `clean_rr_segment_kubios` from `hrv.py`.
- **Signal Processing Rationale:** Packet-level characterization of raw historical telemetry shows that the strap's onboard respiration register behaves as a binary nocturnal spot-check status flag rather than a continuous breaths-per-minute channel. OpenStrap therefore derives nocturnal respiratory rate directly from **Respiratory Sinus Arrhythmia (RSA)** encoded in beat-to-beat RR intervals (ECG/PPG-Derived Respiration, EDR).
- **Literature:** Scargle (1982), *ApJ*, 263, 835–853; Task Force ESC/NASPE (1996); Schäfer & Vagedes (2013), *Int. J. Cardiol.*, 166(1), 15–29; Charlton et al. (2016), *Physiol. Meas.*, 37(4), 610–626; Charlton et al. (2018), *IEEE Rev. Biomed. Eng.*, 11, 2–20.
- **Algorithm:**
  1. **Sliding contiguous windows:** Advance a $W = 90\text{ s}$ window in `30 s` steps across main sleep `SPT`. Retain windows with `≥ 70%` valid HR (`≥ 63 s`) and a Kubios-cleaned contiguous RR segment of `≥ 45` beats (`≥ 45 s` effective span).
  2. **Polynomial detrending & pure-NumPy Lomb-Scargle periodogram:**
     Compute cumulative beat times $t_k = \sum_{j=1}^k \text{RR}_j / 1000$ and subtract a degree-2 polynomial trend to suppress VLF/LF drift (`< 0.15 Hz`, including Mayer waves). Evaluate the irregularly sampled Lomb-Scargle power spectrum $P_w(f)$ over the respiratory HF band $f \in [0.15,\; 0.45]\text{ Hz}$ (`9–27` breaths/min, `151` frequency bins at `0.002 Hz` = `0.12` breaths/min resolution).
  3. **Spectral SNR gate and nocturnal median:**

     $$\text{SNR}_w = \frac{\max_{f \in [0.15, 0.45]} P_w(f)}{\text{median}_{f \in [0.15, 0.45]} P_w(f)}, \qquad f_w^* = \arg\max_{f \in [0.15, 0.45]} P_w(f)$$

     $$\text{RespRate}_{\text{night}} = \text{median}_{w : \text{SNR}_w \ge 3.0}\!\left(60 \cdot f_w^*\right)$$

     Windows with $\text{SNR}_w < 3.0$ are discarded. `resp_rate_iqr_bpm` and `resp_rate_valid_windows` are saved in `metadata`, and a personal baseline is maintained in `derived_baselines` (`σ_floor = 0.5` breaths/min).
- **Guardrails:** Requires `≥ 10` valid windows per night; otherwise `NULL`. Theoretical Nyquist upper bound $\text{RespRate} < \text{HR}/2$ applies.

---

### 3.10 `skin_temp` — Nocturnal Relative Skin Temperature Deviation (`v1.1.0-rc1`)
- **Module:** `src/backend/app/analysis/skin_temp.py`
- **Inputs:** 1 Hz raw ADC `skin_temp_samples` during main sleep (`sleep_start + 30 min → sleep_end`, `worn = true`).
- **Literature:** Kräuchi & Wirz-Justice (1994), *Am. J. Physiol.*, 267(3), R819–R829; Sarabia et al. (2008), *Physiol. Behav.*, 95(4), 570–580; Maijala et al. (2019), *BMC Women's Health*, 19, 150; Smarr et al. (2020), *Scientific Reports*, 10, 21640.
- **Unit Honesty & Equation:**
  Because the raw strap thermistor channel is an uncalibrated integer ADC count without a verified transfer curve to `°C`, OpenStrap intentionally leaves `skin_temp_dev_c = NULL` and exposes a **relative normalized deviation (`skin_temp_dev_z`)**:
  1. Discard the initial `30 min` after `sleep_start` (post-onset peripheral vasodilation transient) and any epochs with `worn = false` or `skin_temp_raw ≤ 0`.
  2. Compute the robust nocturnal median $T_{\text{night}} = \text{median}(T_{\text{raw}})$ (resilient to brief arm-outside-blanket drops), storing `skin_temp_raw_night`, `skin_temp_p75_raw`, and `skin_temp_iqr_raw` in `metadata`.
  3. Normalize against the causal EWMA±MAD baseline (`H = 14` valid nights, `±3σ` Winsorization, `σ_floor = 8.0` ADC counts):

     $$z_{\text{temp}, t} = \frac{T_{\text{night}, t} - \mu_{t-1}}{\hat{\sigma}_{t-1}}$$

- **Guardrails:** Requires `≥ 60 min` (`≥ 3,600` valid samples) after the 30-minute transient and obeys global cold-start (`< 4` valid nights → `NULL`).

---

### 3.11 `calories` — 24-Hour & Workout Energy Expenditure (`v1.1.0-rc1`)
- **Module:** `src/backend/app/analysis/calories.py`
- **Inputs:** 1 Hz `hr_samples` (`worn = true`), main sleep sessions, `manual_workouts` (`category`, `start_ts`, `end_ts`, `srpe`), personalized `HRmax`, and `user_profile_history` (`weight_kg`, `height_cm`, `birth_date`, `sex`).
- **Literature:** Mifflin et al. (1990), *Am. J. Clin. Nutr.*, 51(2), 241–247; Spurr et al. (1988), *Am. J. Clin. Nutr.*, 48(3), 552–559; Ceesay et al. (1989), *Br. J. Nutr.*, 61(2), 175–186; Keytel et al. (2005), *J. Sports Sci.*, 23(3), 289–297; Herrmann et al. (2024), *J. Sport Health Sci.*, 13(1), 6–12 (2024 Adult Compendium).
- **Equations:**
  1. **Basal Metabolic Rate (Mifflin–St Jeor):**

     $$\text{BMR}_{\text{day}} = 10 W + 6.25 H - 5 A + s, \qquad s = \begin{cases} +5 & \text{M} \\ -161 & \text{F} \\ -78 & \text{unspecified} \end{cases}, \qquad \text{BMR}_{\min} = \frac{\text{BMR}_{\text{day}}}{1440}$$

     with weight $W$ in kg, height $H$ in cm, and age $A$ in years.
  2. **Continuous Flex-HR → Keytel(`HRmax`) Ramp (anti-step model):**
     Direct application of Keytel (2005) just above the sedentary threshold introduces an artificial ~5 MET jump because Keytel was fitted to submaximal/vigorous exercise (`110–185 bpm`). OpenStrap anchors the lower hinge at $\text{HR}_{\text{flex}} = 0.50 \cdot \text{HR}_{\max}$ (aligned with Z1) and interpolates linearly to Keytel evaluated at $\text{HR}_{\max}$:
     - Sleep rate: $\text{EE}_{\text{sleep}} = 0.95 \cdot \text{BMR}_{\min}$
     - Sedentary awake rate ($\text{HR} \le \text{HR}_{\text{flex}}$): $\text{EE}_{\text{sed}} = 1.15 \cdot \text{BMR}_{\min}$
     - Upper aerobic anchor $\text{EE}_{\max} = \text{Keytel}(\text{HR}_{\max}, W, A, \text{sex})$ in kcal/min:
       - Male: $(-55.0969 + 0.6309\,\text{HR}_{\max} + 0.1988\,W + 0.2017\,A) / 4.184$
       - Female: $(-20.4022 + 0.4472\,\text{HR}_{\max} - 0.1263\,W + 0.0740\,A) / 4.184$
     - Awake active seconds ($\text{HR} > \text{HR}_{\text{flex}}$):

     $$\text{EE}_{\min}(\text{HR}) = \text{EE}_{\text{sed}} + \text{clip}\!\left(\frac{\text{HR} - \text{HR}_{\text{flex}}}{\text{HR}_{\max} - \text{HR}_{\text{flex}}},\; 0,\; 1\right) \cdot \left(\text{EE}_{\max} - \text{EE}_{\text{sed}}\right)$$

     Missing (`unknown`) or non-wear (`worn = false`) seconds are imputed at pure $\text{BMR}_{\min}$ (never `0 kcal`).
  3. **Workout expenditure (inclusive of BMR, zero double-counting in 24h TEE):**
     - **Aerobic/intermittent categories** (`padel`, `cycling`, `running`, `hiit`, `walking`, `other`): integrate $\text{EE}_{\min}(\text{HR})$ across valid workout seconds (rescaled to total duration if HR coverage `≥ 50%`), falling back to 2024 Compendium MET values (`padel = 6.5`, `cycling = 6.8`, `running = 8.3`, `hiit = 7.5`, `walking = 3.8`, `other = 4.0`) if coverage `< 50%`.
     - **Resistance (`strength`) & `mobility`:** use the 2024 Adult Compendium ($\text{kcal}_{\text{tot}} = \text{MET} \cdot W \cdot \text{hours}$) to avoid sympathetic pressor distortion of HR during sets:
       - `strength`: `3.8 MET` when `sRPE` is absent; when `sRPE ∈ [1, 10]` is logged, $\text{MET} = 3.0 + 0.25 \cdot (\text{sRPE} - 1)$ (`3.0–5.25 MET`).
       - `mobility`: `2.3 MET` (Compendium code `02101`).
  4. **Daily 24-hour aggregation:** Non-overlapping union over the local calendar day (workout seconds use workout energy; remaining seconds use sleep, sedentary, active ramp, or BMR imputation). `calories_bmr_kcal`, `calories_active_kcal` (`TEE − BMR`), `calories_workouts_kcal`, and `calories_coverage_pct` are persisted in `metadata`.
- **Guardrails:** Returns `NULL` if `weight_kg`, `height_cm`, or `birth_date` is missing from `user_profile_history`.

---

### 3.12 `hybrid_steps` — CoreMotion Primary + Gated Wrist Auxiliary (`v1.1.0-rc1`)
- **Module:** `src/backend/app/analysis/steps.py`
- **Inputs:** `ios_pedometer_buckets` (`start_ts`, `end_ts`, `steps`, `distance_m`, `source`), 1 Hz `gravity_samples`, 1 Hz `hr_samples` (`worn = true`), sleep sessions, `manual_workouts`, and `HRmax`.
- **Literature & Physical Constraint:** Case et al. (2015), *JAMA*, 313(6), 625–626; Duncan et al. (2018), *JMIR mHealth uHealth*, 6(2), e41. By the **Nyquist–Shannon sampling theorem**, human walking (`1.5–2.2 Hz`) and running (`2.5–3.5 Hz`) cadences exceed the `0.5 Hz` Nyquist frequency of 1 Hz strap accelerometer telemetry. The wrist strap therefore **cannot count individual steps**; it is used solely as a conservative auxiliary estimator when the phone is confirmed stationary.
- **Fusion Rules (Local Calendar Day `00:00 → 24:00`):**
  1. **Aligned 15-minute `CoreMotion` buckets (including explicit `0`-step buckets):** The iOS client uploads completed `900 s` `CMPedometer` intervals even when `steps = 0` (`96` buckets/day). This unambiguously distinguishes a **confirmed stationary phone** (bucket present with `steps == 0`, e.g., phone in a gym bag during court sports) from an **unsynced gap** (bucket absent, where wrist estimation is never applied).
  2. **Strict `CoreMotion` priority (zero double-counting by construction):** For every bucket $b$ with $\text{steps}_{\text{CM}, b} > 0$:

     $$\text{steps}_b = \text{steps}_{\text{CM}, b}, \qquad \text{steps}_{\text{aux}, b} = 0$$

  3. **Conservative wrist auxiliary estimation (only on present buckets with `steps_coremotion == 0`):**
     An awake, `worn = true` minute $m$ outside non-locomotor workouts (`strength`, `cycling`, `mobility`) qualifies as sustained locomotion only when **both** gates pass:
     - **Flex-HR cardiac gate:** $\text{HR}_m \ge 0.50 \cdot \text{HR}_{\max}$ (rejects desk work, cooking, driving, and low-effort arm gestures).
     - **Wrist motion gate:** $\text{median}_{t \in m}\!\left(\|\mathbf{g}(t) - \mathbf{g}(t-1)\|\right) \ge 0.20\,g$ (rejects stationary cycling, driving, and most unlogged resistance sets).

     Auxiliary estimation activates for bucket $b$ only if it contains at least **`3` consecutive qualified minutes**, applying conservative cadences: `105 steps/min` inside `walking`/`running` workouts, and `90 steps/min` inside `padel`/`hiit` or unstructured phone-free locomotion.
  4. **Daily total & transparency:**

     $$\text{Hybrid\_Steps}_{\text{day}} = \sum_b \text{steps}_{\text{CM}, b} + \sum_b \text{steps}_{\text{aux}, b}$$

     If a calendar day has zero rows in `ios_pedometer_buckets`, `hybrid_steps` returns `NULL` (1 Hz wrist motion is never presented as a standalone pedometer). `steps_coremotion`, `steps_whoop_aux`, `distance_m_coremotion`, `pedometer_buckets_count`, and `steps_source_mode` (`"coremotion_only"` | `"hybrid"` | `"none"`) are saved in `metadata`.

---

### 3.13 `spo2` — Nocturnal Oxygen Saturation *(Observational Only)* (`v1.1.0-rc1`)
- **Module:** `src/backend/app/analysis/spo2.py`
- **Inputs:** `spo2_samples.raw_spo2_u86` extracted from nocturnal spot-check burst trailers within main sleep `SPT` (`worn = true`).
- **Literature:** Mannheimer (2007), *Anesth. Analg.*, 105(6), S10–S17; Lauterbach et al. (2020); Pipek et al. (2021) (typical wrist reflective PPG RMSE `1.5–3%` vs. fingertip reference).
- **Algorithm:**
  1. **Burst segmentation:** Samples separated by `> 60 s` define discrete nocturnal spot-check bursts (typically ~29 s bursts spaced ~19 min apart).
  2. **Acquisition bitmask rejection & two-level median:** The initial ~5–8 s of each burst emit optical lock status bitmasks (e.g., `2, 8, 16, 32, 128, 144, 160`) before converging to integer saturation readings in `[85, 100]`. Only readings satisfying `85 ≤ raw_spo2_u86 ≤ 100` are retained.
  3. A burst $b$ is valid if it contains `≥ 5` readings in `[85, 100]`, yielding $S_b = \text{median}_{i \in b}(\text{raw\_spo2\_u86}_i)$. The nightly estimate requires `≥ 5` valid bursts (otherwise `NULL`):

     $$\text{SpO2}_{\text{night}} = \text{median}_{b}\!\left(S_b\right)$$

     `metadata` records `spo2_p10_pct`, `spo2_valid_bursts`, `spo2_total_bursts`, and `spo2_status = "observational_unvalidated"`.
- **Surface Restriction:** Confined strictly to **Lab** and **Export** views until validated against an external medical-grade fingertip pulse oximeter.

---

## 4. Validation & Known Limitations

OpenStrap prioritizes scientific honesty over opaque scoring. Engineers and researchers evaluating or extending this engine should account for the following boundaries:

1. **No EEG / Polysomnography Ground Truth for Sleep Stages:** Wrist actigraphy combined with PPG HR/HRV yields reliable macro-architecture (`SPT`, `TST`, sleep/wake timing, `WASO`), whereas 4-class `Deep` / `REM` / `Light` separation from the wrist carries an inherent theoretical agreement ceiling of ~65–75% versus PSG. Stage percentages should be interpreted across multi-week trends rather than single nights.
2. **Unvalidated Observational SpO2:** Nocturnal `spo2` is derived from intermittent ~20–25 spot-check bursts per night without external fingertip oximeter calibration. It is **not** capable of detecting transient hypoxic desaturations or screening for sleep apnea, and is withheld from daily consumer summaries.
3. **No $\dot{V}O_{2\max}$ Estimation:** Estimating maximal oxygen uptake from submaximal wrist PPG without standardized pace/power calibration or maximal graded testing introduces high individual variance. OpenStrap intentionally excludes `VO2max` until a validated protocol-backed specification is approved.
4. **Optical Wrist PPG Response Lag:** 1 Hz wrist photoplethysmography exhibits a ~3–8 s hemodynamic and smoothing lag relative to chest-strap ECG. This affects absolute `HRR1`/`HRR2` values and abrupt high-intensity interval transitions; `HRR` trends must be compared within consistent `recovery_protocol` (`active` vs. `passive`) and identical sensor placement.
5. **Energy Expenditure Uncertainty (`±15–25%`):** Without measured body composition, resting metabolic testing, or laboratory $\dot{V}O_{2\max}$, HR- and Compendium-based calorie estimates carry an intrinsic `±15–25%` margin relative to indirect calorimetry or doubly labeled water, and HR-driven active expenditure can be transiently elevated by heat, dehydration, caffeine, or emotional stress.
6. **1 Hz Accelerometer Nyquist Limit for Locomotion:** Because 1 Hz gravity telemetry cannot resolve `1.5–3.5 Hz` footfalls, `hybrid_steps` relies on smartphone `CMPedometer` as ground truth and treats wrist-derived steps strictly as a conservative, dual-gated backfill during confirmed stationary-phone windows.
7. **Environmental Sensitivity of Peripheral Skin Temperature:** Distal wrist thermistor readings are modulated by ambient room temperature and bedding microclimate. Causal EWMA baselines absorb slow seasonal drift, while acute multi-sigma excursions should be corroborated alongside `RHR`, `HRV`, and `resp_rate`.
8. **Heuristic Parameters:** Recovery weights (`0.55 / 0.20 / 0.25`), logistic slope/offset (`1.6`, `+0.20`), Strain reference load (`T_ref = 600`), and hybrid sRPE scaling (`c = 1/3`) are transparent, tunable UX mappings separated from raw physiological quantities (`ln_rmssd`, `rhr`, `trimp`, `srpe_load_au`) so researchers can inspect or re-parameterize them directly in the Lab simulator.
