import {
  AlertCircle,
  FlaskConical,
  Play,
  RotateCcw,
  Scale,
  ShieldCheck,
} from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';
import { ApiError, api } from '../api/client';
import type {
  DailyMetricsItemResponse,
  LabMetricDeltaSummary,
  LabParamOverrides,
  LabSimulateResponse,
} from '../api/types';
import { LabOverlayChart, type LabChartMetricKey } from '../charts/LabOverlayChart';
import { StatusPill } from '../components/StatusPill';
import {
  daysBetweenIsoInclusive,
  formatDateMedium,
  formatDateShort,
  formatDurationMin,
  formatNumber,
  formatPct,
  formatSignedDelta,
  isFiniteNumber,
  shiftIsoDay,
  toIsoDay,
} from '../lib/format';
import { useI18n, type IntlLocale, type TranslationKey } from '../lib/i18n';

interface LabViewProps {
  deviceId: string;
  dailyItems: DailyMetricsItemResponse[];
}

const LAB_MAX_DAYS = 90;
const WEIGHT_TOLERANCE = 1e-4;
const DEFAULT_SRPE_SCALE = 1 / 3;

interface LabFormParams {
  half_life_nights: number;
  winsor_sigma: number;
  t_ref: number;
  srpe_scale_c: number;
  recovery_weight_hrv: number;
  recovery_weight_rhr: number;
  recovery_weight_sleep: number;
  hdcza_p10_multiplier: number;
  use_fixed_hdcza_threshold: boolean;
  hdcza_threshold_deg: number;
}

const DEFAULT_LAB_PARAMS: LabFormParams = {
  half_life_nights: 14.0,
  winsor_sigma: 3.0,
  t_ref: 600.0,
  srpe_scale_c: DEFAULT_SRPE_SCALE,
  recovery_weight_hrv: 0.55,
  recovery_weight_rhr: 0.2,
  recovery_weight_sleep: 0.25,
  hdcza_p10_multiplier: 15.0,
  use_fixed_hdcza_threshold: false,
  hdcza_threshold_deg: 5.0,
};

const WINDOW_PRESETS = [7, 14, 30, 90] as const;

const METRIC_TABS: ReadonlyArray<{
  key: LabChartMetricKey;
  labelKey?: TranslationKey;
  staticLabel?: string;
}> = [
  { key: 'recovery', staticLabel: 'Recovery' },
  { key: 'strain', staticLabel: 'Strain' },
  { key: 'hybrid_load', labelKey: 'workouts.hybridLoad' },
  { key: 'total_sleep_min', labelKey: 'nav.sleep' },
  { key: 'avg_hrv', staticLabel: 'HRV' },
  { key: 'resting_hr', staticLabel: 'RHR' },
];

type TranslateFn = (key: TranslationKey, vars?: Record<string, string | number>) => string;

function bandLabel(band: string | null | undefined, t: TranslateFn): string {
  if (band === 'green') return t('lab.bandGreen');
  if (band === 'yellow') return t('lab.bandYellow');
  if (band === 'red') return t('lab.bandRed');
  return '--';
}

function bandTone(band: string | null | undefined): 'high' | 'mid' | 'low' | 'calibrating' {
  if (band === 'green') return 'high';
  if (band === 'yellow') return 'mid';
  if (band === 'red') return 'low';
  return 'calibrating';
}

function SummaryDeltaCard({
  title,
  summary,
  unit,
  decimals,
  intlLocale,
  noComparisonLabel,
}: {
  title: string;
  summary: LabMetricDeltaSummary;
  unit: string;
  decimals: number;
  intlLocale: IntlLocale;
  noComparisonLabel: string;
}) {
  const hasDelta = summary.days_with_delta > 0 && isFiniteNumber(summary.mean_delta);
  return (
    <div
      className="rounded-xl border p-3.5"
      style={{
        backgroundColor: 'var(--color-bg-surface-elevated)',
        borderColor: 'var(--color-border-subtle)',
      }}
    >
      <div className="section-label">{title}</div>
      <div
        className="text-metric mt-1.5"
        style={{ color: 'var(--color-text-primary)' }}
      >
        {hasDelta ? formatSignedDelta(summary.mean_delta, unit, decimals, intlLocale) : '--'}
      </div>
      <div
        className="font-numeric mt-0.5"
        style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
      >
        {hasDelta && isFiniteNumber(summary.max_abs_delta)
          ? `Max |Δ| ${formatNumber(summary.max_abs_delta, decimals, intlLocale)} ${unit}`.trim()
          : noComparisonLabel}
      </div>
    </div>
  );
}

export function LabView({ deviceId, dailyItems }: LabViewProps) {
  const { intlLocale, t } = useI18n();
  const anchorDay = dailyItems[0]?.day ?? toIsoDay(new Date());

  const [startDay, setStartDay] = useState<string>(() => shiftIsoDay(anchorDay, -13));
  const [endDay, setEndDay] = useState<string>(() => anchorDay);
  const [params, setParams] = useState<LabFormParams>(DEFAULT_LAB_PARAMS);
  const [selectedMetric, setSelectedMetric] = useState<LabChartMetricKey>('recovery');

  const [result, setResult] = useState<LabSimulateResponse | null>(null);
  const [running, setRunning] = useState(false);
  const [runError, setRunError] = useState<string | null>(null);
  const [paramsDirty, setParamsDirty] = useState(false);

  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    setResult(null);
    setRunError(null);
    setParamsDirty(false);
    return () => {
      abortRef.current?.abort();
    };
  }, [deviceId]);

  const windowValidation = useMemo(() => {
    if (!startDay || !endDay) {
      return { valid: false as const, daysCount: 0, error: t('lab.errMissingDates') };
    }
    const daysCount = daysBetweenIsoInclusive(startDay, endDay);
    if (!Number.isFinite(daysCount) || daysCount < 1) {
      return {
        valid: false as const,
        daysCount,
        error: t('lab.errEndBeforeStart'),
      };
    }
    if (daysCount > LAB_MAX_DAYS) {
      return {
        valid: false as const,
        daysCount,
        error: t('lab.errMaxDays', { max: LAB_MAX_DAYS, count: daysCount }),
      };
    }
    return { valid: true as const, daysCount, error: null };
  }, [startDay, endDay, t]);

  const weightSum =
    params.recovery_weight_hrv + params.recovery_weight_rhr + params.recovery_weight_sleep;
  const weightsValid = Math.abs(weightSum - 1.0) <= WEIGHT_TOLERANCE;

  const canRun = windowValidation.valid && weightsValid && !running;

  const updateParam = <K extends keyof LabFormParams>(key: K, value: LabFormParams[K]) => {
    setParams((prev) => ({ ...prev, [key]: value }));
    setParamsDirty(true);
  };

  const applyPreset = (days: number) => {
    const end = anchorDay;
    const start = shiftIsoDay(end, -(days - 1));
    setStartDay(start);
    setEndDay(end);
    setParamsDirty(true);
  };

  const handleNormalizeWeights = () => {
    const total =
      params.recovery_weight_hrv + params.recovery_weight_rhr + params.recovery_weight_sleep;
    if (!Number.isFinite(total) || total <= 0) {
      setParams((prev) => ({
        ...prev,
        recovery_weight_hrv: DEFAULT_LAB_PARAMS.recovery_weight_hrv,
        recovery_weight_rhr: DEFAULT_LAB_PARAMS.recovery_weight_rhr,
        recovery_weight_sleep: DEFAULT_LAB_PARAMS.recovery_weight_sleep,
      }));
      setParamsDirty(true);
      return;
    }
    const wHrv = Math.round((params.recovery_weight_hrv / total) * 10000) / 10000;
    const wRhr = Math.round((params.recovery_weight_rhr / total) * 10000) / 10000;
    const wSleep = Math.max(0, Number((1 - wHrv - wRhr).toFixed(4)));
    setParams((prev) => ({
      ...prev,
      recovery_weight_hrv: wHrv,
      recovery_weight_rhr: wRhr,
      recovery_weight_sleep: wSleep,
    }));
    setParamsDirty(true);
  };

  const handleResetDefaults = () => {
    setParams(DEFAULT_LAB_PARAMS);
    setParamsDirty(true);
  };

  const handleRunSimulation = async () => {
    if (!canRun) return;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    const overrides: LabParamOverrides = {
      half_life_nights: params.half_life_nights,
      winsor_sigma: params.winsor_sigma,
      t_ref: params.t_ref,
      srpe_scale_c:
        Math.abs(params.srpe_scale_c - DEFAULT_SRPE_SCALE) < 0.002
          ? DEFAULT_SRPE_SCALE
          : params.srpe_scale_c,
      recovery_weight_hrv: params.recovery_weight_hrv,
      recovery_weight_rhr: params.recovery_weight_rhr,
      recovery_weight_sleep: params.recovery_weight_sleep,
      hdcza_p10_multiplier: params.hdcza_p10_multiplier,
      hdcza_threshold_deg: params.use_fixed_hdcza_threshold ? params.hdcza_threshold_deg : null,
    };

    setRunning(true);
    setRunError(null);
    try {
      const res = await api.simulateLab(
        {
          device_id: deviceId,
          start_day: startDay,
          end_day: endDay,
          params: overrides,
        },
        controller.signal,
      );
      if (!controller.signal.aborted) {
        setResult(res);
        setParamsDirty(false);
      }
    } catch (err) {
      if (err instanceof DOMException && err.name === 'AbortError') return;
      if (err instanceof ApiError && err.status === 401) return;
      if (!controller.signal.aborted) {
        setRunError(err instanceof ApiError ? err.detail : t('lab.runError'));
      }
    } finally {
      if (!controller.signal.aborted) setRunning(false);
    }
  };

  const orderedResultDays = useMemo(
    () => (result ? [...result.days].sort((a, b) => b.day.localeCompare(a.day)) : []),
    [result],
  );

  return (
    <div className="space-y-6">
      {/* Unmistakable read-only isolation banner */}
      <section
        className="surface-card flex flex-wrap items-center justify-between gap-3 px-5 py-3.5"
        style={{ borderColor: 'var(--color-border-default)' }}
      >
        <div className="flex items-center gap-3">
          <span
            className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border"
            style={{
              backgroundColor: 'var(--color-accent-teal-soft)',
              borderColor: 'var(--color-accent-teal-border)',
              color: 'var(--color-accent-teal)',
            }}
          >
            <ShieldCheck size={16} />
          </span>
          <div>
            <div
              className="font-semibold"
              style={{ fontSize: 'var(--font-size-body)', color: 'var(--color-text-primary)' }}
            >
              {t('lab.readonlyTitle')}
            </div>
            <p
              style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-secondary)' }}
            >
              {t('lab.readonlyDesc')}
            </p>
          </div>
        </div>
        <StatusPill label={t('lab.readonlyBadge')} tone="teal" />
      </section>

      {/* Configuration Panel */}
      <section className="surface-card space-y-6 p-6">
        {/* Period selector */}
        <div className="space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2
                className="font-semibold"
                style={{ fontSize: 'var(--font-size-subtitle)', color: 'var(--color-text-primary)' }}
              >
                {t('lab.windowTitle')}
              </h2>
              <p
                style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-secondary)' }}
              >
                {t('lab.windowDesc', { max: LAB_MAX_DAYS })}
              </p>
            </div>

            <div className="flex flex-wrap items-center gap-1.5">
              {WINDOW_PRESETS.map((d) => {
                const active =
                  windowValidation.valid &&
                  windowValidation.daysCount === d &&
                  endDay === anchorDay;
                return (
                  <button
                    key={d}
                    type="button"
                    onClick={() => applyPreset(d)}
                    disabled={running}
                    className="font-numeric cursor-pointer rounded-full border px-3 py-1 font-semibold transition-colors"
                    style={{
                      fontSize: 'var(--font-size-caption)',
                      backgroundColor: active
                        ? 'var(--color-bg-surface-subtle)'
                        : 'var(--color-bg-surface-elevated)',
                      borderColor: active
                        ? 'var(--color-border-strong)'
                        : 'var(--color-border-subtle)',
                      color: active ? 'var(--color-text-primary)' : 'var(--color-text-secondary)',
                    }}
                  >
                    {t('common.daysShort', { days: d })}
                  </button>
                );
              })}
            </div>
          </div>

          <div className="grid grid-cols-1 gap-4 sm:grid-cols-3 sm:items-end">
            <div>
              <label htmlFor="lab-start" className="section-label mb-1.5 block">
                {t('lab.startDate')}
              </label>
              <input
                id="lab-start"
                type="date"
                value={startDay}
                onChange={(ev) => {
                  setStartDay(ev.target.value);
                  setParamsDirty(true);
                }}
                disabled={running}
                className="input-dark tabular-nums w-full"
              />
            </div>

            <div>
              <label htmlFor="lab-end" className="section-label mb-1.5 block">
                {t('lab.endDate')}
              </label>
              <input
                id="lab-end"
                type="date"
                value={endDay}
                onChange={(ev) => {
                  setEndDay(ev.target.value);
                  setParamsDirty(true);
                }}
                disabled={running}
                className="input-dark tabular-nums w-full"
              />
            </div>

            <div
              className="flex items-center justify-between rounded-lg border px-3.5 py-2.5 sm:justify-start sm:gap-3"
              style={{
                backgroundColor: 'var(--color-bg-surface-elevated)',
                borderColor: windowValidation.valid
                  ? 'var(--color-border-subtle)'
                  : 'var(--color-recovery-low)',
              }}
            >
              <span
                className="font-numeric font-bold"
                style={{
                  fontSize: 'var(--font-size-caption)',
                  color: windowValidation.valid
                    ? 'var(--color-text-primary)'
                    : 'var(--color-recovery-low)',
                }}
              >
                {windowValidation.daysCount > 0
                  ? `${windowValidation.daysCount} ${
                      windowValidation.daysCount === 1
                        ? t('common.daySingular')
                        : t('common.dayPlural')
                    }`
                  : t('lab.invalidInterval')}
              </span>
              <span
                className="font-numeric"
                style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
              >
                {t('lab.limitDays', { max: LAB_MAX_DAYS })}
              </span>
            </div>
          </div>

          {!windowValidation.valid && (
            <div
              role="alert"
              className="flex items-center gap-2 rounded-lg px-3.5 py-2"
              style={{
                fontSize: 'var(--font-size-caption)',
                backgroundColor: 'var(--color-recovery-low-bg)',
                color: 'var(--color-recovery-low)',
              }}
            >
              <AlertCircle size={14} className="shrink-0" />
              <span>{windowValidation.error}</span>
            </div>
          )}
        </div>

        <div className="border-t" style={{ borderColor: 'var(--color-border-subtle)' }} />

        {/* Parameter Controls */}
        <div className="space-y-5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2
              className="font-semibold"
              style={{ fontSize: 'var(--font-size-subtitle)', color: 'var(--color-text-primary)' }}
            >
              {t('lab.paramsTitle')}
            </h2>
            <button
              type="button"
              onClick={handleResetDefaults}
              disabled={running}
              className="btn-secondary inline-flex items-center gap-1.5 px-3 py-1.5 text-xs"
            >
              <RotateCcw size={13} />
              {t('lab.resetDefaults')}
            </button>
          </div>

          {/* Core physiological parameters */}
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3">
            {/* half_life_nights */}
            <div
              className="space-y-2 rounded-xl border p-4"
              style={{
                backgroundColor: 'var(--color-bg-surface-elevated)',
                borderColor: 'var(--color-border-subtle)',
              }}
            >
              <div className="flex items-baseline justify-between gap-2">
                <label htmlFor="param-halflife" className="section-label">
                  {t('lab.ewmaHalfLife')}
                </label>
                <span
                  className="tabular-nums font-semibold"
                  style={{ fontSize: 'var(--font-size-body)', color: 'var(--color-text-primary)' }}
                >
                  {formatNumber(params.half_life_nights, 1, intlLocale)} {t('common.nightPlural')}
                </span>
              </div>
              <input
                id="param-halflife"
                type="range"
                min={2}
                max={60}
                step={0.5}
                value={params.half_life_nights}
                onChange={(ev) => updateParam('half_life_nights', Number(ev.target.value))}
                disabled={running}
                className="w-full"
                style={{ accentColor: 'var(--color-pillar-hrv)' }}
              />
              <div
                className="tabular-nums flex justify-between"
                style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
              >
                <span>2 {t('common.nightPlural')}</span>
                <span>{t('common.default')}: 14</span>
                <span>60 {t('common.nightPlural')}</span>
              </div>
            </div>

            {/* winsor_sigma */}
            <div
              className="space-y-2 rounded-xl border p-4"
              style={{
                backgroundColor: 'var(--color-bg-surface-elevated)',
                borderColor: 'var(--color-border-subtle)',
              }}
            >
              <div className="flex items-baseline justify-between gap-2">
                <label htmlFor="param-winsor" className="section-label">
                  {t('lab.winsorSigma')}
                </label>
                <span
                  className="tabular-nums font-semibold"
                  style={{ fontSize: 'var(--font-size-body)', color: 'var(--color-text-primary)' }}
                >
                  ±{formatNumber(params.winsor_sigma, 1, intlLocale)} σ
                </span>
              </div>
              <input
                id="param-winsor"
                type="range"
                min={1.5}
                max={6.0}
                step={0.1}
                value={params.winsor_sigma}
                onChange={(ev) => updateParam('winsor_sigma', Number(ev.target.value))}
                disabled={running}
                className="w-full"
                style={{ accentColor: 'var(--color-pillar-hrv)' }}
              />
              <div
                className="tabular-nums flex justify-between"
                style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
              >
                <span>{formatNumber(1.5, 1, intlLocale)}</span>
                <span>{t('common.default')}: {formatNumber(3.0, 1, intlLocale)}</span>
                <span>{formatNumber(6.0, 1, intlLocale)}</span>
              </div>
            </div>

            {/* t_ref */}
            <div
              className="space-y-2 rounded-xl border p-4"
              style={{
                backgroundColor: 'var(--color-bg-surface-elevated)',
                borderColor: 'var(--color-border-subtle)',
              }}
            >
              <div className="flex items-baseline justify-between gap-2">
                <label htmlFor="param-tref" className="section-label">
                  {t('lab.tRef')}
                </label>
                <span
                  className="tabular-nums font-semibold"
                  style={{ fontSize: 'var(--font-size-body)', color: 'var(--color-text-primary)' }}
                >
                  {formatNumber(params.t_ref, 0, intlLocale)}
                </span>
              </div>
              <input
                id="param-tref"
                type="range"
                min={100}
                max={2000}
                step={25}
                value={params.t_ref}
                onChange={(ev) => updateParam('t_ref', Number(ev.target.value))}
                disabled={running}
                className="w-full"
                style={{ accentColor: 'var(--color-pillar-strain)' }}
              />
              <div
                className="tabular-nums flex justify-between"
                style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
              >
                <span>100</span>
                <span>{t('common.default')}: 600</span>
                <span>2000</span>
              </div>
            </div>

            {/* srpe_scale_c */}
            <div
              className="space-y-2 rounded-xl border p-4"
              style={{
                backgroundColor: 'var(--color-bg-surface-elevated)',
                borderColor: 'var(--color-border-subtle)',
              }}
            >
              <div className="flex items-baseline justify-between gap-2">
                <label htmlFor="param-srpe-c" className="section-label">
                  {t('lab.srpeScale')}
                </label>
                <span
                  className="tabular-nums font-semibold"
                  style={{ fontSize: 'var(--font-size-body)', color: 'var(--color-text-primary)' }}
                >
                  {formatNumber(params.srpe_scale_c, 3, intlLocale)}
                </span>
              </div>
              <input
                id="param-srpe-c"
                type="range"
                min={0.05}
                max={1.5}
                step={0.01}
                value={Number(params.srpe_scale_c.toFixed(3))}
                onChange={(ev) => updateParam('srpe_scale_c', Number(ev.target.value))}
                disabled={running}
                className="w-full"
                style={{ accentColor: 'var(--color-pillar-strain)' }}
              />
              <div
                className="tabular-nums flex justify-between"
                style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
              >
                <span>{formatNumber(0.05, 2, intlLocale)}</span>
                <span>{t('common.default')}: {formatNumber(0.333, 3, intlLocale)} (1/3)</span>
                <span>{formatNumber(1.5, 2, intlLocale)}</span>
              </div>
            </div>

            {/* hdcza_p10_multiplier */}
            <div
              className="space-y-2 rounded-xl border p-4"
              style={{
                backgroundColor: 'var(--color-bg-surface-elevated)',
                borderColor: 'var(--color-border-subtle)',
              }}
            >
              <div className="flex items-baseline justify-between gap-2">
                <label htmlFor="param-hdcza-k" className="section-label">
                  {t('lab.hdczaMult')}
                </label>
                <span
                  className="tabular-nums font-semibold"
                  style={{ fontSize: 'var(--font-size-body)', color: 'var(--color-text-primary)' }}
                >
                  {formatNumber(params.hdcza_p10_multiplier, 1, intlLocale)}×
                </span>
              </div>
              <input
                id="param-hdcza-k"
                type="range"
                min={5}
                max={30}
                step={0.5}
                value={params.hdcza_p10_multiplier}
                onChange={(ev) => updateParam('hdcza_p10_multiplier', Number(ev.target.value))}
                disabled={running || params.use_fixed_hdcza_threshold}
                className="w-full"
                style={{ accentColor: 'var(--color-pillar-sleep)' }}
              />
              <div
                className="tabular-nums flex justify-between"
                style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
              >
                <span>5×</span>
                <span>{t('common.default')}: 15×</span>
                <span>30×</span>
              </div>
            </div>

            {/* Optional fixed hdcza_threshold_deg */}
            <div
              className="space-y-2 rounded-xl border p-4"
              style={{
                backgroundColor: 'var(--color-bg-surface-elevated)',
                borderColor: 'var(--color-border-subtle)',
              }}
            >
              <div className="flex items-center justify-between gap-2">
                <label
                  htmlFor="param-hdcza-toggle"
                  className="section-label inline-flex cursor-pointer items-center gap-2"
                >
                  <input
                    id="param-hdcza-toggle"
                    type="checkbox"
                    checked={params.use_fixed_hdcza_threshold}
                    onChange={(ev) =>
                      updateParam('use_fixed_hdcza_threshold', ev.target.checked)
                    }
                    disabled={running}
                  />
                  <span>{t('lab.hdczaFixed')}</span>
                </label>
                <span
                  className="tabular-nums font-semibold"
                  style={{
                    fontSize: 'var(--font-size-body)',
                    color: params.use_fixed_hdcza_threshold
                      ? 'var(--color-text-primary)'
                      : 'var(--color-text-tertiary)',
                  }}
                >
                  {params.use_fixed_hdcza_threshold
                    ? `${formatNumber(params.hdcza_threshold_deg, 1, intlLocale)}°`
                    : t('lab.hdczaAuto')}
                </span>
              </div>
              <input
                aria-label={t('lab.hdczaFixedAria')}
                type="range"
                min={0.2}
                max={10.0}
                step={0.1}
                value={params.hdcza_threshold_deg}
                onChange={(ev) => updateParam('hdcza_threshold_deg', Number(ev.target.value))}
                disabled={running || !params.use_fixed_hdcza_threshold}
                className="w-full"
                style={{ accentColor: 'var(--color-pillar-sleep)' }}
              />
              <div
                className="tabular-nums flex justify-between"
                style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
              >
                <span>{formatNumber(0.2, 1, intlLocale)}°</span>
                <span>{t('lab.optionalOverride')}</span>
                <span>{formatNumber(10.0, 1, intlLocale)}°</span>
              </div>
            </div>
          </div>

          {/* Recovery Weights with strict 1.0 +/- 1e-4 guardrail */}
          <div
            className="space-y-4 rounded-xl border p-4"
            style={{
              backgroundColor: 'var(--color-bg-surface-elevated)',
              borderColor: weightsValid
                ? 'var(--color-border-subtle)'
                : 'var(--color-recovery-low)',
            }}
          >
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <div className="section-label">{t('lab.weightsTitle')}</div>
                <p
                  className="mt-0.5"
                  style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-secondary)' }}
                >
                  {t('lab.weightsDesc')}
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <StatusPill
                  label={t('lab.weightsSum', { sum: formatNumber(weightSum, 2, intlLocale) })}
                  tone={weightsValid ? 'teal' : 'low'}
                />
                {!weightsValid && (
                  <button
                    type="button"
                    onClick={handleNormalizeWeights}
                    disabled={running}
                    className="btn-secondary inline-flex items-center gap-1.5 px-3 py-1 text-xs"
                  >
                    <Scale size={13} />
                    {t('lab.normalizeWeights')}
                  </button>
                )}
              </div>
            </div>

            <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
              {(
                [
                  {
                    key: 'recovery_weight_hrv',
                    labelKey: 'lab.weightHrv',
                    defaultNum: 0.55,
                    accent: 'var(--color-pillar-hrv)',
                  },
                  {
                    key: 'recovery_weight_rhr',
                    labelKey: 'lab.weightRhr',
                    defaultNum: 0.2,
                    accent: 'var(--color-text-primary)',
                  },
                  {
                    key: 'recovery_weight_sleep',
                    labelKey: 'lab.weightSleep',
                    defaultNum: 0.25,
                    accent: 'var(--color-pillar-sleep)',
                  },
                ] as const
              ).map((w) => (
                <div key={w.key} className="space-y-1.5">
                  <div className="flex items-baseline justify-between gap-2">
                    <label
                      htmlFor={`lab-${w.key}`}
                      style={{
                        fontSize: 'var(--font-size-caption)',
                        color: 'var(--color-text-secondary)',
                      }}
                    >
                      {t(w.labelKey)}
                    </label>
                    <span
                      className="tabular-nums font-semibold"
                      style={{ fontSize: 'var(--font-size-body)', color: 'var(--color-text-primary)' }}
                    >
                      {formatNumber(params[w.key], 2, intlLocale)}
                    </span>
                  </div>
                  <input
                    id={`lab-${w.key}`}
                    type="range"
                    min={0}
                    max={1}
                    step={0.01}
                    value={params[w.key]}
                    onChange={(ev) => updateParam(w.key, Number(ev.target.value))}
                    disabled={running}
                    className="w-full"
                    style={{ accentColor: w.accent }}
                  />
                  <div
                    className="tabular-nums"
                    style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
                  >
                    {t('common.default')}: {formatNumber(w.defaultNum, 2, intlLocale)}
                  </div>
                </div>
              ))}
            </div>

            {!weightsValid && (
              <div
                role="alert"
                className="flex items-center gap-2 rounded-lg px-3 py-2"
                style={{
                  fontSize: 'var(--font-size-caption)',
                  backgroundColor: 'var(--color-recovery-low-bg)',
                  color: 'var(--color-recovery-low)',
                }}
              >
                <AlertCircle size={14} className="shrink-0" />
                <span>{t('lab.weightsError', { sum: formatNumber(weightSum, 4, intlLocale) })}</span>
              </div>
            )}
          </div>
        </div>

        {/* Explicit Run Action */}
        <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
          <div style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-tertiary)' }}>
            {result && paramsDirty ? t('lab.paramsModifiedHint') : t('lab.runManualHint')}
          </div>

          <button
            type="button"
            onClick={handleRunSimulation}
            disabled={!canRun}
            className="btn-primary inline-flex items-center gap-2 px-5 py-2.5 text-sm"
          >
            <Play size={14} />
            <span>{running ? t('lab.runningBtn') : t('lab.runBtn')}</span>
          </button>
        </div>

        {runError && (
          <div
            role="alert"
            className="flex items-center gap-2 rounded-lg px-3.5 py-2.5"
            style={{
              fontSize: 'var(--font-size-caption)',
              backgroundColor: 'var(--color-recovery-low-bg)',
              color: 'var(--color-recovery-low)',
            }}
          >
            <AlertCircle size={14} className="shrink-0" />
            <span>{runError}</span>
          </div>
        )}
      </section>

      {/* Results Area */}
      {!result ? (
        <div className="surface-dashed flex flex-col items-center justify-center px-6 py-12 text-center">
          <div
            className="mb-3 flex h-11 w-11 items-center justify-center rounded-full border"
            style={{
              backgroundColor: 'var(--color-bg-surface-elevated)',
              borderColor: 'var(--color-border-subtle)',
              color: 'var(--color-text-secondary)',
            }}
          >
            <FlaskConical size={20} strokeWidth={1.6} />
          </div>
          <h3
            className="font-semibold"
            style={{ fontSize: 'var(--font-size-subtitle)', color: 'var(--color-text-primary)' }}
          >
            {t('lab.emptyTitle')}
          </h3>
          <p
            className="mt-1.5 max-w-md"
            style={{ fontSize: 'var(--font-size-body)', color: 'var(--color-text-secondary)' }}
          >
            {t('lab.emptyDesc')}
          </p>
        </div>
      ) : (
        <div className="space-y-6">
          {/* Summary Delta KPIs */}
          <section className="surface-card space-y-4 p-6">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2
                  className="font-semibold"
                  style={{
                    fontSize: 'var(--font-size-subtitle)',
                    color: 'var(--color-text-primary)',
                  }}
                >
                  {t('lab.summaryTitle')}
                </h2>
                <p
                  className="tabular-nums"
                  style={{
                    fontSize: 'var(--font-size-caption)',
                    color: 'var(--color-text-secondary)',
                  }}
                >
                  {t('lab.summaryWindow', {
                    start: formatDateShort(result.start_day, intlLocale),
                    end: formatDateShort(result.end_day, intlLocale),
                    warmup: formatDateShort(result.warmup_start_day, intlLocale),
                  })}
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <StatusPill
                  label={t('lab.daysCompared', { count: result.summary_deltas.days_compared })}
                  tone="neutral"
                />
                <StatusPill
                  label={t('lab.bandChanges', {
                    count: result.summary_deltas.recovery_band_changes_count,
                  })}
                  tone={result.summary_deltas.recovery_band_changes_count > 0 ? 'mid' : 'teal'}
                />
              </div>
            </div>

            <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
              <SummaryDeltaCard
                title="Recovery"
                summary={result.summary_deltas.recovery}
                unit="pt"
                decimals={1}
                intlLocale={intlLocale}
                noComparisonLabel={t('lab.noComparison')}
              />
              <SummaryDeltaCard
                title="HRV"
                summary={result.summary_deltas.avg_hrv}
                unit="ms"
                decimals={1}
                intlLocale={intlLocale}
                noComparisonLabel={t('lab.noComparison')}
              />
              <SummaryDeltaCard
                title="RHR"
                summary={result.summary_deltas.resting_hr}
                unit="bpm"
                decimals={1}
                intlLocale={intlLocale}
                noComparisonLabel={t('lab.noComparison')}
              />
              <SummaryDeltaCard
                title={t('nav.sleep')}
                summary={result.summary_deltas.total_sleep_min}
                unit="min"
                decimals={0}
                intlLocale={intlLocale}
                noComparisonLabel={t('lab.noComparison')}
              />
              <SummaryDeltaCard
                title="Strain"
                summary={result.summary_deltas.strain}
                unit=""
                decimals={2}
                intlLocale={intlLocale}
                noComparisonLabel={t('lab.noComparison')}
              />
              <SummaryDeltaCard
                title={t('workouts.hybridLoad')}
                summary={result.summary_deltas.hybrid_load}
                unit="AU"
                decimals={1}
                intlLocale={intlLocale}
                noComparisonLabel={t('lab.noComparison')}
              />
            </div>
          </section>

          {/* Interactive Overlay Chart */}
          <section className="surface-card space-y-4 p-6">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <h2
                className="font-semibold"
                style={{
                  fontSize: 'var(--font-size-subtitle)',
                  color: 'var(--color-text-primary)',
                }}
              >
                {t('lab.chartTitle')}
              </h2>

              <div
                role="tablist"
                aria-label={t('lab.chartTabsAria')}
                className="flex flex-wrap gap-1.5"
              >
                {METRIC_TABS.map((tab) => {
                  const active = selectedMetric === tab.key;
                  const label = tab.labelKey ? t(tab.labelKey) : (tab.staticLabel ?? tab.key);
                  return (
                    <button
                      key={tab.key}
                      role="tab"
                      type="button"
                      aria-selected={active}
                      onClick={() => setSelectedMetric(tab.key)}
                      className="cursor-pointer rounded-full border px-3 py-1 font-medium transition-colors"
                      style={{
                        fontSize: 'var(--font-size-caption)',
                        backgroundColor: active
                          ? 'var(--color-bg-surface-subtle)'
                          : 'var(--color-bg-surface-elevated)',
                        borderColor: active
                          ? 'var(--color-border-strong)'
                          : 'var(--color-border-subtle)',
                        color: active ? 'var(--color-text-primary)' : 'var(--color-text-secondary)',
                      }}
                    >
                      {label}
                    </button>
                  );
                })}
              </div>
            </div>

            <LabOverlayChart days={result.days} metric={selectedMetric} />
          </section>

          {/* Daily comparison table */}
          <section className="surface-card space-y-4 p-6">
            <div className="flex items-center justify-between gap-2">
              <h2
                className="font-semibold"
                style={{
                  fontSize: 'var(--font-size-subtitle)',
                  color: 'var(--color-text-primary)',
                }}
              >
                {t('lab.tableTitle')}
              </h2>
              <span
                className="tabular-nums"
                style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-tertiary)' }}
              >
                {t('common.rowsCount', { count: orderedResultDays.length })}
              </span>
            </div>

            {orderedResultDays.length === 0 ? (
              <p
                style={{
                  fontSize: 'var(--font-size-caption)',
                  color: 'var(--color-text-secondary)',
                }}
              >
                {t('lab.noRawData')}
              </p>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full border-collapse text-left">
                  <thead>
                    <tr
                      className="border-b"
                      style={{ borderColor: 'var(--color-border-subtle)' }}
                    >
                      <th className="section-label py-2 pr-4">{t('lab.colDay')}</th>
                      <th className="section-label py-2 pr-4">Recovery</th>
                      <th className="section-label py-2 pr-4">HRV (ms)</th>
                      <th className="section-label py-2 pr-4">RHR (bpm)</th>
                      <th className="section-label py-2 pr-4">{t('nav.sleep')}</th>
                      <th className="section-label py-2 pr-4">Strain</th>
                      <th className="section-label py-2">{t('workouts.hybridLoad')}</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y" style={{ borderColor: 'var(--color-border-subtle)' }}>
                    {orderedResultDays.map((row) => (
                      <tr
                        key={row.day}
                        style={{
                          fontSize: 'var(--font-size-caption)',
                          backgroundColor: row.recovery_band_changed
                            ? 'var(--color-recovery-mid-bg)'
                            : 'transparent',
                        }}
                      >
                        <td className="font-numeric py-2.5 pr-4 whitespace-nowrap">
                          <div
                            className="font-semibold"
                            style={{ color: 'var(--color-text-primary)' }}
                          >
                            {formatDateMedium(row.day, intlLocale)}
                          </div>
                          {row.recovery_band_changed && (
                            <div className="mt-1">
                              <StatusPill
                                label={`${bandLabel(row.production.recovery_band, t)} → ${bandLabel(row.candidate.recovery_band, t)}`}
                                tone={bandTone(row.candidate.recovery_band)}
                              />
                            </div>
                          )}
                        </td>

                        <td className="font-numeric py-2.5 pr-4 whitespace-nowrap">
                          <span style={{ color: 'var(--color-text-secondary)' }}>
                            {formatPct(row.production.recovery, 0, intlLocale)}
                          </span>
                          <span style={{ color: 'var(--color-text-tertiary)' }}> → </span>
                          <strong style={{ color: 'var(--color-text-primary)' }}>
                            {formatPct(row.candidate.recovery, 0, intlLocale)}
                          </strong>
                          {isFiniteNumber(row.deltas.recovery) && Math.abs(row.deltas.recovery) >= 0.05 && (
                            <div
                              style={{
                                fontSize: 'var(--font-size-label)',
                                color: 'var(--color-text-tertiary)',
                              }}
                            >
                              {formatSignedDelta(row.deltas.recovery, 'pt', 1, intlLocale)}
                            </div>
                          )}
                        </td>

                        <td className="font-numeric py-2.5 pr-4 whitespace-nowrap">
                          <span style={{ color: 'var(--color-text-secondary)' }}>
                            {formatNumber(row.production.avg_hrv, 0, intlLocale)}
                          </span>
                          <span style={{ color: 'var(--color-text-tertiary)' }}> → </span>
                          <strong style={{ color: 'var(--color-text-primary)' }}>
                            {formatNumber(row.candidate.avg_hrv, 0, intlLocale)}
                          </strong>
                        </td>

                        <td className="font-numeric py-2.5 pr-4 whitespace-nowrap">
                          <span style={{ color: 'var(--color-text-secondary)' }}>
                            {formatNumber(row.production.resting_hr, 0, intlLocale)}
                          </span>
                          <span style={{ color: 'var(--color-text-tertiary)' }}> → </span>
                          <strong style={{ color: 'var(--color-text-primary)' }}>
                            {formatNumber(row.candidate.resting_hr, 0, intlLocale)}
                          </strong>
                        </td>

                        <td className="font-numeric py-2.5 pr-4 whitespace-nowrap">
                          <span style={{ color: 'var(--color-text-secondary)' }}>
                            {formatDurationMin(row.production.total_sleep_min)}
                          </span>
                          <span style={{ color: 'var(--color-text-tertiary)' }}> → </span>
                          <strong style={{ color: 'var(--color-text-primary)' }}>
                            {formatDurationMin(row.candidate.total_sleep_min)}
                          </strong>
                        </td>

                        <td className="font-numeric py-2.5 pr-4 whitespace-nowrap">
                          <span style={{ color: 'var(--color-text-secondary)' }}>
                            {formatNumber(row.production.strain, 1, intlLocale)}
                          </span>
                          <span style={{ color: 'var(--color-text-tertiary)' }}> → </span>
                          <strong style={{ color: 'var(--color-pillar-strain)' }}>
                            {formatNumber(row.candidate.strain, 1, intlLocale)}
                          </strong>
                        </td>

                        <td className="font-numeric py-2.5 whitespace-nowrap">
                          <span style={{ color: 'var(--color-text-secondary)' }}>
                            {formatNumber(row.production.hybrid_load, 0, intlLocale)}
                          </span>
                          <span style={{ color: 'var(--color-text-tertiary)' }}> → </span>
                          <strong style={{ color: 'var(--color-text-primary)' }}>
                            {formatNumber(row.candidate.hybrid_load, 0, intlLocale)}
                          </strong>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          {/* Observational snapshot metrics */}
          <section className="surface-card space-y-4 p-6">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div>
                <h2
                  className="font-semibold"
                  style={{
                    fontSize: 'var(--font-size-subtitle)',
                    color: 'var(--color-text-primary)',
                  }}
                >
                  {t('lab.waveBTitle')}
                </h2>
                <p
                  className="mt-0.5"
                  style={{
                    fontSize: 'var(--font-size-caption)',
                    color: 'var(--color-text-secondary)',
                  }}
                >
                  {t('lab.waveBDesc')}
                </p>
              </div>
              <StatusPill label={t('lab.observationalBadge')} tone="neutral" />
            </div>

            {orderedResultDays.length === 0 ? (
              <p
                style={{
                  fontSize: 'var(--font-size-caption)',
                  color: 'var(--color-text-secondary)',
                }}
              >
                {t('lab.noBiometricData')}
              </p>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full border-collapse text-left">
                  <thead>
                    <tr
                      className="border-b"
                      style={{ borderColor: 'var(--color-border-subtle)' }}
                    >
                      <th className="section-label py-2 pr-4">{t('lab.colDay')}</th>
                      <th className="section-label py-2 pr-4">{t('lab.colRespRate')}</th>
                      <th className="section-label py-2 pr-4">{t('lab.colSkinTemp')}</th>
                      <th className="section-label py-2 pr-4">{t('lab.colCalories')}</th>
                      <th className="section-label py-2">{t('lab.colSpo2')}</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y" style={{ borderColor: 'var(--color-border-subtle)' }}>
                    {orderedResultDays.map((row) => {
                      const prod = row.production;
                      const cand = row.candidate;
                      return (
                        <tr
                          key={`wave-b-${row.day}`}
                          style={{ fontSize: 'var(--font-size-caption)' }}
                        >
                          <td className="font-numeric py-2.5 pr-4 whitespace-nowrap">
                            <span
                              className="font-semibold"
                              style={{ color: 'var(--color-text-primary)' }}
                            >
                              {formatDateMedium(row.day, intlLocale)}
                            </span>
                          </td>

                          <td className="font-numeric py-2.5 pr-4 whitespace-nowrap">
                            <span style={{ color: 'var(--color-text-secondary)' }}>
                              {formatNumber(prod.resp_rate_bpm, 1, intlLocale)}
                            </span>
                            <span style={{ color: 'var(--color-text-tertiary)' }}> → </span>
                            <strong style={{ color: 'var(--color-text-primary)' }}>
                              {formatNumber(cand.resp_rate_bpm, 1, intlLocale)}
                            </strong>
                          </td>

                          <td className="font-numeric py-2.5 pr-4 whitespace-nowrap">
                            <span style={{ color: 'var(--color-text-secondary)' }}>
                              {formatNumber(prod.skin_temp_dev_z, 2, intlLocale)}
                            </span>
                            <span style={{ color: 'var(--color-text-tertiary)' }}> → </span>
                            <strong style={{ color: 'var(--color-text-primary)' }}>
                              {formatNumber(cand.skin_temp_dev_z, 2, intlLocale)}
                            </strong>
                          </td>

                          <td className="font-numeric py-2.5 pr-4 whitespace-nowrap">
                            <span style={{ color: 'var(--color-text-secondary)' }}>
                              {formatNumber(prod.calories_kcal, 0, intlLocale)}
                            </span>
                            <span style={{ color: 'var(--color-text-tertiary)' }}> → </span>
                            <strong style={{ color: 'var(--color-text-primary)' }}>
                              {formatNumber(cand.calories_kcal, 0, intlLocale)}
                            </strong>
                          </td>

                          <td className="font-numeric py-2.5 whitespace-nowrap">
                            <span style={{ color: 'var(--color-text-secondary)' }}>
                              {formatPct(prod.spo2_pct, 1, intlLocale)}
                            </span>
                            <span style={{ color: 'var(--color-text-tertiary)' }}> → </span>
                            <strong style={{ color: 'var(--color-text-primary)' }}>
                              {formatPct(cand.spo2_pct, 1, intlLocale)}
                            </strong>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}

            <p
              style={{
                fontSize: 'var(--font-size-label)',
                color: 'var(--color-text-tertiary)',
              }}
            >
              {t('lab.spo2Footnote')}
            </p>
          </section>
        </div>
      )}
    </div>
  );
}
