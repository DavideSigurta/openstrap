import { ArrowRight, ChevronLeft, ChevronRight, Moon } from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';
import { ApiError, api } from '../api/client';
import type {
  DailyMetricsItemResponse,
  DailySleepSessionResponse,
  SleepDetailResponse,
  TimeframeDays,
} from '../api/types';
import { HypnogramChart } from '../charts/HypnogramChart';
import { SleepDurationChart } from '../charts/SleepDurationChart';
import { SleepScheduleChart } from '../charts/SleepScheduleChart';
import { EmptyState } from '../components/EmptyState';
import { HowToReadAccordion } from '../components/HowToReadAccordion';
import { MetricInfoPopover } from '../components/MetricInfoPopover';
import { MetricRing } from '../components/MetricRing';
import { SleepStagesBar } from '../components/SleepStagesBar';
import { StatusPill } from '../components/StatusPill';
import {
  formatClockMinutes,
  formatDateFull,
  formatDurationMin,
  formatNumber,
  formatPct,
  formatTime24,
  getMetadataNumber,
  isFiniteNumber,
  summarizeWeekdayVsWeekend,
} from '../lib/format';
import type { MetricGlossaryId } from '../lib/glossary';
import { useI18n, type TranslationKey } from '../lib/i18n';

interface SleepViewProps {
  deviceId: string;
  dailyItems: DailyMetricsItemResponse[];
  timeframe: TimeframeDays;
  loading: boolean;
  initialDay?: string | null;
  onConsumeInitialDay?: () => void;
  onOpenDayDrawer: (day: DailyMetricsItemResponse) => void;
  onOpenGuide: (metricId: MetricGlossaryId) => void;
}

type SleepTab = 'night' | 'consistency';
type TranslateFn = (key: TranslationKey, vars?: Record<string, string | number>) => string;

function sriQuality(
  sri: number | null,
  t: TranslateFn,
): { label: string; tone: 'high' | 'mid' | 'low' | 'calibrating' } {
  if (!isFiniteNumber(sri)) return { label: t('common.collecting'), tone: 'calibrating' };
  if (sri >= 80) return { label: t('sleep.sriVeryRegular'), tone: 'high' };
  if (sri >= 65) return { label: t('sleep.sriFair'), tone: 'mid' };
  return { label: t('sleep.sriVariable'), tone: 'low' };
}

function jetlagQuality(
  min: number | null,
  t: TranslateFn,
): { label: string; tone: 'high' | 'mid' | 'low' | 'calibrating' } {
  if (!isFiniteNumber(min)) return { label: t('common.collecting'), tone: 'calibrating' };
  const abs = Math.abs(min);
  if (abs < 45) return { label: t('sleep.sjlGreat'), tone: 'high' };
  if (abs <= 90) return { label: t('sleep.sjlModerate'), tone: 'mid' };
  return { label: t('sleep.sjlHigh'), tone: 'low' };
}

export function SleepView({
  deviceId,
  dailyItems,
  timeframe,
  loading,
  initialDay,
  onConsumeInitialDay,
  onOpenDayDrawer,
  onOpenGuide,
}: SleepViewProps) {
  const { intlLocale, t } = useI18n();
  const [tab, setTab] = useState<SleepTab>('night');

  const chronologicalDays = useMemo(
    () => [...dailyItems].sort((a, b) => a.day.localeCompare(b.day)),
    [dailyItems],
  );

  const defaultDay = useMemo(() => {
    const withSleep = dailyItems.find((d) => isFiniteNumber(d.total_sleep_min));
    return withSleep?.day ?? dailyItems[0]?.day ?? null;
  }, [dailyItems]);

  const [selectedDay, setSelectedDay] = useState<string | null>(initialDay ?? defaultDay);

  useEffect(() => {
    if (initialDay) {
      setSelectedDay(initialDay);
      setTab('night');
      onConsumeInitialDay?.();
    }
  }, [initialDay, onConsumeInitialDay]);

  useEffect(() => {
    if (!selectedDay || !dailyItems.some((d) => d.day === selectedDay)) {
      setSelectedDay(defaultDay);
    }
  }, [defaultDay, dailyItems, selectedDay]);

  const selectedItem = useMemo(
    () => dailyItems.find((d) => d.day === selectedDay) ?? null,
    [dailyItems, selectedDay],
  );

  const selectedChronoIdx = useMemo(
    () => chronologicalDays.findIndex((d) => d.day === selectedDay),
    [chronologicalDays, selectedDay],
  );

  const mainSession = useMemo(
    () => selectedItem?.sleep_sessions.find((s) => !s.is_nap) ?? null,
    [selectedItem],
  );
  const mainSessionStartTs = mainSession?.start_ts ?? null;

  const [inspectedTarget, setInspectedTarget] = useState<{
    deviceId: string;
    day: string;
    startTs: string;
  } | null>(null);

  useEffect(() => {
    setInspectedTarget(null);
  }, [deviceId, selectedDay]);

  const inspectedStartTs =
    inspectedTarget &&
    inspectedTarget.deviceId === deviceId &&
    inspectedTarget.day === selectedDay
      ? inspectedTarget.startTs
      : null;

  const [sleepDetail, setSleepDetail] = useState<SleepDetailResponse | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);

  useEffect(() => {
    if (!deviceId || !selectedDay) {
      setSleepDetail(null);
      setDetailError(null);
      setDetailLoading(false);
      return;
    }

    if (!inspectedStartTs && !mainSessionStartTs) {
      setSleepDetail(null);
      setDetailError(null);
      setDetailLoading(false);
      return;
    }

    const controller = new AbortController();
    setDetailLoading(true);
    setDetailError(null);
    setSleepDetail(null);

    const request = inspectedStartTs
      ? api.getSleepDetail(
          deviceId,
          { startTs: inspectedStartTs, includeNaps: true },
          controller.signal,
        )
      : api.getSleepDetail(deviceId, { day: selectedDay, includeNaps: true }, controller.signal);

    request
      .then((res) => {
        if (!controller.signal.aborted) {
          setSleepDetail(res);
        }
      })
      .catch((err) => {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        if (err instanceof ApiError && err.status === 401) return;
        if (!controller.signal.aborted) {
          setSleepDetail(null);
          setDetailError(
            err instanceof ApiError ? err.detail : t('sleep.detailLoadError'),
          );
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setDetailLoading(false);
      });

    return () => controller.abort();
  }, [deviceId, selectedDay, inspectedStartTs, mainSessionStartTs, t]);

  const activeDetail = useMemo(() => {
    if (!sleepDetail) return null;
    if (inspectedStartTs) {
      if (sleepDetail.start_ts === inspectedStartTs) return sleepDetail;
      const detailMs = Date.parse(sleepDetail.start_ts);
      const targetMs = Date.parse(inspectedStartTs);
      return Number.isFinite(detailMs) && Number.isFinite(targetMs) && Math.abs(detailMs - targetMs) < 1000
        ? sleepDetail
        : null;
    }
    if (!mainSession) return null;
    if (sleepDetail.is_nap) return null;
    if (selectedDay && sleepDetail.biometric_day && sleepDetail.biometric_day !== selectedDay) {
      return null;
    }
    return sleepDetail;
  }, [sleepDetail, inspectedStartTs, mainSession, selectedDay]);

  const dayNaps = useMemo(() => {
    const byStart = new Map<string, DailySleepSessionResponse>();
    for (const sess of selectedItem?.sleep_sessions ?? []) {
      if (sess.is_nap) {
        byStart.set(sess.start_ts, sess);
      }
    }
    if (
      activeDetail &&
      (!selectedDay || !activeDetail.biometric_day || activeDetail.biometric_day === selectedDay)
    ) {
      for (const nap of activeDetail.naps) {
        if (!byStart.has(nap.start_ts)) {
          byStart.set(nap.start_ts, nap);
        }
      }
    }
    return Array.from(byStart.values()).sort((a, b) => a.start_ts.localeCompare(b.start_ts));
  }, [selectedItem, activeDetail, selectedDay]);

  const latest = dailyItems[0] ?? null;
  const weekdayWeekend = useMemo(
    () => summarizeWeekdayVsWeekend(chronologicalDays),
    [chronologicalDays],
  );

  if (loading && dailyItems.length === 0) {
    return (
      <div className="space-y-4">
        <div className="surface-card h-28 animate-pulse" />
        <div className="surface-card h-80 animate-pulse" />
      </div>
    );
  }

  if (dailyItems.length === 0) {
    return (
      <EmptyState
        icon={<Moon size={20} strokeWidth={1.6} />}
        title={t('sleep.emptyTitle')}
        description={t('sleep.emptyDesc')}
      />
    );
  }

  const inspectedNapSession = inspectedStartTs
    ? (dayNaps.find((n) => n.start_ts === inspectedStartTs) ?? null)
    : null;
  const isViewingNap = Boolean(
    inspectedStartTs && (activeDetail ? activeDetail.is_nap : Boolean(inspectedNapSession?.is_nap)),
  );

  const activeSession = isViewingNap
    ? (activeDetail ?? inspectedNapSession)
    : (activeDetail ?? mainSession);

  const tstMin = isViewingNap
    ? (activeSession?.tst_min ?? null)
    : (activeDetail?.tst_min ??
      (mainSession ? (selectedItem?.total_sleep_min ?? mainSession.tst_min) : null));
  const sptMin = isViewingNap
    ? (activeSession?.spt_min ?? null)
    : (activeDetail?.spt_min ??
      (mainSession ? (selectedItem?.spt_min ?? mainSession.spt_min) : null));
  const wasoMin = isViewingNap
    ? (activeSession?.waso_min ?? null)
    : (activeDetail?.waso_min ??
      (mainSession ? (selectedItem?.waso_min ?? mainSession.waso_min) : null));
  const efficiency = isViewingNap
    ? (activeSession?.efficiency ?? null)
    : (activeDetail?.efficiency ??
      (mainSession ? (selectedItem?.efficiency ?? mainSession.efficiency) : null));
  const deepMin = isViewingNap
    ? (activeSession?.deep_min ?? null)
    : (activeDetail?.deep_min ??
      (mainSession ? (selectedItem?.deep_min ?? mainSession.deep_min) : null));
  const remMin = isViewingNap
    ? (activeSession?.rem_min ?? null)
    : (activeDetail?.rem_min ??
      (mainSession ? (selectedItem?.rem_min ?? mainSession.rem_min) : null));
  const lightMin = isViewingNap
    ? (activeSession?.light_min ?? null)
    : (activeDetail?.light_min ??
      (mainSession ? (selectedItem?.light_min ?? mainSession.light_min) : null));
  const unknownMin = activeSession?.unknown_min ?? null;
  const disturbances = isViewingNap
    ? (activeSession?.disturbances ?? null)
    : (activeDetail?.disturbances ??
      (mainSession ? (selectedItem?.disturbances ?? mainSession.disturbances) : null));
  const coveragePct = isViewingNap
    ? (activeSession?.coverage_pct ?? null)
    : (activeDetail?.coverage_pct ??
      (mainSession ? (selectedItem?.sleep_coverage_pct ?? mainSession.coverage_pct) : null));
  const startTs = isViewingNap
    ? (activeSession?.start_ts ?? null)
    : (activeDetail?.start_ts ??
      (mainSession ? (selectedItem?.sleep_start ?? mainSession.start_ts) : null));
  const endTs = isViewingNap
    ? (activeSession?.end_ts ?? null)
    : (activeDetail?.end_ts ??
      (mainSession ? (selectedItem?.sleep_end ?? mainSession.end_ts) : null));
  const performancePct =
    !isViewingNap && mainSession ? (selectedItem?.sleep_performance_pct ?? null) : null;
  const restorativeMin =
    isFiniteNumber(deepMin) || isFiniteNumber(remMin)
      ? (isFiniteNumber(deepMin) ? deepMin : 0) + (isFiniteNumber(remMin) ? remMin : 0)
      : null;
  const restorativePct =
    isFiniteNumber(restorativeMin) && isFiniteNumber(tstMin) && tstMin > 0
      ? (restorativeMin / tstMin) * 100
      : null;
  const sleepRingProgress = isViewingNap
    ? isFiniteNumber(efficiency)
      ? Math.min(1, efficiency / 100)
      : null
    : isFiniteNumber(performancePct)
      ? Math.min(1, performancePct / 100)
      : null;

  const handleToggleNap = (napStartTs: string) => {
    if (!selectedDay) return;
    setInspectedTarget((prev) =>
      prev &&
      prev.deviceId === deviceId &&
      prev.day === selectedDay &&
      prev.startTs === napStartTs
        ? null
        : { deviceId, day: selectedDay, startTs: napStartTs },
    );
  };

  const latestSri =
    dailyItems.find((d) => isFiniteNumber(d.sri))?.sri ?? latest?.sri ?? null;
  const latestSjl =
    dailyItems.find((d) => isFiniteNumber(d.social_jetlag_min))?.social_jetlag_min ??
    latest?.social_jetlag_min ??
    null;
  const onsetSd = getMetadataNumber(latest?.metadata, 'onset_circular_sd_min');
  const wakeSd = getMetadataNumber(latest?.metadata, 'wake_circular_sd_min');

  const sriBadge = sriQuality(latestSri, t);
  const sjlBadge = jetlagQuality(latestSjl, t);

  const canGoPrev = selectedChronoIdx > 0;
  const canGoNext = selectedChronoIdx >= 0 && selectedChronoIdx < chronologicalDays.length - 1;

  return (
    <div className="space-y-6">
      {/* Sub-tabs */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div
          role="tablist"
          aria-label={t('sleep.tabsAria')}
          className="inline-flex rounded-lg border p-0.5"
          style={{
            backgroundColor: 'var(--color-bg-surface)',
            borderColor: 'var(--color-border-subtle)',
          }}
        >
          <button
            type="button"
            role="tab"
            aria-selected={tab === 'night'}
            onClick={() => setTab('night')}
            className="rounded-md px-3.5 py-1.5 font-medium transition-colors"
            style={{
              fontSize: 'var(--font-size-caption)',
              backgroundColor: tab === 'night' ? 'var(--color-bg-interactive)' : 'transparent',
              color: tab === 'night' ? 'var(--color-text-primary)' : 'var(--color-text-secondary)',
            }}
          >
            {t('sleep.tabNight')}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === 'consistency'}
            onClick={() => setTab('consistency')}
            className="rounded-md px-3.5 py-1.5 font-medium transition-colors"
            style={{
              fontSize: 'var(--font-size-caption)',
              backgroundColor: tab === 'consistency' ? 'var(--color-bg-interactive)' : 'transparent',
              color: tab === 'consistency' ? 'var(--color-text-primary)' : 'var(--color-text-secondary)',
            }}
          >
            {t('sleep.tabConsistency')}
          </button>
        </div>

        {tab === 'night' && selectedItem && (
          <div className="flex items-center gap-2">
            <div className="wh-date-switcher">
              <button
                type="button"
                aria-label={t('sleep.prevNight')}
                disabled={!canGoPrev}
                onClick={() => {
                  const prev = chronologicalDays[selectedChronoIdx - 1];
                  if (prev) setSelectedDay(prev.day);
                }}
                className="rounded-full p-1.5 transition-opacity disabled:opacity-30"
                style={{ color: 'var(--color-text-secondary)' }}
              >
                <ChevronLeft size={15} strokeWidth={1.75} />
              </button>
              <span className="wh-date-switcher-label">
                {formatDateFull(selectedItem.day, intlLocale)}
              </span>
              <button
                type="button"
                aria-label={t('sleep.nextNight')}
                disabled={!canGoNext}
                onClick={() => {
                  const next = chronologicalDays[selectedChronoIdx + 1];
                  if (next) setSelectedDay(next.day);
                }}
                className="rounded-full p-1.5 transition-opacity disabled:opacity-30"
                style={{ color: 'var(--color-text-secondary)' }}
              >
                <ChevronRight size={15} strokeWidth={1.75} />
              </button>
            </div>

            <button
              type="button"
              onClick={() => onOpenDayDrawer(selectedItem)}
              className="btn-secondary inline-flex items-center gap-1 px-3 py-1.5 text-xs"
            >
              <span>{t('common.detail')}</span>
              <ArrowRight size={13} strokeWidth={1.75} />
            </button>
          </div>
        )}
      </div>

      {tab === 'night' ? (
        <div className="space-y-6">
          {/* Explicit nap inspection banner */}
          {isViewingNap && (
            <div
              className="flex flex-wrap items-center justify-between gap-3 rounded-xl border px-4 py-3"
              style={{
                backgroundColor: 'var(--color-bg-elevated)',
                borderColor: 'var(--color-border-strong)',
              }}
            >
              <div className="flex flex-wrap items-center gap-2.5">
                <StatusPill label={t('today.nap')} tone="calibrating" />
                <span
                  className="tabular-nums font-medium"
                  style={{
                    fontSize: 'var(--font-size-caption)',
                    color: 'var(--color-text-primary)',
                  }}
                >
                  {startTs && endTs
                    ? `${formatTime24(startTs, intlLocale)} → ${formatTime24(endTs, intlLocale)}`
                    : t('sleep.daytimeSession')}
                </span>
                <span
                  style={{
                    fontSize: 'var(--font-size-caption)',
                    color: 'var(--color-text-secondary)',
                  }}
                >
                  {t('sleep.napBannerDesc')}
                </span>
              </div>
              <button
                type="button"
                onClick={() => setInspectedTarget(null)}
                className="btn-secondary inline-flex items-center gap-1.5 px-3 py-1.5 text-xs"
              >
                {mainSession ? t('sleep.backToNight') : t('sleep.closeNap')}
              </button>
            </div>
          )}

          {/* Selected night Sleep Details Hero */}
          <section className="surface-card p-6">
            <div className="grid grid-cols-1 items-center gap-6 lg:grid-cols-[200px_1fr]">
              <div className="flex justify-center">
                <MetricRing
                  label={isViewingNap ? t('sleep.ringEfficiency') : t('sleep.ringPerformance')}
                  valueText={
                    isViewingNap
                      ? formatPct(efficiency, 0, intlLocale)
                      : formatPct(performancePct, 0, intlLocale)
                  }
                  sublabel={
                    isViewingNap
                      ? t('sleep.napSessionSub')
                      : t('sleep.targetSub', {
                          value: formatDurationMin(selectedItem?.sleep_target_min),
                        })
                  }
                  progress={sleepRingProgress}
                  colorCssVar="var(--color-pillar-sleep)"
                  size={128}
                  infoSlot={<MetricInfoPopover metricId="sleep_metrics" onOpenGuide={onOpenGuide} />}
                />
              </div>

              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                <div className="surface-elevated p-4">
                  <div className="section-label">{t('sleep.durationTst')}</div>
                  <div
                    className="text-metric mt-2"
                    style={{ color: 'var(--color-pillar-sleep)' }}
                  >
                    {formatDurationMin(tstMin)}
                  </div>
                  <div
                    className="font-numeric mt-1"
                    style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-tertiary)' }}
                  >
                    {startTs && endTs
                      ? `${formatTime24(startTs, intlLocale)} – ${formatTime24(endTs, intlLocale)}`
                      : '--'}
                  </div>
                </div>

                <div className="surface-elevated p-4">
                  <div className="section-label">{t('sleep.restorative')}</div>
                  <div
                    className="text-metric mt-2"
                    style={{ color: 'var(--color-text-primary)' }}
                  >
                    {formatDurationMin(restorativeMin)}
                  </div>
                  <div
                    className="font-numeric mt-1"
                    style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-tertiary)' }}
                  >
                    {isFiniteNumber(restorativePct)
                      ? t('sleep.deepRemPct', { pct: formatPct(restorativePct, 0, intlLocale) })
                      : 'Deep + REM'}
                  </div>
                </div>

                <div className="surface-elevated p-4">
                  <div className="section-label">{t('sleep.efficiency')}</div>
                  <div
                    className="text-metric mt-2"
                    style={{ color: 'var(--color-text-primary)' }}
                  >
                    {formatPct(efficiency, 0, intlLocale)}
                  </div>
                  <div
                    className="font-numeric mt-1"
                    style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-tertiary)' }}
                  >
                    {t('sleep.coverageSub', { value: formatPct(coveragePct, 0, intlLocale) })}
                  </div>
                </div>

                <div className="surface-elevated p-4">
                  <div className="section-label">{t('sleep.windowWake')}</div>
                  <div
                    className="text-metric mt-2"
                    style={{ color: 'var(--color-text-primary)' }}
                  >
                    {formatDurationMin(sptMin)}
                  </div>
                  <div
                    className="font-numeric mt-1"
                    style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-sleep-wake)' }}
                  >
                    {t('sleep.wasoSub', { value: formatDurationMin(wasoMin) })}
                    {isFiniteNumber(disturbances)
                      ? ` · ${t('sleep.disturbancesShort', { count: disturbances })}`
                      : ''}
                  </div>
                </div>
              </div>
            </div>
          </section>

          {/* Stages distribution */}
          <section className="surface-card p-5">
            <div className="mb-3 flex items-center justify-between gap-2">
              <h2 className="section-label">{t('sleep.stagesBreakdown')}</h2>
              {isFiniteNumber(unknownMin) && unknownMin > 0 && (
                <span
                  className="tabular-nums"
                  style={{
                    fontSize: 'var(--font-size-caption)',
                    color: 'var(--color-text-muted)',
                  }}
                >
                  {t('sleep.missingSignalNote', { value: formatDurationMin(unknownMin) })}
                </span>
              )}
            </div>
            <SleepStagesBar
              deepMin={deepMin}
              remMin={remMin}
              lightMin={lightMin}
              wakeMin={wasoMin}
              unknownMin={unknownMin}
            />
          </section>

          {/* Interactive 30s Hypnogram + 1-min nocturnal HR overlay */}
          <section className="surface-card p-5">
            <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
              <div>
                <h2
                  className="font-semibold"
                  style={{
                    fontSize: 'var(--font-size-subtitle)',
                    color: 'var(--color-text-primary)',
                  }}
                >
                  {isViewingNap ? t('sleep.hypnoNapTitle') : t('sleep.hypnoNightTitle')}
                </h2>
                <p
                  style={{
                    fontSize: 'var(--font-size-caption)',
                    color: 'var(--color-text-secondary)',
                  }}
                >
                  {isViewingNap ? t('sleep.hypnoNapDesc') : t('sleep.hypnoNightDesc')}
                </p>
              </div>

              <div className="flex flex-wrap items-center gap-3">
                {[
                  { label: t('sleep.stageDeep'), color: 'var(--color-sleep-deep)' },
                  { label: t('sleep.stageRem'), color: 'var(--color-sleep-rem)' },
                  { label: t('sleep.stageLight'), color: 'var(--color-sleep-light)' },
                  { label: t('sleep.stageWake'), color: 'var(--color-sleep-wake)' },
                  { label: t('sleep.legendHr'), color: 'var(--color-accent-recovery-blue)' },
                ].map((leg) => (
                  <span
                    key={leg.label}
                    className="inline-flex items-center gap-1.5"
                    style={{
                      fontSize: 'var(--font-size-caption)',
                      color: 'var(--color-text-secondary)',
                    }}
                  >
                    <span
                      className="h-2 w-2 rounded-full"
                      style={{ backgroundColor: leg.color }}
                    />
                    {leg.label}
                  </span>
                ))}
              </div>
            </div>

            {detailLoading ? (
              <div
                className="h-[270px] animate-pulse rounded-lg"
                style={{ backgroundColor: 'var(--color-bg-elevated)' }}
              />
            ) : detailError ? (
              <div
                className="flex h-48 items-center justify-center rounded-xl border border-dashed px-6 text-center"
                style={{
                  borderColor: 'var(--color-border-strong)',
                  fontSize: 'var(--font-size-body)',
                  color: 'var(--color-text-secondary)',
                }}
              >
                {detailError}
              </div>
            ) : activeDetail && activeDetail.stages.length > 0 ? (
              <HypnogramChart
                stages={activeDetail.stages}
                hrSeries={activeDetail.hr_series_1m}
                height={270}
              />
            ) : !isViewingNap && !mainSession ? (
              <div
                className="flex h-48 flex-col items-center justify-center gap-1 rounded-xl border border-dashed px-6 text-center"
                style={{
                  borderColor: 'var(--color-border-strong)',
                }}
              >
                <span
                  className="font-medium"
                  style={{
                    fontSize: 'var(--font-size-body)',
                    color: 'var(--color-text-primary)',
                  }}
                >
                  {t('sleep.noMainSleep')}
                </span>
                {dayNaps.length > 0 && (
                  <span
                    style={{
                      fontSize: 'var(--font-size-caption)',
                      color: 'var(--color-text-secondary)',
                    }}
                  >
                    {t('sleep.selectNapHint')}
                  </span>
                )}
              </div>
            ) : (
              <div
                className="flex h-48 items-center justify-center rounded-xl border border-dashed px-6 text-center"
                style={{
                  borderColor: 'var(--color-border-strong)',
                  fontSize: 'var(--font-size-body)',
                  color: 'var(--color-text-secondary)',
                }}
              >
                {isViewingNap ? t('sleep.noHypnoNap') : t('sleep.noHypnoNight')}
              </div>
            )}

            {/* Naps if present */}
            {dayNaps.length > 0 && (
              <div
                className="mt-4 flex flex-wrap items-center gap-2.5 border-t pt-3.5"
                style={{ borderColor: 'var(--color-border-subtle)' }}
              >
                <span className="section-label">{t('sleep.napsLabel')}</span>
                {dayNaps.map((nap) => {
                  const isActive = inspectedStartTs === nap.start_ts;
                  return (
                    <button
                      key={nap.start_ts}
                      type="button"
                      aria-pressed={isActive}
                      onClick={() => handleToggleNap(nap.start_ts)}
                      className="tabular-nums cursor-pointer rounded-full border px-3 py-1 transition-colors"
                      style={{
                        backgroundColor: isActive
                          ? 'var(--color-bg-interactive)'
                          : 'var(--color-bg-elevated)',
                        borderColor: isActive
                          ? 'var(--color-pillar-sleep)'
                          : 'var(--color-border-subtle)',
                        fontSize: 'var(--font-size-caption)',
                        color: isActive
                          ? 'var(--color-text-primary)'
                          : 'var(--color-text-secondary)',
                      }}
                    >
                      {formatTime24(nap.start_ts, intlLocale)} → {formatTime24(nap.end_ts, intlLocale)} ·{' '}
                      {formatDurationMin(nap.tst_min)}
                    </button>
                  );
                })}
              </div>
            )}
          </section>

          {/* Sleep duration trend over window */}
          <section className="surface-card p-5">
            <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
              <div>
                <h2
                  className="font-semibold"
                  style={{
                    fontSize: 'var(--font-size-subtitle)',
                    color: 'var(--color-text-primary)',
                  }}
                >
                  {t('sleep.durationTrendTitle', { days: timeframe })}
                </h2>
                <p
                  style={{
                    fontSize: 'var(--font-size-caption)',
                    color: 'var(--color-text-secondary)',
                  }}
                >
                  {t('sleep.durationTrendDesc')}
                </p>
              </div>
            </div>

            <SleepDurationChart
              days={chronologicalDays}
              selectedDay={selectedDay}
              onSelectDay={(day) => setSelectedDay(day)}
              height={220}
            />
          </section>

          <HowToReadAccordion metricIds={['sleep_metrics']} title={t('sleep.howToReadSleep')} />
        </div>
      ) : (
        /* Consistency tab */
        <div className="space-y-6">
          <section className="grid grid-cols-1 gap-4 md:grid-cols-3">
            {/* SRI */}
            <div className="surface-card p-5">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-1.5">
                  <span className="section-label">{t('sleep.sriTitle')}</span>
                  <MetricInfoPopover metricId="sri" onOpenGuide={onOpenGuide} />
                </div>
                <StatusPill label={sriBadge.label} tone={sriBadge.tone} />
              </div>
              <div
                className="tabular-nums text-kpi mt-3"
                style={{ color: 'var(--color-text-primary)' }}
              >
                {isFiniteNumber(latestSri) ? formatNumber(latestSri, 0, intlLocale) : '--'}
                <span
                  className="ml-1 font-normal"
                  style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-muted)' }}
                >
                  / 100
                </span>
              </div>
              <p
                className="mt-1.5"
                style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-secondary)' }}
              >
                {isFiniteNumber(latestSri) ? t('sleep.sriDesc') : t('sleep.sriNeedNights')}
              </p>
            </div>

            {/* Social Jetlag */}
            <div className="surface-card p-5">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-1.5">
                  <span className="section-label">{t('sleep.sjlTitle')}</span>
                  <MetricInfoPopover metricId="social_jetlag" onOpenGuide={onOpenGuide} />
                </div>
                <StatusPill label={sjlBadge.label} tone={sjlBadge.tone} />
              </div>
              <div
                className="tabular-nums text-kpi mt-3"
                style={{ color: 'var(--color-text-primary)' }}
              >
                {isFiniteNumber(latestSjl)
                  ? `${formatNumber(Math.abs(latestSjl), 0, intlLocale)} min`
                  : '--'}
              </div>
              <p
                className="mt-1.5"
                style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-secondary)' }}
              >
                {isFiniteNumber(latestSjl) ? t('sleep.sjlDesc') : t('sleep.sjlNeedBoth')}
              </p>
            </div>

            {/* Timing variability */}
            <div className="surface-card p-5">
              <div className="section-label">{t('sleep.timingVariability')}</div>
              <div className="mt-3 grid grid-cols-2 gap-3">
                <div>
                  <div style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-secondary)' }}>
                    {t('sleep.chartOnset')}
                  </div>
                  <div
                    className="tabular-nums text-metric mt-1"
                    style={{ color: 'var(--color-text-primary)' }}
                  >
                    {isFiniteNumber(onsetSd) ? `±${formatNumber(onsetSd, 0, intlLocale)}m` : '--'}
                  </div>
                </div>
                <div>
                  <div style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-secondary)' }}>
                    {t('sleep.chartWake')}
                  </div>
                  <div
                    className="tabular-nums text-metric mt-1"
                    style={{ color: 'var(--color-text-primary)' }}
                  >
                    {isFiniteNumber(wakeSd) ? `±${formatNumber(wakeSd, 0, intlLocale)}m` : '--'}
                  </div>
                </div>
              </div>
              <p
                className="mt-2"
                style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-muted)' }}
              >
                {t('sleep.timingVariabilityDesc')}
              </p>
            </div>
          </section>

          {/* Weekday vs Weekend comparison */}
          <section className="surface-card p-5">
            <div className="mb-4 flex flex-wrap items-baseline justify-between gap-2">
              <div>
                <h2
                  className="font-semibold"
                  style={{
                    fontSize: 'var(--font-size-subtitle)',
                    color: 'var(--color-text-primary)',
                  }}
                >
                  {t('sleep.weekdayVsWeekendTitle', { days: timeframe })}
                </h2>
                <p
                  style={{
                    fontSize: 'var(--font-size-caption)',
                    color: 'var(--color-text-secondary)',
                  }}
                >
                  {t('sleep.weekdayVsWeekendDesc')}
                </p>
              </div>
            </div>

            <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
              <div
                className="rounded-xl border p-4"
                style={{
                  backgroundColor: 'var(--color-bg-elevated)',
                  borderColor: 'var(--color-border-subtle)',
                }}
              >
                <div className="flex items-center justify-between">
                  <span className="section-label">{t('sleep.weekdaysLabel')}</span>
                  <span
                    className="tabular-nums"
                    style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-muted)' }}
                  >
                    {weekdayWeekend.weekdayCount}{' '}
                    {weekdayWeekend.weekdayCount === 1
                      ? t('common.nightSingular')
                      : t('common.nightPlural')}
                  </span>
                </div>
                <div className="mt-3 grid grid-cols-3 gap-3">
                  <div>
                    <div style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-muted)' }}>
                      {t('sleep.chartOnset')}
                    </div>
                    <div className="tabular-nums text-metric mt-1">
                      {formatClockMinutes(weekdayWeekend.weekdayBedtimeMin)}
                    </div>
                  </div>
                  <div>
                    <div style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-muted)' }}>
                      {t('sleep.chartWake')}
                    </div>
                    <div className="tabular-nums text-metric mt-1">
                      {formatClockMinutes(weekdayWeekend.weekdayWakeMin)}
                    </div>
                  </div>
                  <div>
                    <div style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-muted)' }}>
                      {t('sleep.avgDuration')}
                    </div>
                    <div className="tabular-nums text-metric mt-1">
                      {formatDurationMin(weekdayWeekend.weekdayTstMin)}
                    </div>
                  </div>
                </div>
              </div>

              <div
                className="rounded-xl border p-4"
                style={{
                  backgroundColor: 'var(--color-bg-elevated)',
                  borderColor: 'var(--color-border-subtle)',
                }}
              >
                <div className="flex items-center justify-between">
                  <span className="section-label">{t('sleep.weekendLabel')}</span>
                  <span
                    className="tabular-nums"
                    style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-muted)' }}
                  >
                    {weekdayWeekend.weekendCount}{' '}
                    {weekdayWeekend.weekendCount === 1
                      ? t('common.nightSingular')
                      : t('common.nightPlural')}
                  </span>
                </div>
                <div className="mt-3 grid grid-cols-3 gap-3">
                  <div>
                    <div style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-muted)' }}>
                      {t('sleep.chartOnset')}
                    </div>
                    <div className="tabular-nums text-metric mt-1">
                      {formatClockMinutes(weekdayWeekend.weekendBedtimeMin)}
                    </div>
                  </div>
                  <div>
                    <div style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-muted)' }}>
                      {t('sleep.chartWake')}
                    </div>
                    <div className="tabular-nums text-metric mt-1">
                      {formatClockMinutes(weekdayWeekend.weekendWakeMin)}
                    </div>
                  </div>
                  <div>
                    <div style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-muted)' }}>
                      {t('sleep.avgDuration')}
                    </div>
                    <div className="tabular-nums text-metric mt-1">
                      {formatDurationMin(weekdayWeekend.weekendTstMin)}
                    </div>
                  </div>
                </div>
              </div>
            </div>

            {(weekdayWeekend.weekdayCount === 0 || weekdayWeekend.weekendCount === 0) && (
              <p
                className="mt-3"
                style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-muted)' }}
              >
                {t('sleep.needBothForCompare')}
              </p>
            )}
          </section>

          {/* Bedtime / wake-time chart */}
          <section className="surface-card p-5">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2
                  className="font-semibold"
                  style={{
                    fontSize: 'var(--font-size-subtitle)',
                    color: 'var(--color-text-primary)',
                  }}
                >
                  {t('sleep.scheduleTrendTitle', { days: timeframe })}
                </h2>
                <p
                  style={{
                    fontSize: 'var(--font-size-caption)',
                    color: 'var(--color-text-secondary)',
                  }}
                >
                  {t('sleep.scheduleTrendDesc')}
                </p>
              </div>
              <div className="flex items-center gap-4">
                <span
                  className="inline-flex items-center gap-1.5"
                  style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-secondary)' }}
                >
                  <span className="h-2 w-2 rounded-full" style={{ backgroundColor: 'var(--color-sleep-deep)' }} />
                  {t('sleep.chartOnset')}
                </span>
                <span
                  className="inline-flex items-center gap-1.5"
                  style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-secondary)' }}
                >
                  <span className="h-2 w-2 rounded-full" style={{ backgroundColor: 'var(--color-pillar-sleep)' }} />
                  {t('sleep.chartWake')}
                </span>
              </div>
            </div>

            <SleepScheduleChart
              days={chronologicalDays}
              onSelectDay={(day) => {
                const match = dailyItems.find((d) => d.day === day);
                if (match) onOpenDayDrawer(match);
              }}
              height={220}
            />
          </section>

          <HowToReadAccordion
            metricIds={['sri', 'social_jetlag']}
            title={t('sleep.howToReadConsistency')}
          />
        </div>
      )}
    </div>
  );
}
