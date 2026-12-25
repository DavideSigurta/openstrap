import type { BaselineItemResponse, DailyMetricsItemResponse } from '../api/types';
import type { IntlLocale, Locale } from './i18n';

const DEFAULT_INTL_LOCALE: IntlLocale = 'en-US';

interface DateFormatters {
  short: Intl.DateTimeFormat;
  medium: Intl.DateTimeFormat;
  full: Intl.DateTimeFormat;
  time24: Intl.DateTimeFormat;
  dateTime: Intl.DateTimeFormat;
}

const dateFormatterCache = new Map<string, DateFormatters>();

function getDateFormatters(intlLocale: string = DEFAULT_INTL_LOCALE): DateFormatters {
  const existing = dateFormatterCache.get(intlLocale);
  if (existing) return existing;

  const created: DateFormatters = {
    short: new Intl.DateTimeFormat(intlLocale, { day: 'numeric', month: 'short' }),
    medium: new Intl.DateTimeFormat(intlLocale, { weekday: 'short', day: 'numeric', month: 'short' }),
    full: new Intl.DateTimeFormat(intlLocale, {
      weekday: 'long',
      day: 'numeric',
      month: 'long',
      year: 'numeric',
    }),
    time24: new Intl.DateTimeFormat(intlLocale, {
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
    }),
    dateTime: new Intl.DateTimeFormat(intlLocale, {
      day: 'numeric',
      month: 'short',
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
    }),
  };
  dateFormatterCache.set(intlLocale, created);
  return created;
}

const numberFormatterCache = new Map<string, Intl.NumberFormat>();

function getNumberFormatter(intlLocale: string, decimals: number): Intl.NumberFormat {
  const key = `${intlLocale}:${decimals}`;
  const existing = numberFormatterCache.get(key);
  if (existing) return existing;

  const created = new Intl.NumberFormat(intlLocale, {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
  numberFormatterCache.set(key, created);
  return created;
}

export function isFiniteNumber(value: number | null | undefined): value is number {
  return typeof value === 'number' && Number.isFinite(value);
}

export function parseIsoDay(isoDay: string): Date {
  const parts = isoDay.split('-').map((p) => Number(p));
  const year = parts[0] ?? 1970;
  const month = (parts[1] ?? 1) - 1;
  const day = parts[2] ?? 1;
  return new Date(year, month, day, 12, 0, 0);
}

export function toIsoDay(d: Date): string {
  const year = d.getFullYear();
  const month = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${year}-${month}-${day}`;
}

export function shiftIsoDay(isoDay: string, deltaDays: number): string {
  const dt = parseIsoDay(isoDay);
  dt.setDate(dt.getDate() + deltaDays);
  return toIsoDay(dt);
}

/**
 * Inclusive calendar day count between two `YYYY-MM-DD` strings using UTC date math (DST-safe).
 */
export function daysBetweenIsoInclusive(startDay: string, endDay: string): number {
  const s = startDay.split('-').map((p) => Number(p));
  const e = endDay.split('-').map((p) => Number(p));
  const startUtc = Date.UTC(s[0] ?? 1970, (s[1] ?? 1) - 1, s[2] ?? 1);
  const endUtc = Date.UTC(e[0] ?? 1970, (e[1] ?? 1) - 1, e[2] ?? 1);
  return Math.round((endUtc - startUtc) / 86_400_000) + 1;
}

/**
 * Format a local `Date` as a timezone-aware ISO-8601 string (e.g. `2026-04-12T18:30:00+02:00`)
 * together with `tz_offset_min` matching backend sign convention (CET = +60, CEST = +120).
 */
export function toLocalAwareIso(date: Date): { iso: string; tzOffsetMin: number } {
  const tzOffsetMin = -date.getTimezoneOffset();
  const sign = tzOffsetMin >= 0 ? '+' : '-';
  const absMin = Math.abs(tzOffsetMin);
  const offH = String(Math.floor(absMin / 60)).padStart(2, '0');
  const offM = String(absMin % 60).padStart(2, '0');
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, '0');
  const day = String(date.getDate()).padStart(2, '0');
  const hours = String(date.getHours()).padStart(2, '0');
  const mins = String(date.getMinutes()).padStart(2, '0');
  const secs = String(date.getSeconds()).padStart(2, '0');
  return {
    iso: `${year}-${month}-${day}T${hours}:${mins}:${secs}${sign}${offH}:${offM}`,
    tzOffsetMin,
  };
}

export function toLocalTimeInputValue(date: Date): string {
  const hours = String(date.getHours()).padStart(2, '0');
  const mins = String(date.getMinutes()).padStart(2, '0');
  return `${hours}:${mins}`;
}

export function formatElapsedClock(totalSeconds: number): string {
  if (!Number.isFinite(totalSeconds)) return '--';
  const sign = totalSeconds < 0 ? '−' : '';
  const abs = Math.round(Math.abs(totalSeconds));
  const h = Math.floor(abs / 3600);
  const m = Math.floor((abs % 3600) / 60);
  const s = abs % 60;
  if (h > 0) {
    return `${sign}${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
  }
  return `${sign}${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

export function formatDateShort(
  isoDay: string | null | undefined,
  intlLocale: string = DEFAULT_INTL_LOCALE,
): string {
  if (!isoDay) return '--';
  return getDateFormatters(intlLocale).short.format(parseIsoDay(isoDay));
}

export function formatDateMedium(
  isoDay: string | null | undefined,
  intlLocale: string = DEFAULT_INTL_LOCALE,
): string {
  if (!isoDay) return '--';
  return getDateFormatters(intlLocale).medium.format(parseIsoDay(isoDay));
}

export function formatDateFull(
  isoDay: string | null | undefined,
  intlLocale: string = DEFAULT_INTL_LOCALE,
): string {
  if (!isoDay) return '--';
  const formatted = getDateFormatters(intlLocale).full.format(parseIsoDay(isoDay));
  return formatted.charAt(0).toUpperCase() + formatted.slice(1);
}

export function formatTime24(
  isoTs: string | number | null | undefined,
  intlLocale: string = DEFAULT_INTL_LOCALE,
): string {
  if (isoTs === null || isoTs === undefined) return '--';
  const dt = typeof isoTs === 'number' ? new Date(isoTs) : new Date(isoTs);
  if (Number.isNaN(dt.getTime())) return '--';
  return getDateFormatters(intlLocale).time24.format(dt);
}

export function formatDateTime24(
  isoTs: string | null | undefined,
  intlLocale: string = DEFAULT_INTL_LOCALE,
): string {
  if (!isoTs) return '--';
  const dt = new Date(isoTs);
  if (Number.isNaN(dt.getTime())) return '--';
  return getDateFormatters(intlLocale).dateTime.format(dt);
}

export function formatNumber(
  value: number | null | undefined,
  decimals = 0,
  intlLocale: string = DEFAULT_INTL_LOCALE,
): string {
  if (!isFiniteNumber(value)) return '--';
  return getNumberFormatter(intlLocale, decimals).format(value);
}

export function formatPct(
  value: number | null | undefined,
  decimals = 0,
  intlLocale: string = DEFAULT_INTL_LOCALE,
): string {
  if (!isFiniteNumber(value)) return '--';
  return `${formatNumber(value, decimals, intlLocale)}%`;
}

export function formatDurationMin(minutes: number | null | undefined): string {
  if (!isFiniteNumber(minutes) || minutes < 0) return '--';
  const rounded = Math.round(minutes);
  const hours = Math.floor(rounded / 60);
  const mins = rounded % 60;
  if (hours === 0) return `${mins} min`;
  return `${hours}h ${String(mins).padStart(2, '0')}m`;
}

export function formatDurationSec(seconds: number | null | undefined): string {
  if (!isFiniteNumber(seconds) || seconds < 0) return '--';
  const rounded = Math.round(seconds);
  if (rounded < 60) return `${rounded} s`;
  return formatDurationMin(rounded / 60);
}

export function formatSignedDelta(
  delta: number | null | undefined,
  unit: string,
  decimals = 0,
  intlLocale: string = DEFAULT_INTL_LOCALE,
): string {
  if (!isFiniteNumber(delta)) return '--';
  const abs = Math.abs(delta);
  const sign = delta > 0.05 ? '+' : delta < -0.05 ? '−' : '';
  return `${sign}${formatNumber(abs, decimals, intlLocale)} ${unit}`.trim();
}

/**
 * Format post-workout Heart Rate Recovery (HRR 1'/2') with unambiguous sign semantics:
 * - Positive backend `hrr` (HR dropped post-effort, e.g. 17) -> `−17 bpm` (Unicode minus U+2212)
 * - Negative backend `hrr` (HR rose post-effort, e.g. -3) -> `+3 bpm`
 * - Zero / rounds to 0 -> `0 bpm`
 * - Null / undefined / non-finite -> `—`
 */
export function formatHrrDelta(
  value: number | null | undefined,
  unit = 'bpm',
  intlLocale: string = DEFAULT_INTL_LOCALE,
): string {
  if (!isFiniteNumber(value)) return '—';
  const rounded = Math.round(value);
  const suffix = unit ? ` ${unit}` : '';
  if (rounded === 0) return `0${suffix}`;
  const sign = rounded > 0 ? '−' : '+';
  return `${sign}${formatNumber(Math.abs(rounded), 0, intlLocale)}${suffix}`;
}

/**
 * Pure display-axis transform for plotting `ln_rmssd` baselines on a millisecond HRV chart.
 */
export function lnRmssdToMs(lnValue: number | null | undefined): number | null {
  if (!isFiniteNumber(lnValue)) return null;
  const ms = Math.exp(lnValue);
  return Number.isFinite(ms) ? ms : null;
}

export function getRecoveryCssVar(band: string | null | undefined, calibrating: boolean): string {
  if (calibrating) return 'var(--color-recovery-calibrating)';
  if (band === 'green') return 'var(--color-recovery-high)';
  if (band === 'yellow') return 'var(--color-recovery-mid)';
  if (band === 'red') return 'var(--color-recovery-low)';
  return 'var(--color-recovery-calibrating)';
}

export function getRecoveryBgCssVar(band: string | null | undefined, calibrating: boolean): string {
  if (calibrating) return 'var(--color-recovery-calibrating-bg)';
  if (band === 'green') return 'var(--color-recovery-high-bg)';
  if (band === 'yellow') return 'var(--color-recovery-mid-bg)';
  if (band === 'red') return 'var(--color-recovery-low-bg)';
  return 'var(--color-recovery-calibrating-bg)';
}

export function getRecoveryStatusLabel(
  band: string | null | undefined,
  calibrating: boolean,
  locale: Locale = 'en',
): string {
  if (locale === 'it') {
    if (calibrating) return 'Calibrazione in corso';
    if (band === 'green') return 'Buon recupero';
    if (band === 'yellow') return 'Condizione nella norma';
    if (band === 'red') return 'Recupero ridotto';
    return 'Dato non disponibile';
  }
  if (calibrating) return 'Calibrating';
  if (band === 'green') return 'Good recovery';
  if (band === 'yellow') return 'Normal baseline';
  if (band === 'red') return 'Low recovery';
  return 'No data';
}

export function getCalibrationNightsText(
  baselineHrv: BaselineItemResponse | undefined,
  calibrating: boolean,
  locale: Locale = 'en',
): string {
  if (!calibrating) return '';
  if (baselineHrv && Number.isFinite(baselineHrv.valid_nights)) {
    const n = Math.max(0, Math.min(4, Math.floor(baselineHrv.valid_nights)));
    return locale === 'it' ? `${n}/4 notti per la baseline` : `${n}/4 nights to baseline`;
  }
  return locale === 'it' ? '< 4 notti per la baseline' : '< 4 nights to baseline';
}

/**
 * Compute clean padded axis bounds so 1-point or flat series never collapse or emit NaN.
 */
export function computeSafeYBounds(
  values: Array<number | null | undefined>,
  opts: { minFloor?: number; maxCeil?: number; minSpan?: number } = {},
): { min: number; max: number } {
  const valid = values.filter(isFiniteNumber);
  const { minFloor, maxCeil, minSpan = 6 } = opts;

  if (valid.length === 0) {
    const lo = minFloor ?? 0;
    const hi = maxCeil ?? lo + minSpan;
    return { min: lo, max: hi };
  }

  let lo = Math.min(...valid);
  let hi = Math.max(...valid);
  const span = hi - lo;
  const pad = span < minSpan ? (minSpan - span) / 2 + minSpan * 0.25 : span * 0.16;

  lo = Math.floor(lo - pad);
  hi = Math.ceil(hi + pad);

  if (minFloor !== undefined) lo = Math.max(minFloor, lo);
  if (maxCeil !== undefined) hi = Math.min(maxCeil, hi);
  if (hi <= lo) {
    hi = lo + minSpan;
  }
  return { min: lo, max: hi };
}

/**
 * Pure clock-time display helper for weekday vs weekend bedtime/wake-time summary in Sleep > Consistency.
 * Maps bedtime around midnight onto a continuous noon-based axis [12:00 .. next day 12:00) so e.g. 23:30 and 00:15 average cleanly to 23:52.
 */
export function clockMinutesFromIso(
  isoTs: string | null | undefined,
  wrapAroundMidnight: boolean,
): number | null {
  if (!isoTs) return null;
  const dt = new Date(isoTs);
  if (Number.isNaN(dt.getTime())) return null;
  const mins = dt.getHours() * 60 + dt.getMinutes();
  if (wrapAroundMidnight && mins < 12 * 60) {
    return mins + 24 * 60;
  }
  return mins;
}

export function formatClockMinutes(minutes: number | null | undefined): string {
  if (!isFiniteNumber(minutes)) return '--';
  const normalized = ((Math.round(minutes) % 1440) + 1440) % 1440;
  const h = Math.floor(normalized / 60);
  const m = normalized % 60;
  return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}`;
}

export interface WeekdayWeekendSummary {
  weekdayCount: number;
  weekendCount: number;
  weekdayBedtimeMin: number | null;
  weekendBedtimeMin: number | null;
  weekdayWakeMin: number | null;
  weekendWakeMin: number | null;
  weekdayTstMin: number | null;
  weekendTstMin: number | null;
}

export function summarizeWeekdayVsWeekend(days: DailyMetricsItemResponse[]): WeekdayWeekendSummary {
  const wdBed: number[] = [];
  const weBed: number[] = [];
  const wdWake: number[] = [];
  const weWake: number[] = [];
  const wdTst: number[] = [];
  const weTst: number[] = [];

  for (const item of days) {
    if (!item.sleep_start || !item.sleep_end) continue;
    const dow = parseIsoDay(item.day).getDay(); // 0 = Sun, 6 = Sat
    const isWeekend = dow === 0 || dow === 6;
    const bed = clockMinutesFromIso(item.sleep_start, true);
    const wake = clockMinutesFromIso(item.sleep_end, false);
    if (bed !== null) (isWeekend ? weBed : wdBed).push(bed);
    if (wake !== null) (isWeekend ? weWake : wdWake).push(wake);
    if (isFiniteNumber(item.total_sleep_min)) (isWeekend ? weTst : wdTst).push(item.total_sleep_min);
  }

  const avg = (arr: number[]): number | null =>
    arr.length > 0 ? arr.reduce((a, b) => a + b, 0) / arr.length : null;

  return {
    weekdayCount: Math.max(wdBed.length, wdWake.length),
    weekendCount: Math.max(weBed.length, weWake.length),
    weekdayBedtimeMin: avg(wdBed),
    weekendBedtimeMin: avg(weBed),
    weekdayWakeMin: avg(wdWake),
    weekendWakeMin: avg(weWake),
    weekdayTstMin: avg(wdTst),
    weekendTstMin: avg(weTst),
  };
}

export function getRecoveryProtocolLabel(
  protocol: string | null | undefined,
  locale: Locale = 'en',
): string {
  if (locale === 'it') {
    switch (protocol) {
      case 'active':
        return 'Attivo';
      case 'passive':
        return 'Passivo';
      default:
        return 'Non specificato';
    }
  }
  switch (protocol) {
    case 'active':
      return 'Active';
    case 'passive':
      return 'Passive';
    default:
      return 'Unspecified';
  }
}

export function getMetadataNumber(
  metadata: Record<string, unknown> | undefined,
  key: string,
): number | null {
  if (!metadata) return null;
  const val = metadata[key];
  return typeof val === 'number' && Number.isFinite(val) ? val : null;
}
