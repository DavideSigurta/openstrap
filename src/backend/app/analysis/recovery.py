"""Recovery score (0–100) composite UX mapping (`v1.0.0`).

Wave A weights: 0.55 HRV (`ln_rmssd`) / 0.20 RHR (inverted) / 0.25 Sleep (`70% TST vs target + 30% Eff vs baseline`).
Each individual `z_j` is clipped to `[-3, +3]`.
Logistic mapping: `100 / (1 + exp(-1.6 * (Z + 0.20)))`:
- `Z = 0` → `57.9%`
- Green (`>= 67%`): `Z >= +0.243`
- Yellow (`34..66%`): `-0.615 <= Z < +0.243`
- Red (`< 34%`): `Z < -0.615`
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import numpy as np


@dataclass(frozen=True)
class RecoveryResult:
    score: float | None
    band: str | None  # "green" | "yellow" | "red" | None
    composite_z: float | None
    z_hrv: float | None
    z_rhr: float | None
    z_sleep: float | None


def compute_recovery(
    z_hrv_raw: float | None,
    z_rhr_raw: float | None,
    tst_min: float | None,
    sleep_target_min: float = 450.0,
    z_eff_raw: float | None = None,
    calibrating: bool = False,
    k: float = 1.6,
    z0: float = -0.20,
    weight_hrv: float = 0.55,
    weight_rhr: float = 0.20,
    weight_sleep: float = 0.25,
) -> RecoveryResult:
    """Compute Wave A Recovery score (0–100). Returns NULL during Cold-Start."""
    if calibrating:
        return RecoveryResult(None, None, None, None, None, None)

    z_hrv = float(np.clip(z_hrv_raw, -3.0, 3.0)) if z_hrv_raw is not None else None
    z_rhr = float(np.clip(-z_rhr_raw, -3.0, 3.0)) if z_rhr_raw is not None else None

    z_sleep: float | None = None
    if tst_min is not None and sleep_target_min > 0:
        capped_tst = min(tst_min, 1.15 * sleep_target_min)
        z_dur = float(np.clip((capped_tst - sleep_target_min) / 60.0, -3.0, 1.2))
        if z_eff_raw is not None:
            z_eff = float(np.clip(z_eff_raw, -3.0, 3.0))
            z_sleep = float(np.clip(0.70 * z_dur + 0.30 * z_eff, -3.0, 3.0))
        else:
            z_sleep = z_dur

    terms: list[tuple[float, float]] = []
    if z_hrv is not None:
        terms.append((weight_hrv, z_hrv))
    if z_rhr is not None:
        terms.append((weight_rhr, z_rhr))
    if z_sleep is not None:
        terms.append((weight_sleep, z_sleep))

    # Require at least HRV or RHR so we never fabricate a recovery from sleep duration alone
    if z_hrv is None and z_rhr is None:
        return RecoveryResult(None, None, None, z_hrv, z_rhr, z_sleep)

    w_sum = sum(w for w, _ in terms)
    if w_sum <= 0.0:
        return RecoveryResult(None, None, None, z_hrv, z_rhr, z_sleep)
    composite_z = sum(w * z for w, z in terms) / w_sum
    score = 100.0 / (1.0 + math.exp(-k * (composite_z - z0)))

    # Classify using half-up rounded integer percentage so displayed `67%` is always green
    # and displayed `34%` is always yellow (matches UI `Math.round(score)`).
    display_pct = int(math.floor(score + 0.5))
    if display_pct >= 67:
        band = "green"
    elif display_pct >= 34:
        band = "yellow"
    else:
        band = "red"

    return RecoveryResult(
        score=float(score),
        band=band,
        composite_z=float(composite_z),
        z_hrv=z_hrv,
        z_rhr=z_rhr,
        z_sleep=z_sleep,
    )
