/**
 * Runtime CSS custom property reader for canvas renderers (ECharts).
 * Single source of truth remains `src/web/src/styles/tokens.css` (generated from `design/tokens.json`).
 */

export function getCssToken(name: string, fallback = 'transparent'): string {
  if (typeof window === 'undefined' || typeof document === 'undefined') {
    return fallback;
  }
  const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return value || fallback;
}

export interface ChartTheme {
  bgCanvas: string;
  bgCanvasTop: string;
  bgCanvasBottom: string;
  bgSurface: string;
  bgSurfaceElevated: string;
  bgSurfaceSubtle: string;
  bgElevated: string;
  bgInteractive: string;
  borderSubtle: string;
  borderDefault: string;
  borderStrong: string;
  textPrimary: string;
  textSecondary: string;
  textTertiary: string;
  textMuted: string;
  recoveryHigh: string;
  recoveryMid: string;
  recoveryLow: string;
  recoveryCalibrating: string;
  pillarStrain: string;
  pillarSleep: string;
  pillarHrv: string;
  accentTeal: string;
  accentTealSoft: string;
  accentTealBorder: string;
  accentRecoveryBlue: string;
  sleepDeep: string;
  sleepRem: string;
  sleepLight: string;
  sleepWake: string;
  sleepUnknown: string;
  zoneZ1: string;
  zoneZ2: string;
  zoneZ3: string;
  zoneZ4: string;
  zoneZ5: string;
  chartGridline: string;
  chartBaselineBand: string;
  chartRingTrack: string;
  fontSans: string;
  fontDisplay: string;
  fontNumeric: string;
  fontMono: string;
}

export function readChartTheme(): ChartTheme {
  return {
    bgCanvas: getCssToken('--color-bg-canvas', '#101518'),
    bgCanvasTop: getCssToken('--color-bg-canvas-top', '#283339'),
    bgCanvasBottom: getCssToken('--color-bg-canvas-bottom', '#101518'),
    bgSurface: getCssToken('--color-bg-surface', '#171E23'),
    bgSurfaceElevated: getCssToken('--color-bg-surface-elevated', '#1F272D'),
    bgSurfaceSubtle: getCssToken('--color-bg-surface-subtle', '#283239'),
    bgElevated: getCssToken('--color-bg-surface-elevated', '#1F272D'),
    bgInteractive: getCssToken('--color-bg-surface-subtle', '#283239'),
    borderSubtle: getCssToken('--color-border-subtle', 'rgba(255, 255, 255, 0.06)'),
    borderDefault: getCssToken('--color-border-default', 'rgba(255, 255, 255, 0.09)'),
    borderStrong: getCssToken('--color-border-strong', 'rgba(255, 255, 255, 0.14)'),
    textPrimary: getCssToken('--color-text-primary', '#FFFFFF'),
    textSecondary: getCssToken('--color-text-secondary', '#A3B1BA'),
    textTertiary: getCssToken('--color-text-tertiary', '#6E7E88'),
    textMuted: getCssToken('--color-text-tertiary', '#6E7E88'),
    recoveryHigh: getCssToken('--color-recovery-high', '#16EC06'),
    recoveryMid: getCssToken('--color-recovery-mid', '#FFDE00'),
    recoveryLow: getCssToken('--color-recovery-low', '#FF0026'),
    recoveryCalibrating: getCssToken('--color-recovery-calibrating', '#5A6572'),
    pillarStrain: getCssToken('--color-pillar-strain', '#0093E7'),
    pillarSleep: getCssToken('--color-pillar-sleep', '#7BA1BB'),
    pillarHrv: getCssToken('--color-pillar-hrv', '#00F19F'),
    accentTeal: getCssToken('--color-accent-teal', '#00F19F'),
    accentTealSoft: getCssToken('--color-accent-teal-soft', 'rgba(0, 241, 159, 0.12)'),
    accentTealBorder: getCssToken('--color-accent-teal-border', 'rgba(0, 241, 159, 0.24)'),
    accentRecoveryBlue: getCssToken('--color-accent-recovery-blue', '#67AEE6'),
    sleepDeep: getCssToken('--color-sleep-deep', '#6E56CF'),
    sleepRem: getCssToken('--color-sleep-rem', '#00C4B4'),
    sleepLight: getCssToken('--color-sleep-light', '#7BA1BB'),
    sleepWake: getCssToken('--color-sleep-wake', '#E59535'),
    sleepUnknown: getCssToken('--color-sleep-unknown', 'rgba(255, 255, 255, 0.06)'),
    zoneZ1: getCssToken('--color-zone-z1', '#A3B1BA'),
    zoneZ2: getCssToken('--color-zone-z2', '#0093E7'),
    zoneZ3: getCssToken('--color-zone-z3', '#16EC06'),
    zoneZ4: getCssToken('--color-zone-z4', '#FFDE00'),
    zoneZ5: getCssToken('--color-zone-z5', '#FF0026'),
    chartGridline: getCssToken('--color-chart-gridline', 'rgba(255, 255, 255, 0.06)'),
    chartBaselineBand: getCssToken('--color-chart-baseline-band', 'rgba(255, 255, 255, 0.06)'),
    chartRingTrack: getCssToken('--color-chart-ring-track', 'rgba(255, 255, 255, 0.08)'),
    fontSans: getCssToken('--font-family-sans', '"Plus Jakarta Sans", system-ui, sans-serif'),
    fontDisplay: getCssToken('--font-family-display', '"D-DIN", "Plus Jakarta Sans", sans-serif'),
    fontNumeric: getCssToken('--font-family-numeric', '"D-DIN", "Plus Jakarta Sans", monospace'),
    fontMono: getCssToken('--font-family-numeric', '"D-DIN", "Plus Jakarta Sans", monospace'),
  };
}
