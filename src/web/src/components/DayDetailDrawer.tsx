import { ArrowUpRight, X } from 'lucide-react';
import { Suspense, lazy, useEffect, useState } from 'react';
import { ApiError, api } from '../api/client';
import type {
  BaselineItemResponse,
  DailyMetricsItemResponse,
  DailySleepSessionResponse,
  DailyWorkoutSummaryResponse,
  HrIntradayResponse,
} from '../api/types';
import {
  formatDateFull,
  formatDurationMin,
  formatDurationSec,
  formatHrrDelta,
  formatNumber,
  formatPct,
  formatTime24,
  getCalibrationNightsText,
  getMetadataNumber,
  getRecoveryCssVar,
  getRecoveryProtocolLabel,
  getRecoveryStatusLabel,
  isFiniteNumber,
  lnRmssdToMs,
} from '../lib/format';
import type { MetricGlossaryId } from '../lib/glossary';
import { useI18n, type TranslationKey } from '../lib/i18n';
import { getSportLabel } from '../lib/sports';
import { HowToReadAccordion } from './HowToReadAccordion';
import { MetricRing } from './MetricRing';
import { SleepStagesBar } from './SleepStagesBar';
import { StatusPill } from './StatusPill';

const IntradayHrChart = lazy(() => import('../charts/IntradayHrChart'));

interface DayDetailDrawerProps {
  day: DailyMetricsItemResponse | null;
  nextDaySleepSessions?: DailySleepSessionResponse[];
  hrvBaseline?: BaselineItemResponse;
  rhrBaseline?: BaselineItemResponse;
  onClose: () => void;
  onOpenSleepNight?: (isoDay: string) => void;
}

const ZONE_BAR_CONFIG = [
  { key: '1', label: 'Z1', color: 'var(--color-zone-z1)' },
  { key: '2', label: 'Z2', color: 'var(--color-zone-z2)' },
  { key: '3', label: 'Z3', color: 'var(--color-zone-z3)' },
  { key: '4', label: 'Z4', color: 'var(--color-zone-z4)' },
  { key: '5', label: 'Z5', color: 'var(--color-zone-z5)' },
] as const;

type TranslateFn = (key: TranslationKey, vars?: Record<string, string | number>) => string;

function compareBandLabel(
  value: number | null,
  low: number | null,
  high: number | null,
  higherIsBetter: boolean,
  t: TranslateFn,
): { label: string; tone: 'teal' | 'high' | 'mid' | 'low' | 'calibrating' } {
  if (!isFiniteNumber(value) || !isFiniteNumber(low) || !isFiniteNumber(high)) {
    return { label: t('common.calibrating'), tone: 'calibrating' };
  }
  if (value > high) {
    return { label: t('common.aboveRange'), tone: higherIsBetter ? 'teal' : 'low' };
  }
  if (value < low) {
    return { label: t('common.belowRange'), tone: higherIsBetter ? 'low' : 'teal' };
  }
  return { label: t('common.inRangeCheck'), tone: 'teal' };
}

function getSkinTempConsumerStatus(
  devZ: number | null | undefined,
  hasRawNight: boolean,
  t: TranslateFn,
): { label: string; detail: string; tone: 'teal' | 'mid' | 'neutral' | 'calibrating' } {
  if (!isFiniteNumber(devZ)) {
    if (hasRawNight) {
      return {
        label: t('common.calibrating'),
        detail: t('heart.respNeedNights'),
        tone: 'calibrating',
      };
    }
    return {
      label: t('common.unavailable'),
      detail: t('drawer.skinTempUnavailableDesc'),
      tone: 'neutral',
    };
  }
  const absDev = Math.abs(devZ);
  if (absDev <= 1) {
    return {
      label: t('common.inRangeCheck'),
      detail: t('heart.skinTempNormalDesc'),
      tone: 'teal',
    };
  }
  if (absDev <= 2) {
    return {
      label: t('common.slightDeviation'),
      detail: t('heart.skinTempSlightDesc'),
      tone: 'mid',
    };
  }
  return {
    label: t('common.outOfBandCap'),
    detail: t('heart.skinTempOutDesc'),
    tone: 'mid',
  };
}

function WorkoutCompactCard({ workout }: { workout: DailyWorkoutSummaryResponse }) {
  const { locale, intlLocale, t } = useI18n();
  const durationSec = Math.max(
    0,
    Math.round((new Date(workout.end_ts).getTime() - new Date(workout.start_ts).getTime()) / 1000),
  );
  const totalActiveZonePct = ZONE_BAR_CONFIG.reduce(
    (acc, z) => acc + (workout.zone_time_pct[z.key] ?? 0),
    0,
  );
  const metaParts: string[] = [formatDurationSec(durationSec)];
  if (isFiniteNumber(workout.calories_kcal)) {
    metaParts.push(`${formatNumber(workout.calories_kcal, 0, intlLocale)} kcal`);
  }
  if (isFiniteNumber(workout.avg_hr)) {
    metaParts.push(
      `HR ${formatNumber(workout.avg_hr, 0, intlLocale)}${isFiniteNumber(workout.peak_hr) ? `/${formatNumber(workout.peak_hr, 0, intlLocale)}` : ''} bpm`,
    );
  }
  if (isFiniteNumber(workout.srpe)) {
    metaParts.push(`sRPE ${workout.srpe}/10`);
  }

  return (
    <div
      className="wh-activity-row flex-col !items-stretch gap-3 !p-3.5 !pr-4"
      style={{
        backgroundColor: 'var(--color-bg-surface)',
        borderColor: 'var(--color-border-subtle)',
      }}
    >
      <div className="flex items-center gap-3">
        <span className="wh-activity-pill wh-activity-pill-strain">
          {isFiniteNumber(workout.strain) ? formatNumber(workout.strain, 1, intlLocale) : '--'}
        </span>

        <div className="min-w-0 flex-1">
          <div
            className="truncate font-bold uppercase"
            style={{
              fontSize: 'var(--font-size-caption)',
              letterSpacing: '0.08em',
              color: 'var(--color-text-primary)',
            }}
          >
            {getSportLabel(workout.category, locale)}
          </div>
          <div
            className="font-numeric mt-0.5 truncate"
            style={{
              fontSize: 'var(--font-size-caption)',
              color: 'var(--color-text-secondary)',
            }}
          >
            {metaParts.join(' · ')}
          </div>
        </div>

        <div
          className="font-numeric shrink-0 text-right"
          style={{
            fontSize: 'var(--font-size-label)',
            color: 'var(--color-text-secondary)',
          }}
        >
          {formatTime24(workout.start_ts, intlLocale)} – {formatTime24(workout.end_ts, intlLocale)}
        </div>
      </div>

      <div
        className="grid grid-cols-3 gap-2 border-t pt-2.5"
        style={{ borderColor: 'var(--color-border-subtle)' }}
      >
        <div>
          <div
            className="section-label"
            style={{ fontSize: '10px', color: 'var(--color-text-tertiary)' }}
          >
            TRIMP
          </div>
          <div
            className="font-numeric font-bold"
            style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-primary)' }}
          >
            {formatNumber(workout.trimp, 0, intlLocale)}
          </div>
        </div>
        <div>
          <div
            className="section-label"
            style={{ fontSize: '10px', color: 'var(--color-text-tertiary)' }}
          >
            {t('workouts.hybridLoad')}
          </div>
          <div
            className="font-numeric font-bold"
            style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-primary)' }}
          >
            {formatNumber(workout.hybrid_load, 0, intlLocale)}
          </div>
        </div>
        <div>
          <div
            className="section-label"
            style={{ fontSize: '10px', color: 'var(--color-text-tertiary)' }}
          >
            HRR 1′ / 2′
          </div>
          <div
            className="font-numeric font-bold"
            style={{
              fontSize: 'var(--font-size-caption)',
              color: isFiniteNumber(workout.hrr_1min)
                ? 'var(--color-accent-teal)'
                : 'var(--color-text-tertiary)',
            }}
          >
            {isFiniteNumber(workout.hrr_1min) || isFiniteNumber(workout.hrr_2min)
              ? `${formatHrrDelta(workout.hrr_1min, 'bpm', intlLocale)} / ${formatHrrDelta(workout.hrr_2min, 'bpm', intlLocale)}`
              : '--'}
          </div>
        </div>
      </div>

      {totalActiveZonePct > 0 && (
        <div className="space-y-1">
          <div
            className="flex h-1.5 w-full overflow-hidden rounded-full"
            style={{ backgroundColor: 'var(--ring-track-color)' }}
          >
            {ZONE_BAR_CONFIG.map((z) => {
              const pct = workout.zone_time_pct[z.key] ?? 0;
              if (pct <= 0) return null;
              return (
                <div
                  key={z.key}
                  title={`${z.label}: ${formatPct(pct, 0, intlLocale)}`}
                  style={{ width: `${pct}%`, backgroundColor: z.color }}
                />
              );
            })}
          </div>
          <div className="flex justify-between">
            {ZONE_BAR_CONFIG.map((z) => (
              <span
                key={z.key}
                className="font-numeric"
                style={{ fontSize: '10px', color: 'var(--color-text-tertiary)' }}
              >
                {z.label} {formatPct(workout.zone_time_pct[z.key] ?? 0, 0, intlLocale)}
              </span>
            ))}
          </div>
        </div>
      )}

      {(workout.notes || workout.recovery_protocol) && (
        <div
          className="flex items-center justify-between gap-2 border-t pt-2"
          style={{
            borderColor: 'var(--color-border-subtle)',
            fontSize: 'var(--font-size-label)',
            color: 'var(--color-text-secondary)',
          }}
        >
          <span className="truncate">{workout.notes || t('drawer.recoveryProtocolFallback')}</span>
          <span className="shrink-0" style={{ color: 'var(--color-text-tertiary)' }}>
            {getRecoveryProtocolLabel(workout.recovery_protocol, locale)}
          </span>
        </div>
      )}

      <span
        aria-hidden="true"
        className="wh-activity-edge"
        style={{ backgroundColor: 'var(--color-pillar-strain)' }}
      />
    </div>
  );
}

export function DayDetailDrawer({
  day,
  nextDaySleepSessions = [],
  hrvBaseline,
  rhrBaseline,
  onClose,
  onOpenSleepNight,
}: DayDetailDrawerProps) {
  const { locale, intlLocale, t } = useI18n();
  const [intraday, setIntraday] = useState<HrIntradayResponse | null>(null);
  const [intradayLoading, setIntradayLoading] = useState(false);
  const [intradayError, setIntradayError] = useState<string | null>(null);

  const dayDeviceId = day?.device_id ?? null;
  const dayIso = day?.day ?? null;

  useEffect(() => {
    if (!day) return;
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === 'Escape') onClose();
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [day, onClose]);

  useEffect(() => {
    if (!dayDeviceId || !dayIso) {
      setIntraday(null);
      setIntradayLoading(false);
      setIntradayError(null);
      return;
    }

    const controller = new AbortController();
    setIntradayLoading(true);
    setIntradayError(null);
    setIntraday(null);

    api
      .getHrIntraday(dayDeviceId, dayIso, 5, controller.signal)
      .then((res) => {
        if (!controller.signal.aborted) {
          setIntraday(res);
        }
      })
      .catch((err) => {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        if (err instanceof ApiError && err.status === 401) return;
        if (!controller.signal.aborted) {
          setIntradayError(
            err instanceof ApiError ? err.detail : t('heart.intradayLoadError'),
          );
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) {
          setIntradayLoading(false);
        }
      });

    return () => controller.abort();
  }, [dayDeviceId, dayIso, t]);

  if (!day) return null;

  const isCalibrating = day.calibrating || day.recovery === null;
  const calibrationText = getCalibrationNightsText(hrvBaseline, isCalibrating, locale);

  const hrvMeanMs =
    hrvBaseline && isFiniteNumber(hrvBaseline.ewma_mean)
      ? lnRmssdToMs(hrvBaseline.ewma_mean)
      : null;
  const hrvLowMs =
    hrvBaseline &&
    isFiniteNumber(hrvBaseline.ewma_mean) &&
    isFiniteNumber(hrvBaseline.mad_sigma)
      ? lnRmssdToMs(hrvBaseline.ewma_mean - hrvBaseline.mad_sigma)
      : null;
  const hrvHighMs =
    hrvBaseline &&
    isFiniteNumber(hrvBaseline.ewma_mean) &&
    isFiniteNumber(hrvBaseline.mad_sigma)
      ? lnRmssdToMs(hrvBaseline.ewma_mean + hrvBaseline.mad_sigma)
      : null;

  const rhrMean = rhrBaseline?.ewma_mean ?? null;
  const rhrLow =
    rhrBaseline && isFiniteNumber(rhrBaseline.ewma_mean) && isFiniteNumber(rhrBaseline.mad_sigma)
      ? rhrBaseline.ewma_mean - rhrBaseline.mad_sigma
      : null;
  const rhrHigh =
    rhrBaseline && isFiniteNumber(rhrBaseline.ewma_mean) && isFiniteNumber(rhrBaseline.mad_sigma)
      ? rhrBaseline.ewma_mean + rhrBaseline.mad_sigma
      : null;

  const hrvComp = compareBandLabel(day.avg_hrv, hrvLowMs, hrvHighMs, true, t);
  const rhrComp = compareBandLabel(day.resting_hr, rhrLow, rhrHigh, false, t);

  const mainSleep = day.sleep_sessions.find((s) => !s.is_nap) ?? null;
  const dayNaps = day.sleep_sessions.filter((s) => s.is_nap);

  const caloriesBmr = getMetadataNumber(day.metadata, 'calories_bmr_kcal');
  const caloriesActive = getMetadataNumber(day.metadata, 'calories_active_kcal');
  const caloriesWorkouts = getMetadataNumber(day.metadata, 'calories_workouts_kcal');
  const skinTempRawNight = getMetadataNumber(day.metadata, 'skin_temp_raw_night');
  const skinTempStatus = getSkinTempConsumerStatus(
    day.skin_temp_dev_z,
    isFiniteNumber(skinTempRawNight),
    t,
  );
  const guideIds: MetricGlossaryId[] = isCalibrating
    ? ['baselines_calibrating', 'hrv', 'rhr', 'sleep_metrics', 'resp_rate', 'skin_temp', 'calories']
    : ['recovery', 'hrv', 'rhr', 'sleep_metrics', 'strain', 'resp_rate', 'skin_temp', 'calories'];

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end"
      role="dialog"
      aria-modal="true"
      aria-label={t('drawer.ariaLabel', { date: formatDateFull(day.day, intlLocale) })}
    >
      {/* Subtle backdrop */}
      <div
        className="fixed inset-0 transition-opacity"
        style={{ backgroundColor: 'var(--color-bg-canvas)', opacity: 0.72 }}
        onClick={onClose}
      />

      {/* 500px slide-over drawer */}
      <aside
        className="relative z-10 flex h-full w-full flex-col border-l"
        style={{
          maxWidth: 'var(--layout-drawer-width)',
          backgroundColor: 'var(--color-bg-surface-elevated)',
          borderColor: 'var(--color-border-strong)',
        }}
      >
        {/* Header */}
        <div
          className="flex items-start justify-between gap-4 border-b px-6 py-5"
          style={{ borderColor: 'var(--color-border-subtle)' }}
        >
          <div className="min-w-0">
            <div className="section-label">{t('drawer.sectionTitle')}</div>
            <h2
              className="mt-1 font-bold"
              style={{
                fontSize: 'var(--font-size-title)',
                color: 'var(--color-text-primary)',
              }}
            >
              {formatDateFull(day.day, intlLocale)}
            </h2>
            <div className="mt-2 flex flex-wrap gap-1.5">
              {isCalibrating && <StatusPill label={calibrationText} tone="calibrating" />}
              {!isCalibrating && day.confidence === 'low' && (
                <StatusPill label={t('common.initialBaseline')} tone="calibrating" />
              )}
              {day.provisional && <StatusPill label={t('common.dayInProgress')} tone="neutral" />}
              {day.baseline_stale && <StatusPill label={t('common.staleBaseline')} tone="mid" />}
            </div>
          </div>

          <button
            type="button"
            onClick={onClose}
            aria-label={t('workouts.closeDetailAria')}
            className="flex h-8 w-8 shrink-0 cursor-pointer items-center justify-center rounded-lg border transition-colors"
            style={{
              backgroundColor: 'var(--color-bg-surface)',
              borderColor: 'var(--color-border-default)',
              color: 'var(--color-text-secondary)',
            }}
          >
            <X size={16} />
          </button>
        </div>

        {/* Scrollable body */}
        <div className="flex-1 space-y-6 overflow-y-auto px-6 py-5">
          {/* 3-pillar compact rings */}
          <div className="surface-card grid grid-cols-3 gap-2 px-3 py-5">
            <MetricRing
              label={t('today.ringSleep')}
              valueText={
                isFiniteNumber(day.sleep_performance_pct)
                  ? formatPct(day.sleep_performance_pct, 0, intlLocale)
                  : formatDurationMin(day.total_sleep_min)
              }
              sublabel={
                day.total_sleep_min !== null
                  ? formatDurationMin(day.total_sleep_min)
                  : dayNaps.length > 0
                    ? `${dayNaps.length} ${dayNaps.length === 1 ? t('common.napSingular') : t('common.napPlural')}`
                    : t('today.noSleepDetected')
              }
              progress={
                isFiniteNumber(day.sleep_performance_pct)
                  ? day.sleep_performance_pct / 100
                  : null
              }
              colorCssVar="var(--color-pillar-sleep)"
              compact
              size={84}
            />

            <MetricRing
              label={t('today.ringRecovery')}
              valueText={isCalibrating ? '--%' : formatPct(day.recovery, 0, intlLocale)}
              sublabel={getRecoveryStatusLabel(day.recovery_band, isCalibrating, locale)}
              progress={isFiniteNumber(day.recovery) ? day.recovery / 100 : null}
              colorCssVar={getRecoveryCssVar(day.recovery_band, isCalibrating)}
              calibrating={isCalibrating}
              compact
              size={84}
            />

            <MetricRing
              label={t('today.ringStrain')}
              valueText={formatNumber(day.strain, 1, intlLocale)}
              sublabel={`${t('workouts.hybridShort')} ${formatNumber(day.hybrid_load, 0, intlLocale)}`}
              progress={isFiniteNumber(day.strain) ? day.strain / 21 : null}
              colorCssVar="var(--color-pillar-strain)"
              compact
              size={84}
            />
          </div>

          {/* 24h continuous HR curve (strictly lazy-loaded) */}
          <section className="space-y-3">
            <div className="flex items-center justify-between gap-2">
              <h3 className="section-label">{t('drawer.hr24hTitle')}</h3>
              <span
                className="font-numeric"
                style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
              >
                00:00–24:00
              </span>
            </div>
            <div className="surface-card p-4">
              <Suspense
                fallback={
                  <div
                    className="h-[220px] animate-pulse rounded-lg"
                    style={{ backgroundColor: 'var(--color-bg-surface-elevated)' }}
                  />
                }
              >
                <IntradayHrChart
                  data={intraday}
                  loading={intradayLoading}
                  error={intradayError}
                  sleepSessions={[...day.sleep_sessions, ...nextDaySleepSessions]}
                  workouts={day.workouts}
                  height={190}
                  compact
                />
              </Suspense>
            </div>
          </section>

          {/* Sleep section */}
          <section className="space-y-3">
            <div className="flex items-center justify-between">
              <h3 className="section-label">{t('drawer.sleepAndStages')}</h3>
              {onOpenSleepNight && (day.total_sleep_min !== null || dayNaps.length > 0) && (
                <button
                  type="button"
                  onClick={() => {
                    onClose();
                    onOpenSleepNight(day.day);
                  }}
                  className="inline-flex cursor-pointer items-center gap-1 font-medium transition-opacity hover:opacity-80"
                  style={{
                    fontSize: 'var(--font-size-caption)',
                    color: 'var(--color-pillar-sleep)',
                  }}
                >
                  {t('drawer.openInSleep')} <ArrowUpRight size={13} />
                </button>
              )}
            </div>

            {day.total_sleep_min !== null ? (
              <div className="surface-card space-y-4 p-4">
                <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                  <div>
                    <div style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}>
                      {t('drawer.window')}
                    </div>
                    <div
                      className="font-numeric mt-0.5 font-bold"
                      style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-primary)' }}
                    >
                      {formatTime24(day.sleep_start, intlLocale)} – {formatTime24(day.sleep_end, intlLocale)}
                    </div>
                  </div>
                  <div>
                    <div style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}>
                      {t('sleep.efficiency')}
                    </div>
                    <div
                      className="font-numeric mt-0.5 font-bold"
                      style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-primary)' }}
                    >
                      {formatPct(day.efficiency, 0, intlLocale)}
                    </div>
                  </div>
                  <div>
                    <div style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}>
                      SPT / WASO
                    </div>
                    <div
                      className="font-numeric mt-0.5 font-bold"
                      style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-primary)' }}
                    >
                      {formatDurationMin(day.spt_min)} / {formatDurationMin(day.waso_min)}
                    </div>
                  </div>
                  <div>
                    <div style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}>
                      {t('drawer.awakenings')}
                    </div>
                    <div
                      className="font-numeric mt-0.5 font-bold"
                      style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-primary)' }}
                    >
                      {isFiniteNumber(day.disturbances) ? day.disturbances : '--'}
                    </div>
                  </div>
                </div>

                <SleepStagesBar
                  deepMin={day.deep_min}
                  remMin={day.rem_min}
                  lightMin={day.light_min}
                  wakeMin={day.waso_min}
                  unknownMin={mainSleep?.unknown_min}
                />
              </div>
            ) : (
              <div
                className="surface-card px-4 py-3"
                style={{
                  fontSize: 'var(--font-size-caption)',
                  color: 'var(--color-text-secondary)',
                }}
              >
                {t('drawer.noMainSleep')}
              </div>
            )}

            {dayNaps.length > 0 && (
              <div className="surface-card px-4 py-3">
                <div className="mb-2">
                  <span className="section-label">
                    {dayNaps.length === 1
                      ? t('today.nap')
                      : `${t('sleep.napsLabel')} (${dayNaps.length})`}
                  </span>
                </div>
                <div className="flex flex-wrap gap-2">
                  {dayNaps.map((nap) => (
                    <span
                      key={nap.start_ts}
                      className="font-numeric rounded-full border px-2.5 py-1"
                      style={{
                        backgroundColor: 'var(--color-bg-surface-elevated)',
                        borderColor: 'var(--color-border-subtle)',
                        fontSize: 'var(--font-size-caption)',
                        color: 'var(--color-text-primary)',
                      }}
                    >
                      {formatTime24(nap.start_ts, intlLocale)} – {formatTime24(nap.end_ts, intlLocale)} ·{' '}
                      {formatDurationMin(nap.tst_min)}
                    </span>
                  ))}
                </div>
              </div>
            )}
          </section>

          {/* Values vs Baseline */}
          <section className="space-y-3">
            <h3 className="section-label">{t('drawer.heartVsBaseline')}</h3>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div className="surface-card p-4">
                <div className="flex items-center justify-between gap-2">
                  <span className="section-label">HRV (RMSSD)</span>
                  <StatusPill label={hrvComp.label} tone={hrvComp.tone} />
                </div>
                <div
                  className="text-metric mt-2"
                  style={{ color: 'var(--color-pillar-hrv)' }}
                >
                  {isFiniteNumber(day.avg_hrv) ? `${formatNumber(day.avg_hrv, 0, intlLocale)} ms` : '--'}
                </div>
                <div
                  className="font-numeric mt-1"
                  style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-tertiary)' }}
                >
                  {isFiniteNumber(hrvLowMs) && isFiniteNumber(hrvHighMs) && isFiniteNumber(hrvMeanMs)
                    ? t('drawer.bandSummary', {
                        low: formatNumber(hrvLowMs, 0, intlLocale),
                        high: formatNumber(hrvHighMs, 0, intlLocale),
                        unit: 'ms',
                        mean: formatNumber(hrvMeanMs, 0, intlLocale),
                      })
                    : t('drawer.bandCalibrating')}
                </div>
              </div>

              <div className="surface-card p-4">
                <div className="flex items-center justify-between gap-2">
                  <span className="section-label">{t('drawer.rhrNocturnal')}</span>
                  <StatusPill label={rhrComp.label} tone={rhrComp.tone} />
                </div>
                <div
                  className="text-metric mt-2"
                  style={{ color: 'var(--color-text-primary)' }}
                >
                  {isFiniteNumber(day.resting_hr) ? `${formatNumber(day.resting_hr, 0, intlLocale)} bpm` : '--'}
                </div>
                <div
                  className="font-numeric mt-1"
                  style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-tertiary)' }}
                >
                  {isFiniteNumber(rhrLow) && isFiniteNumber(rhrHigh) && isFiniteNumber(rhrMean)
                    ? t('drawer.bandSummary', {
                        low: formatNumber(rhrLow, 0, intlLocale),
                        high: formatNumber(rhrHigh, 0, intlLocale),
                        unit: 'bpm',
                        mean: formatNumber(rhrMean, 0, intlLocale),
                      })
                    : t('drawer.bandCalibrating')}
                </div>
              </div>
            </div>
          </section>

          {/* Daily calories */}
          <section className="space-y-3">
            <div className="flex items-center justify-between gap-2">
              <h3 className="section-label">{t('drawer.dailyCalories')}</h3>
              {day.provisional && <StatusPill label={t('common.partial')} tone="neutral" />}
            </div>
            <div className="surface-card p-4">
              <div className="flex items-baseline justify-between gap-2">
                <span
                  className="text-metric"
                  style={{ color: 'var(--color-text-primary)' }}
                >
                  {isFiniteNumber(day.calories_kcal)
                    ? `${formatNumber(day.calories_kcal, 0, intlLocale)} kcal`
                    : '--'}
                </span>
                <span
                  style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
                >
                  {day.provisional ? t('drawer.accumulating') : t('drawer.est24h')}
                </span>
              </div>

              <div
                className="mt-4 grid grid-cols-3 gap-3 border-t pt-3"
                style={{ borderColor: 'var(--color-border-subtle)' }}
              >
                <div>
                  <div style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}>
                    {t('drawer.bmrLabel')}
                  </div>
                  <div
                    className="font-numeric mt-0.5 font-bold"
                    style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-primary)' }}
                  >
                    {isFiniteNumber(caloriesBmr)
                      ? `${formatNumber(caloriesBmr, 0, intlLocale)} kcal`
                      : '--'}
                  </div>
                </div>
                <div>
                  <div style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}>
                    {t('drawer.dailyActivityLabel')}
                  </div>
                  <div
                    className="font-numeric mt-0.5 font-bold"
                    style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-primary)' }}
                  >
                    {isFiniteNumber(caloriesActive)
                      ? `${formatNumber(caloriesActive, 0, intlLocale)} kcal`
                      : '--'}
                  </div>
                </div>
                <div>
                  <div style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}>
                    {t('drawer.workoutsLabel')}
                  </div>
                  <div
                    className="font-numeric mt-0.5 font-bold"
                    style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-primary)' }}
                  >
                    {isFiniteNumber(caloriesWorkouts)
                      ? `${formatNumber(caloriesWorkouts, 0, intlLocale)} kcal`
                      : '--'}
                  </div>
                </div>
              </div>

              <p
                className="mt-3"
                style={{
                  fontSize: 'var(--font-size-label)',
                  color: 'var(--color-text-tertiary)',
                }}
              >
                {day.provisional
                  ? t('heart.caloriesProvisional')
                  : t('drawer.caloriesFullDesc')}
              </p>
            </div>
          </section>

          {/* Nocturnal biometrics */}
          <section className="space-y-3">
            <h3 className="section-label">{t('drawer.nocturnalBiometrics')}</h3>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div className="surface-card p-4">
                <div className="section-label">{t('heart.respRateTitle')}</div>
                <div
                  className="text-metric mt-2"
                  style={{ color: 'var(--color-text-primary)' }}
                >
                  {isFiniteNumber(day.resp_rate_bpm)
                    ? `${formatNumber(day.resp_rate_bpm, 1, intlLocale)} ${t('common.unitBreathsPerMin')}`
                    : '--'}
                </div>
                <div
                  className="mt-1"
                  style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
                >
                  {t('drawer.observationalEst')}
                </div>
              </div>

              <div className="surface-card p-4">
                <div className="flex items-center justify-between gap-2">
                  <span className="section-label">{t('heart.skinTempTitle')}</span>
                  <StatusPill label={skinTempStatus.label} tone={skinTempStatus.tone} />
                </div>
                <div
                  className="mt-2 font-semibold"
                  style={{ fontSize: 'var(--font-size-body)', color: 'var(--color-text-primary)' }}
                >
                  {t('drawer.nocturnalVariation')}
                </div>
                <div
                  className="mt-1"
                  style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
                >
                  {skinTempStatus.detail}
                </div>
              </div>
            </div>
          </section>

          {/* Day's workouts */}
          <section className="space-y-3">
            <h3 className="section-label">
              {t('drawer.dayWorkoutsTitle', { count: day.workouts.length })}
            </h3>
            {day.workouts.length > 0 ? (
              <div className="space-y-2.5">
                {day.workouts.map((wk) => (
                  <WorkoutCompactCard key={wk.workout_id} workout={wk} />
                ))}
              </div>
            ) : (
              <div
                className="surface-card px-4 py-3"
                style={{
                  fontSize: 'var(--font-size-caption)',
                  color: 'var(--color-text-secondary)',
                }}
              >
                {t('drawer.noWorkoutsDay')}
              </div>
            )}
          </section>

          {/* How to read accordion */}
          <HowToReadAccordion metricIds={guideIds} />
        </div>
      </aside>
    </div>
  );
}
