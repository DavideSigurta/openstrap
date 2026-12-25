import {
  ArrowRight,
  Calendar,
  Check,
  ChevronLeft,
  ChevronRight,
  Flame,
  Footprints,
  HeartPulse,
  Moon,
} from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';
import type { BaselineItemResponse, DailyMetricsItemResponse } from '../api/types';
import { EmptyState } from '../components/EmptyState';
import { MetricInfoPopover } from '../components/MetricInfoPopover';
import { MetricRing } from '../components/MetricRing';
import { SleepStagesBar } from '../components/SleepStagesBar';
import { StatusPill } from '../components/StatusPill';
import {
  formatDateFull,
  formatDateMedium,
  formatDurationMin,
  formatNumber,
  formatPct,
  formatSignedDelta,
  formatTime24,
  getCalibrationNightsText,
  getRecoveryCssVar,
  getRecoveryStatusLabel,
  isFiniteNumber,
  lnRmssdToMs,
  shiftIsoDay,
  toIsoDay,
} from '../lib/format';
import type { MetricGlossaryId } from '../lib/glossary';
import { useI18n } from '../lib/i18n';
import type { AppRoute } from '../lib/router';
import { getSportLabel } from '../lib/sports';

interface TodayViewProps {
  dailyItems: DailyMetricsItemResponse[];
  baselinesByDay: Map<string, { hrv?: BaselineItemResponse; rhr?: BaselineItemResponse }>;
  loading: boolean;
  onNavigate: (route: AppRoute) => void;
  onOpenDayDrawer: (day: DailyMetricsItemResponse) => void;
  onOpenGuide: (metricId: MetricGlossaryId) => void;
}

export function TodayView({
  dailyItems,
  baselinesByDay,
  loading,
  onNavigate,
  onOpenDayDrawer,
  onOpenGuide,
}: TodayViewProps) {
  const { locale, intlLocale, t } = useI18n();

  const chronologicalDays = useMemo(
    () => [...dailyItems].sort((a, b) => a.day.localeCompare(b.day)),
    [dailyItems],
  );

  const defaultDay = dailyItems[0]?.day ?? null;
  const [selectedDayIso, setSelectedDayIso] = useState<string | null>(defaultDay);

  useEffect(() => {
    if (!selectedDayIso || !dailyItems.some((d) => d.day === selectedDayIso)) {
      setSelectedDayIso(defaultDay);
    }
  }, [defaultDay, dailyItems, selectedDayIso]);

  const selectedChronoIdx = useMemo(
    () => chronologicalDays.findIndex((d) => d.day === selectedDayIso),
    [chronologicalDays, selectedDayIso],
  );

  const activeDay = useMemo(
    () => dailyItems.find((d) => d.day === selectedDayIso) ?? dailyItems[0] ?? null,
    [dailyItems, selectedDayIso],
  );

  const formatDaySwitcherLabel = (isoDay: string): string => {
    const todayIso = toIsoDay(new Date());
    if (isoDay === todayIso) return t('common.today');
    if (isoDay === shiftIsoDay(todayIso, -1)) return t('common.yesterday');
    return formatDateMedium(isoDay, intlLocale).toUpperCase();
  };

  if (loading && dailyItems.length === 0) {
    return (
      <div className="space-y-6">
        <div className="surface-card h-64 animate-pulse" />
        <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
          <div className="surface-card h-44 animate-pulse" />
          <div className="surface-card h-44 animate-pulse" />
          <div className="surface-card h-44 animate-pulse" />
        </div>
        <div className="surface-card h-36 animate-pulse" />
      </div>
    );
  }

  if (!activeDay) {
    return (
      <EmptyState
        icon={<Calendar size={20} strokeWidth={1.75} />}
        title={t('today.emptyTitle')}
        description={t('today.emptyDesc')}
      />
    );
  }

  const dayBaselines = baselinesByDay.get(activeDay.day);
  const hrvBase = dayBaselines?.hrv;
  const rhrBase = dayBaselines?.rhr;

  const isCalibrating = activeDay.calibrating || activeDay.recovery === null;
  const calibrationText = getCalibrationNightsText(hrvBase, isCalibrating, locale);

  const hrvMeanMs =
    hrvBase && isFiniteNumber(hrvBase.ewma_mean) ? lnRmssdToMs(hrvBase.ewma_mean) : null;
  const hrvDeltaMs =
    isFiniteNumber(activeDay.avg_hrv) && isFiniteNumber(hrvMeanMs)
      ? activeDay.avg_hrv - hrvMeanMs
      : null;
  const rhrDelta =
    isFiniteNumber(activeDay.resting_hr) && rhrBase && isFiniteNumber(rhrBase.ewma_mean)
      ? activeDay.resting_hr - rhrBase.ewma_mean
      : null;

  let checkedMetrics = 0;
  let inRangeMetrics = 0;

  if (
    isFiniteNumber(activeDay.avg_hrv) &&
    hrvBase &&
    hrvBase.confidence !== 'calibrating' &&
    isFiniteNumber(hrvBase.ewma_mean) &&
    isFiniteNumber(hrvBase.mad_sigma)
  ) {
    checkedMetrics += 1;
    const hrvLow = lnRmssdToMs(hrvBase.ewma_mean - hrvBase.mad_sigma);
    const hrvHigh = lnRmssdToMs(hrvBase.ewma_mean + hrvBase.mad_sigma);
    if (isFiniteNumber(hrvLow) && isFiniteNumber(hrvHigh) && activeDay.avg_hrv >= hrvLow && activeDay.avg_hrv <= hrvHigh) {
      inRangeMetrics += 1;
    }
  }
  if (
    isFiniteNumber(activeDay.resting_hr) &&
    rhrBase &&
    rhrBase.confidence !== 'calibrating' &&
    isFiniteNumber(rhrBase.ewma_mean) &&
    isFiniteNumber(rhrBase.mad_sigma)
  ) {
    checkedMetrics += 1;
    const rhrLow = rhrBase.ewma_mean - rhrBase.mad_sigma;
    const rhrHigh = rhrBase.ewma_mean + rhrBase.mad_sigma;
    if (activeDay.resting_hr >= rhrLow && activeDay.resting_hr <= rhrHigh) {
      inRangeMetrics += 1;
    }
  }
  if (isFiniteNumber(activeDay.skin_temp_dev_z)) {
    checkedMetrics += 1;
    if (Math.abs(activeDay.skin_temp_dev_z) <= 1.5) {
      inRangeMetrics += 1;
    }
  }

  const allInRange = checkedMetrics > 0 && inRangeMetrics === checkedMetrics;

  const recoveryProgress =
    !isCalibrating && isFiniteNumber(activeDay.recovery) ? activeDay.recovery / 100 : null;
  const sleepProgress = isFiniteNumber(activeDay.sleep_performance_pct)
    ? Math.min(1, activeDay.sleep_performance_pct / 100)
    : null;
  const strainProgress = isFiniteNumber(activeDay.strain) ? Math.min(1, activeDay.strain / 21) : null;

  const mainSleep = activeDay.sleep_sessions.find((s) => !s.is_nap) ?? null;
  const napsCount = activeDay.sleep_sessions.filter((s) => s.is_nap).length;

  const canGoPrev = selectedChronoIdx > 0;
  const canGoNext = selectedChronoIdx >= 0 && selectedChronoIdx < chronologicalDays.length - 1;

  const sortedSleepSessions = [...activeDay.sleep_sessions].sort((a, b) =>
    a.start_ts.localeCompare(b.start_ts),
  );
  const sortedWorkouts = [...activeDay.workouts].sort((a, b) =>
    a.start_ts.localeCompare(b.start_ts),
  );

  return (
    <div className="space-y-6">
      {/* Contextual day strip with date switcher */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-3">
          <div className="wh-date-switcher">
            <button
              type="button"
              aria-label={t('common.prevDay')}
              disabled={!canGoPrev}
              onClick={() => {
                const prev = chronologicalDays[selectedChronoIdx - 1];
                if (prev) setSelectedDayIso(prev.day);
              }}
              className="rounded-full p-1.5 transition-opacity disabled:opacity-30"
              style={{ color: 'var(--color-text-secondary)' }}
            >
              <ChevronLeft size={15} strokeWidth={1.75} />
            </button>
            <span className="wh-date-switcher-label" title={formatDateFull(activeDay.day, intlLocale)}>
              {formatDaySwitcherLabel(activeDay.day)}
            </span>
            <button
              type="button"
              aria-label={t('common.nextDay')}
              disabled={!canGoNext}
              onClick={() => {
                const next = chronologicalDays[selectedChronoIdx + 1];
                if (next) setSelectedDayIso(next.day);
              }}
              className="rounded-full p-1.5 transition-opacity disabled:opacity-30"
              style={{ color: 'var(--color-text-secondary)' }}
            >
              <ChevronRight size={15} strokeWidth={1.75} />
            </button>
          </div>

          <span
            className="hidden sm:inline"
            style={{
              fontSize: 'var(--font-size-caption)',
              color: 'var(--color-text-tertiary)',
            }}
          >
            {formatDateFull(activeDay.day, intlLocale)}
          </span>

          {activeDay.provisional && <StatusPill label={t('common.dayInProgress')} tone="neutral" />}
          {!isCalibrating && activeDay.confidence === 'low' && (
            <StatusPill label={t('common.initialBaseline')} tone="calibrating" />
          )}
          {activeDay.baseline_stale && <StatusPill label={t('common.staleBaseline')} tone="mid" />}
        </div>

        <button
          type="button"
          onClick={() => onOpenDayDrawer(activeDay)}
          className="btn-secondary inline-flex items-center gap-1.5 px-3 py-1.5 text-xs"
        >
          <span>{t('today.dayDetailBtn')}</span>
          <ArrowRight size={13} strokeWidth={1.75} />
        </button>
      </div>

      {/* Calm slate calibration banner when < 4 valid nights */}
      {isCalibrating && (
        <div
          className="flex flex-wrap items-center justify-between gap-3 rounded-xl border px-4 py-3.5"
          style={{
            backgroundColor: 'var(--color-recovery-calibrating-bg)',
            borderColor: 'var(--color-border-default)',
          }}
        >
          <div className="flex items-center gap-3">
            <span
              className="h-2 w-2 shrink-0 rounded-full"
              style={{ backgroundColor: 'var(--color-recovery-calibrating)' }}
            />
            <div>
              <div
                className="tabular-nums font-medium"
                style={{
                  fontSize: 'var(--font-size-body)',
                  color: 'var(--color-text-primary)',
                }}
              >
                {t('today.calibratingBannerTitle', { progress: calibrationText })}
              </div>
              <p
                style={{
                  fontSize: 'var(--font-size-caption)',
                  color: 'var(--color-text-secondary)',
                }}
              >
                {t('today.calibratingBannerDesc')}
              </p>
            </div>
          </div>
          <MetricInfoPopover metricId="baselines_calibrating" onOpenGuide={onOpenGuide} align="right" />
        </div>
      )}

      {/* Hero: 3 pillar SVG rings (Sleep · Recovery · Strain) */}
      <section className="surface-card px-6 py-8">
        <div className="grid grid-cols-1 gap-8 md:grid-cols-3">
          <MetricRing
            label={t('today.ringSleep')}
            valueText={formatPct(activeDay.sleep_performance_pct, 0, intlLocale)}
            sublabel={
              isFiniteNumber(activeDay.total_sleep_min)
                ? t('today.ringSleepOf', {
                    actual: formatDurationMin(activeDay.total_sleep_min),
                    target: formatDurationMin(activeDay.sleep_target_min),
                  })
                : t('today.noSleepDetected')
            }
            progress={sleepProgress}
            colorCssVar="var(--color-pillar-sleep)"
            infoSlot={<MetricInfoPopover metricId="sleep_metrics" onOpenGuide={onOpenGuide} />}
          />

          <MetricRing
            label={t('today.ringRecovery')}
            valueText={isCalibrating ? '--%' : formatPct(activeDay.recovery, 0, intlLocale)}
            sublabel={
              isCalibrating
                ? calibrationText
                : getRecoveryStatusLabel(activeDay.recovery_band, false, locale)
            }
            progress={recoveryProgress}
            colorCssVar={getRecoveryCssVar(activeDay.recovery_band, isCalibrating)}
            calibrating={isCalibrating}
            infoSlot={<MetricInfoPopover metricId="recovery" onOpenGuide={onOpenGuide} />}
          />

          <MetricRing
            label={t('today.ringStrain')}
            valueText={formatNumber(activeDay.strain, 1, intlLocale)}
            sublabel={
              isFiniteNumber(activeDay.hybrid_load) && activeDay.hybrid_load > 0
                ? t('today.hybridLoadSub', { value: formatNumber(activeDay.hybrid_load, 0, intlLocale) })
                : activeDay.provisional
                  ? t('today.strainInProgress')
                  : t('today.strainDaily')
            }
            progress={strainProgress}
            colorCssVar="var(--color-pillar-strain)"
            infoSlot={<MetricInfoPopover metricId="strain" onOpenGuide={onOpenGuide} align="right" />}
          />
        </div>
      </section>

      {/* Compact summary cards: Health Monitor, Last Night, Energy & Steps */}
      <section className="grid grid-cols-1 gap-4 md:grid-cols-3">
        {/* Card 1: Health Monitor */}
        <div
          role="button"
          tabIndex={0}
          onClick={() => onNavigate('/heart')}
          onKeyDown={(ev) => {
            if (ev.key === 'Enter' || ev.key === ' ') {
              ev.preventDefault();
              onNavigate('/heart');
            }
          }}
          className="surface-card-interactive flex cursor-pointer flex-col justify-between p-5 text-left"
        >
          <div>
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <HeartPulse size={15} strokeWidth={1.75} style={{ color: 'var(--color-accent-teal)' }} />
                <span className="section-label">{t('today.healthMonitor')}</span>
              </div>
              {checkedMetrics > 0 ? (
                <span className={allInRange ? 'wh-pill-in-range' : 'wh-pill-caution'}>
                  {allInRange && <Check size={11} strokeWidth={2.5} />}
                  {t('today.metricsInRange', { inRange: inRangeMetrics, checked: checkedMetrics })}
                </span>
              ) : (
                <span className="wh-pill-neutral">{t('common.calibrating')}</span>
              )}
            </div>

            <div className="mt-4 grid grid-cols-2 gap-4">
              <div>
                <div className="section-label" style={{ fontSize: '10px' }}>
                  HRV
                </div>
                <div
                  className="text-kpi mt-1"
                  style={{ color: 'var(--color-text-primary)' }}
                >
                  {isFiniteNumber(activeDay.avg_hrv) ? formatNumber(activeDay.avg_hrv, 0, intlLocale) : '--'}
                  <span
                    className="ml-1 font-normal"
                    style={{
                      fontFamily: 'var(--font-family-sans)',
                      fontSize: 'var(--font-size-caption)',
                      color: 'var(--color-text-tertiary)',
                    }}
                  >
                    ms
                  </span>
                </div>
                <div
                  className="tabular-nums mt-1"
                  style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
                >
                  {hrvDeltaMs !== null
                    ? t('today.vsNorm', { delta: formatSignedDelta(hrvDeltaMs, 'ms', 0, intlLocale) })
                    : isCalibrating
                      ? t('common.calibrating')
                      : t('common.noBaseline')}
                </div>
              </div>

              <div>
                <div className="section-label" style={{ fontSize: '10px' }}>
                  RHR
                </div>
                <div
                  className="text-kpi mt-1"
                  style={{ color: 'var(--color-text-primary)' }}
                >
                  {isFiniteNumber(activeDay.resting_hr) ? formatNumber(activeDay.resting_hr, 0, intlLocale) : '--'}
                  <span
                    className="ml-1 font-normal"
                    style={{
                      fontFamily: 'var(--font-family-sans)',
                      fontSize: 'var(--font-size-caption)',
                      color: 'var(--color-text-tertiary)',
                    }}
                  >
                    bpm
                  </span>
                </div>
                <div
                  className="tabular-nums mt-1"
                  style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
                >
                  {rhrDelta !== null
                    ? t('today.vsNorm', { delta: formatSignedDelta(rhrDelta, 'bpm', 0, intlLocale) })
                    : isCalibrating
                      ? t('common.calibrating')
                      : t('common.noBaseline')}
                </div>
              </div>
            </div>
          </div>

          <div
            className="mt-5 flex items-center justify-between border-t pt-3"
            style={{
              borderColor: 'var(--color-border-subtle)',
              fontSize: 'var(--font-size-caption)',
              color: 'var(--color-text-secondary)',
            }}
          >
            <span>{t('today.heartLink')}</span>
            <ArrowRight size={14} strokeWidth={1.75} />
          </div>
        </div>

        {/* Card 2: Last night */}
        <div
          role="button"
          tabIndex={0}
          onClick={() => onNavigate('/sleep')}
          onKeyDown={(ev) => {
            if (ev.key === 'Enter' || ev.key === ' ') {
              ev.preventDefault();
              onNavigate('/sleep');
            }
          }}
          className="surface-card-interactive flex cursor-pointer flex-col justify-between p-5 text-left"
        >
          <div>
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Moon size={15} strokeWidth={1.75} style={{ color: 'var(--color-pillar-sleep)' }} />
                <span className="section-label">{t('today.lastNight')}</span>
              </div>
              <MetricInfoPopover metricId="sleep_metrics" onOpenGuide={onOpenGuide} align="right" />
            </div>

            <div className="mt-4 flex items-baseline justify-between gap-2">
              <span className="text-kpi" style={{ color: 'var(--color-text-primary)' }}>
                {formatDurationMin(activeDay.total_sleep_min)}
              </span>
              <span
                className="font-numeric font-bold"
                style={{
                  fontSize: 'var(--font-size-caption)',
                  color: 'var(--color-text-secondary)',
                }}
              >
                {t('today.effShort', { value: formatPct(activeDay.efficiency, 0, intlLocale) })}
              </span>
            </div>

            <div
              className="font-numeric mt-1"
              style={{
                fontSize: 'var(--font-size-caption)',
                color: 'var(--color-text-tertiary)',
              }}
            >
              {mainSleep && activeDay.sleep_start && activeDay.sleep_end
                ? `${formatTime24(activeDay.sleep_start, intlLocale)} – ${formatTime24(activeDay.sleep_end, intlLocale)}`
                : !mainSleep && napsCount > 0
                  ? napsCount === 1
                    ? t('today.napsRecordedOne')
                    : t('today.napsRecordedMany', { count: napsCount })
                  : t('today.timeUnavailable')}
            </div>

            <div className="mt-4">
              <SleepStagesBar
                deepMin={activeDay.deep_min}
                remMin={activeDay.rem_min}
                lightMin={activeDay.light_min}
                wakeMin={activeDay.waso_min}
                unknownMin={mainSleep?.unknown_min}
                compact
              />
            </div>
          </div>

          <div
            className="mt-5 flex items-center justify-between border-t pt-3"
            style={{
              borderColor: 'var(--color-border-subtle)',
              fontSize: 'var(--font-size-caption)',
              color: 'var(--color-text-secondary)',
            }}
          >
            <span>{t('today.sleepLink')}</span>
            <ArrowRight size={14} strokeWidth={1.75} />
          </div>
        </div>

        {/* Card 3: Energy & Steps */}
        <div
          role="button"
          tabIndex={0}
          onClick={() => onNavigate('/steps')}
          onKeyDown={(ev) => {
            if (ev.key === 'Enter' || ev.key === ' ') {
              ev.preventDefault();
              onNavigate('/steps');
            }
          }}
          className="surface-card-interactive flex cursor-pointer flex-col justify-between p-5 text-left"
        >
          <div>
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Flame size={15} strokeWidth={1.75} style={{ color: 'var(--color-pillar-strain)' }} />
                <span className="section-label">{t('today.energyAndSteps')}</span>
              </div>
              {activeDay.provisional ? (
                <span className="wh-pill-neutral">{t('common.partial')}</span>
              ) : (
                <MetricInfoPopover metricId="calories" onOpenGuide={onOpenGuide} align="right" />
              )}
            </div>

            <div className="mt-4 grid grid-cols-2 gap-4">
              <div>
                <div className="section-label" style={{ fontSize: '10px' }}>
                  {t('today.calories')}
                </div>
                <div className="text-kpi mt-1" style={{ color: 'var(--color-text-primary)' }}>
                  {isFiniteNumber(activeDay.calories_kcal)
                    ? formatNumber(activeDay.calories_kcal, 0, intlLocale)
                    : '--'}
                </div>
                <div
                  className="mt-1"
                  style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
                >
                  {t('today.kcalEst')}
                </div>
              </div>

              <div>
                <div className="flex items-center gap-1">
                  <Footprints size={11} strokeWidth={1.75} style={{ color: 'var(--color-accent-teal)' }} />
                  <span className="section-label" style={{ fontSize: '10px' }}>
                    {t('today.steps')}
                  </span>
                </div>
                <div className="text-kpi mt-1" style={{ color: 'var(--color-text-primary)' }}>
                  {isFiniteNumber(activeDay.hybrid_steps)
                    ? formatNumber(activeDay.hybrid_steps, 0, intlLocale)
                    : '--'}
                </div>
                <div
                  className="mt-1"
                  style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
                >
                  {t('today.hybridStepsSub')}
                </div>
              </div>
            </div>
          </div>

          <div
            className="mt-5 flex items-center justify-between border-t pt-3"
            style={{
              borderColor: 'var(--color-border-subtle)',
              fontSize: 'var(--font-size-caption)',
              color: 'var(--color-text-secondary)',
            }}
          >
            <span>{t('today.stepsLink')}</span>
            <ArrowRight size={14} strokeWidth={1.75} />
          </div>
        </div>
      </section>

      {/* My Day — Activity rows */}
      <section className="surface-card p-5">
        <div className="mb-4 flex items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <h2 className="section-label">{t('today.myDay')}</h2>
            <MetricInfoPopover metricId="hybrid_load" onOpenGuide={onOpenGuide} />
          </div>
          <span
            className="font-numeric"
            style={{
              fontSize: 'var(--font-size-label)',
              color: 'var(--color-text-tertiary)',
            }}
          >
            TRIMP {formatNumber(activeDay.trimp, 0, intlLocale)}
          </span>
        </div>

        {sortedSleepSessions.length === 0 && sortedWorkouts.length === 0 ? (
          <div
            className="rounded-xl border border-dashed px-4 py-6 text-center"
            style={{
              borderColor: 'var(--color-border-default)',
              fontSize: 'var(--font-size-caption)',
              color: 'var(--color-text-secondary)',
            }}
          >
            {t('today.noSessions')}
          </div>
        ) : (
          <div className="space-y-2.5">
            {/* Sleep rows */}
            {sortedSleepSessions.map((sess) => {
              const pillText =
                !sess.is_nap && isFiniteNumber(activeDay.sleep_performance_pct)
                  ? formatPct(activeDay.sleep_performance_pct, 0, intlLocale)
                  : formatDurationMin(sess.tst_min);
              return (
                <button
                  key={sess.start_ts}
                  type="button"
                  onClick={() => onNavigate('/sleep')}
                  className="wh-activity-row cursor-pointer"
                >
                  <span className="wh-activity-pill wh-activity-pill-sleep">{pillText}</span>

                  <div className="min-w-0 flex-1">
                    <div
                      className="truncate font-bold uppercase"
                      style={{
                        fontSize: 'var(--font-size-caption)',
                        letterSpacing: '0.06em',
                        color: 'var(--color-text-primary)',
                      }}
                    >
                      {sess.is_nap ? t('today.nap') : t('today.sleep')}
                    </div>
                    <div
                      className="tabular-nums mt-0.5 truncate"
                      style={{
                        fontSize: 'var(--font-size-caption)',
                        color: 'var(--color-text-secondary)',
                      }}
                    >
                      {formatDurationMin(sess.tst_min)}
                      {isFiniteNumber(sess.efficiency)
                        ? ` · ${t('today.effShort', { value: formatPct(sess.efficiency, 0, intlLocale) })}`
                        : ''}
                    </div>
                  </div>

                  <div
                    className="font-numeric shrink-0 text-right"
                    style={{
                      fontSize: 'var(--font-size-caption)',
                      color: 'var(--color-text-secondary)',
                    }}
                  >
                    {formatTime24(sess.start_ts, intlLocale)} – {formatTime24(sess.end_ts, intlLocale)}
                  </div>

                  <span
                    aria-hidden="true"
                    className="wh-activity-edge"
                    style={{ backgroundColor: 'var(--color-pillar-sleep)' }}
                  />
                </button>
              );
            })}

            {/* Workout rows */}
            {sortedWorkouts.map((wk) => (
              <button
                key={wk.workout_id}
                type="button"
                onClick={() => onOpenDayDrawer(activeDay)}
                className="wh-activity-row cursor-pointer"
              >
                <span className="wh-activity-pill wh-activity-pill-strain">
                  {isFiniteNumber(wk.strain) ? formatNumber(wk.strain, 1, intlLocale) : '--'}
                </span>

                <div className="min-w-0 flex-1">
                  <div
                    className="truncate font-bold uppercase"
                    style={{
                      fontSize: 'var(--font-size-caption)',
                      letterSpacing: '0.06em',
                      color: 'var(--color-text-primary)',
                    }}
                  >
                    {getSportLabel(wk.category, locale)}
                  </div>
                  <div
                    className="tabular-nums mt-0.5 truncate"
                    style={{
                      fontSize: 'var(--font-size-caption)',
                      color: 'var(--color-text-secondary)',
                    }}
                  >
                    {isFiniteNumber(wk.srpe)
                      ? `sRPE ${wk.srpe}/10`
                      : isFiniteNumber(wk.avg_hr)
                        ? t('today.avgHrSub', { value: formatNumber(wk.avg_hr, 0, intlLocale) })
                        : t('today.sessionRecorded')}
                    {isFiniteNumber(wk.calories_kcal)
                      ? ` · ${formatNumber(wk.calories_kcal, 0, intlLocale)} kcal`
                      : ''}
                  </div>
                </div>

                <div
                  className="font-numeric shrink-0 text-right"
                  style={{
                    fontSize: 'var(--font-size-caption)',
                    color: 'var(--color-text-secondary)',
                  }}
                >
                  {formatTime24(wk.start_ts, intlLocale)} – {formatTime24(wk.end_ts, intlLocale)}
                </div>

                <span
                  aria-hidden="true"
                  className="wh-activity-edge"
                  style={{ backgroundColor: 'var(--color-pillar-strain)' }}
                />
              </button>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
