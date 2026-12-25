import { Footprints } from 'lucide-react';
import { useMemo } from 'react';
import type { DailyMetricsItemResponse, TimeframeDays } from '../api/types';
import { EChart, type EChartClickEvent } from '../charts/EChart';
import type { ECOption } from '../charts/echarts';
import { EmptyState } from '../components/EmptyState';
import { HowToReadAccordion } from '../components/HowToReadAccordion';
import { MetricInfoPopover } from '../components/MetricInfoPopover';
import { StatusPill } from '../components/StatusPill';
import {
  formatDateMedium,
  formatDateShort,
  formatNumber,
  getMetadataNumber,
  isFiniteNumber,
  shiftIsoDay,
  toIsoDay,
} from '../lib/format';
import type { MetricGlossaryId } from '../lib/glossary';
import { useI18n } from '../lib/i18n';
import { readChartTheme } from '../styles/theme';

interface StepsViewProps {
  dailyItems: DailyMetricsItemResponse[];
  timeframe: TimeframeDays;
  loading?: boolean;
  onOpenDayDrawer?: (day: DailyMetricsItemResponse) => void;
  onOpenGuide?: (metricId: MetricGlossaryId) => void;
}

interface StepDay {
  item: DailyMetricsItemResponse;
  day: string;
  total: number;
  iphone: number;
  strapAux: number;
  distanceM: number | null;
  provisional: boolean;
}

function buildStepDay(item: DailyMetricsItemResponse): StepDay | null {
  if (!isFiniteNumber(item.hybrid_steps)) return null;
  const iphone = getMetadataNumber(item.metadata, 'steps_coremotion') ?? 0;
  // Support both neutral and legacy backend metadata key names
  const strapAux =
    getMetadataNumber(item.metadata, 'steps_strap_aux') ??
    getMetadataNumber(item.metadata, 'steps_whoop_aux') ??
    0;
  const distanceM = getMetadataNumber(item.metadata, 'distance_m_coremotion');
  return {
    item,
    day: item.day,
    total: item.hybrid_steps,
    iphone: Math.max(0, iphone),
    strapAux: Math.max(0, strapAux),
    distanceM,
    provisional: item.provisional === true,
  };
}

export function StepsView({
  dailyItems,
  timeframe,
  loading = false,
  onOpenDayDrawer,
  onOpenGuide,
}: StepsViewProps) {
  const { intlLocale, t } = useI18n();

  const formatDistanceKm = (distanceM: number | null): string => {
    if (!isFiniteNumber(distanceM) || distanceM <= 0) return '--';
    return `${formatNumber(distanceM / 1000, 2, intlLocale)} km`;
  };

  const pct = (part: number, whole: number): string => {
    if (whole <= 0) return '0%';
    return `${formatNumber((part / whole) * 100, 0, intlLocale)}%`;
  };

  const stepDaysChrono = useMemo(() => {
    const days = dailyItems
      .map(buildStepDay)
      .filter((d): d is StepDay => d !== null)
      .sort((a, b) => a.day.localeCompare(b.day));
    return days;
  }, [dailyItems]);

  const stepDaysRecent = useMemo(() => [...stepDaysChrono].reverse(), [stepDaysChrono]);

  const latest = stepDaysRecent[0] ?? null;
  const latestDay = latest?.day ?? null;

  const todayIso = toIsoDay(new Date());
  const latestIsToday = latestDay === todayIso;

  const sevenDaySummary = useMemo(() => {
    if (!latestDay) {
      return { avg: null as number | null, count: 0 };
    }
    const windowStart = shiftIsoDay(latestDay, -6);
    const inWindow = stepDaysChrono.filter(
      (d) => d.day >= windowStart && d.day <= latestDay,
    );
    if (inWindow.length === 0) {
      return { avg: null as number | null, count: 0 };
    }
    const sum = inWindow.reduce((acc, d) => acc + d.total, 0);
    return { avg: sum / inWindow.length, count: inWindow.length };
  }, [latestDay, stepDaysChrono]);

  const sourceComposition = useMemo(() => {
    let iphone = 0;
    let strapAux = 0;
    for (const d of stepDaysChrono) {
      iphone += d.iphone;
      strapAux += d.strapAux;
    }
    const total = iphone + strapAux;
    return { iphone, strapAux, total };
  }, [stepDaysChrono]);

  const chartOption = useMemo<ECOption>(() => {
    const theme = readChartTheme();
    const categories = stepDaysChrono.map((d) => d.day);
    const iphoneColor = theme.accentTeal;
    const strapColor = theme.accentRecoveryBlue;
    const iphoneSeriesLabel = t('steps.iphoneSeries');
    const strapSeriesLabel = t('steps.strapAuxSeries');

    return {
      animation: false,
      grid: {
        top: 18,
        left: 48,
        right: 18,
        bottom: stepDaysChrono.length > 10 ? 42 : 28,
      },
      legend: {
        show: true,
        top: 0,
        right: 4,
        itemWidth: 10,
        itemHeight: 10,
        itemGap: 14,
        textStyle: {
          color: theme.textSecondary,
          fontFamily: theme.fontSans,
          fontSize: 11,
        },
        data: [iphoneSeriesLabel, strapSeriesLabel],
      },
      tooltip: {
        trigger: 'axis',
        axisPointer: {
          type: 'shadow',
          shadowStyle: { color: theme.chartBaselineBand },
        },
        backgroundColor: theme.bgSurfaceElevated,
        borderColor: theme.borderDefault,
        borderWidth: 1,
        textStyle: {
          color: theme.textPrimary,
          fontFamily: theme.fontSans,
          fontSize: 12,
        },
        formatter: (params: unknown) => {
          const list = Array.isArray(params) ? params : [params];
          const first = list[0] as { dataIndex?: number } | undefined;
          const idx = first?.dataIndex;
          if (idx === undefined || idx < 0 || idx >= stepDaysChrono.length) return '';
          const d = stepDaysChrono[idx];
          if (!d) return '';
          const rows = [
            `<div style="font-weight:600;margin-bottom:4px">${formatDateMedium(d.day, intlLocale)}</div>`,
            `<div style="font-variant-numeric:tabular-nums">${t('steps.totalSteps')}: <strong>${formatNumber(d.total, 0, intlLocale)}</strong></div>`,
            `<div style="font-variant-numeric:tabular-nums;color:${theme.textSecondary};margin-top:2px">${iphoneSeriesLabel}: ${formatNumber(d.iphone, 0, intlLocale)}</div>`,
            `<div style="font-variant-numeric:tabular-nums;color:${theme.textSecondary}">${strapSeriesLabel}: ${formatNumber(d.strapAux, 0, intlLocale)}</div>`,
          ];
          if (d.distanceM !== null && d.distanceM > 0) {
            rows.push(
              `<div style="font-variant-numeric:tabular-nums;color:${theme.textSecondary}">${t('steps.distance')}: ${formatNumber(d.distanceM / 1000, 2, intlLocale)} km</div>`,
            );
          }
          return rows.join('');
        },
      },
      xAxis: {
        type: 'category',
        data: categories,
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: {
          color: theme.textTertiary,
          fontSize: 11,
          fontFamily: theme.fontNumeric,
          interval: stepDaysChrono.length > 14 ? 'auto' : 0,
          formatter: (val: string) => formatDateShort(val, intlLocale),
        },
      },
      yAxis: {
        type: 'value',
        min: 0,
        splitNumber: 4,
        axisLine: { show: false },
        axisTick: { show: false },
        splitLine: {
          lineStyle: { color: theme.chartGridline },
        },
        axisLabel: {
          color: theme.textTertiary,
          fontSize: 11,
          fontFamily: theme.fontNumeric,
          formatter: (val: number) => formatNumber(val, 0, intlLocale),
        },
      },
      series: [
        {
          name: iphoneSeriesLabel,
          type: 'bar',
          stack: 'steps',
          barMaxWidth: stepDaysChrono.length <= 7 ? 34 : 18,
          itemStyle: {
            color: iphoneColor,
            borderRadius: [0, 0, 0, 0],
          },
          emphasis: { disabled: true },
          data: stepDaysChrono.map((d) => d.iphone),
          z: 3,
        },
        {
          name: strapSeriesLabel,
          type: 'bar',
          stack: 'steps',
          barMaxWidth: stepDaysChrono.length <= 7 ? 34 : 18,
          itemStyle: {
            color: strapColor,
            opacity: 0.85,
            borderRadius: [4, 4, 0, 0],
          },
          emphasis: { disabled: true },
          data: stepDaysChrono.map((d) => d.strapAux),
          z: 3,
        },
      ],
    };
  }, [stepDaysChrono, intlLocale, t]);

  const handleChartClick = (ev: EChartClickEvent) => {
    if (!onOpenDayDrawer || ev.dataIndex === undefined) return;
    const d = stepDaysChrono[ev.dataIndex];
    if (d) onOpenDayDrawer(d.item);
  };

  if (stepDaysChrono.length === 0) {
    if (loading) {
      return (
        <div className="space-y-4">
          <div className="surface-card h-32 animate-pulse" />
          <div className="surface-card h-80 animate-pulse" />
        </div>
      );
    }
    return (
      <div className="space-y-6">
        <EmptyState
          dashed
          icon={<Footprints size={20} strokeWidth={1.6} />}
          title={t('steps.emptyTitle')}
          description={t('steps.emptyDesc')}
        />
      </div>
    );
  }

  const latestTitle = latestIsToday ? t('steps.todayTitle') : t('steps.latestDayTitle');
  const iphoneShare = pct(sourceComposition.iphone, sourceComposition.total);
  const strapShare = pct(sourceComposition.strapAux, sourceComposition.total);
  const hasStrapAux = sourceComposition.strapAux > 0;

  return (
    <div className="space-y-6">
      {/* Top summary cards */}
      <section className="grid grid-cols-1 gap-4 lg:grid-cols-3">
        {/* Card 1: latest day */}
        <div className="surface-card p-5">
          <div className="flex items-start justify-between gap-2">
            <div className="flex items-center gap-1.5">
              <div className="section-label">
                {latestTitle}
                {latest ? ` · ${formatDateShort(latest.day, intlLocale)}` : ''}
              </div>
              <MetricInfoPopover metricId="hybrid_steps" onOpenGuide={onOpenGuide} />
            </div>
            {latest?.provisional && <StatusPill label={t('common.partial')} tone="neutral" />}
          </div>
          <div
            className="text-kpi mt-3"
            style={{ color: 'var(--color-text-primary)' }}
          >
            {latest ? formatNumber(latest.total, 0, intlLocale) : '--'}
            <span
              className="ml-1.5 font-normal"
              style={{
                fontFamily: 'var(--font-family-sans)',
                fontSize: 'var(--font-size-caption)',
                color: 'var(--color-text-secondary)',
              }}
            >
              {t('common.unitSteps')}
            </span>
          </div>
          {latest && (
            <div
              className="mt-3 space-y-1"
              style={{
                fontSize: 'var(--font-size-caption)',
                color: 'var(--color-text-secondary)',
              }}
            >
              <div className="tabular-nums flex flex-wrap items-center gap-x-3 gap-y-1">
                <span>
                  iPhone{' '}
                  <span style={{ color: 'var(--color-text-primary)' }}>
                    {formatNumber(latest.iphone, 0, intlLocale)}
                  </span>
                </span>
                {latest.strapAux > 0 && (
                  <span>
                    {t('steps.strapAuxShort')}{' '}
                    <span style={{ color: 'var(--color-text-primary)' }}>
                      {formatNumber(latest.strapAux, 0, intlLocale)}
                    </span>
                  </span>
                )}
                {latest.distanceM !== null && latest.distanceM > 0 && (
                  <span>
                    {t('steps.distance')}{' '}
                    <span style={{ color: 'var(--color-text-primary)' }}>
                      {formatDistanceKm(latest.distanceM)}
                    </span>
                  </span>
                )}
              </div>
              {latest.provisional && (
                <p style={{ color: 'var(--color-text-muted)' }}>
                  {t('steps.provisionalNote')}
                </p>
              )}
            </div>
          )}
        </div>

        {/* Card 2: 7-day average */}
        <div className="surface-card p-5">
          <div className="section-label">{t('steps.avg7dTitle')}</div>
          <div
            className="text-kpi mt-3"
            style={{ color: 'var(--color-text-primary)' }}
          >
            {sevenDaySummary.avg !== null ? formatNumber(sevenDaySummary.avg, 0, intlLocale) : '--'}
            <span
              className="ml-1.5 font-normal"
              style={{
                fontFamily: 'var(--font-family-sans)',
                fontSize: 'var(--font-size-caption)',
                color: 'var(--color-text-secondary)',
              }}
            >
              {t('steps.perDay')}
            </span>
          </div>
          <p
            className="mt-3"
            style={{
              fontSize: 'var(--font-size-caption)',
              color: 'var(--color-text-secondary)',
            }}
          >
            {sevenDaySummary.count === 1
              ? t('steps.avg7dCountOne')
              : sevenDaySummary.count > 1
                ? t('steps.avg7dCountMany', { count: sevenDaySummary.count })
                : t('steps.avg7dNone')}
          </p>
        </div>

        {/* Card 3: source composition */}
        <div className="surface-card p-5">
          <div className="section-label">{t('steps.sourceComposition')}</div>
          <div className="mt-3 space-y-2.5">
            <div>
              <div
                className="tabular-nums flex items-center justify-between gap-2"
                style={{
                  fontSize: 'var(--font-size-caption)',
                  color: 'var(--color-text-primary)',
                }}
              >
                <span className="inline-flex items-center gap-2">
                  <span
                    className="inline-block h-2 w-2 rounded-full"
                    style={{ backgroundColor: 'var(--color-accent-teal)' }}
                  />
                  {t('steps.iphoneSeries')}
                </span>
                <span className="font-numeric font-bold">
                  {iphoneShare} · {formatNumber(sourceComposition.iphone, 0, intlLocale)}
                </span>
              </div>
              <div
                className="mt-1.5 h-2 overflow-hidden rounded-full"
                style={{ backgroundColor: 'var(--ring-track-color)' }}
              >
                <div
                  className="h-full rounded-full"
                  style={{
                    width: `${sourceComposition.total > 0 ? (sourceComposition.iphone / sourceComposition.total) * 100 : 0}%`,
                    backgroundColor: 'var(--color-accent-teal)',
                  }}
                />
              </div>
            </div>

            <div>
              <div
                className="tabular-nums flex items-center justify-between gap-2"
                style={{
                  fontSize: 'var(--font-size-caption)',
                  color: 'var(--color-text-primary)',
                }}
              >
                <span className="inline-flex items-center gap-2">
                  <span
                    className="inline-block h-2 w-2 rounded-full"
                    style={{ backgroundColor: 'var(--color-accent-recovery-blue)' }}
                  />
                  {t('steps.strapAuxSeries')}
                </span>
                <span className="font-numeric font-bold">
                  {strapShare} · {formatNumber(sourceComposition.strapAux, 0, intlLocale)}
                </span>
              </div>
              <div
                className="mt-1.5 h-2 overflow-hidden rounded-full"
                style={{ backgroundColor: 'var(--ring-track-color)' }}
              >
                <div
                  className="h-full rounded-full"
                  style={{
                    width: `${sourceComposition.total > 0 ? (sourceComposition.strapAux / sourceComposition.total) * 100 : 0}%`,
                    backgroundColor: 'var(--color-accent-recovery-blue)',
                  }}
                />
              </div>
            </div>
          </div>
          <p
            className="mt-3"
            style={{
              fontSize: 'var(--font-size-caption)',
              color: 'var(--color-text-secondary)',
            }}
          >
            {hasStrapAux ? t('steps.auxDescHasAux') : t('steps.auxDescNoAux')}
          </p>
        </div>
      </section>

      {/* Daily stacked bar chart */}
      <section className="surface-card p-5">
        <div className="mb-3 flex flex-wrap items-start justify-between gap-2">
          <div>
            <div className="flex items-center gap-1.5">
              <h2
                className="font-semibold"
                style={{
                  fontSize: 'var(--font-size-subtitle)',
                  color: 'var(--color-text-primary)',
                }}
              >
                {t('steps.dailyChartTitle')}
              </h2>
              <MetricInfoPopover metricId="hybrid_steps" onOpenGuide={onOpenGuide} />
            </div>
            <p
              style={{
                fontSize: 'var(--font-size-caption)',
                color: 'var(--color-text-secondary)',
              }}
            >
              {t('steps.dailyChartDesc', { days: timeframe })}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <StatusPill
              label={t('steps.daysWithData', { count: stepDaysChrono.length })}
              tone="neutral"
            />
          </div>
        </div>
        <EChart
          option={chartOption}
          height={300}
          onPointClick={onOpenDayDrawer ? handleChartClick : undefined}
        />
      </section>

      {/* Recent days table */}
      <section className="surface-card overflow-hidden">
        <div
          className="flex flex-wrap items-center justify-between gap-2 border-b px-5 py-4"
          style={{ borderColor: 'var(--color-border-subtle)' }}
        >
          <div>
            <h2
              className="font-semibold"
              style={{
                fontSize: 'var(--font-size-subtitle)',
                color: 'var(--color-text-primary)',
              }}
            >
              {t('steps.recentDaysTitle')}
            </h2>
            <p
              style={{
                fontSize: 'var(--font-size-caption)',
                color: 'var(--color-text-secondary)',
              }}
            >
              {onOpenDayDrawer ? t('steps.recentDaysClickable') : t('steps.recentDaysStatic')}
            </p>
          </div>
        </div>

        <div className="max-h-[440px] overflow-auto">
          <table className="w-full border-collapse text-left">
            <thead>
              <tr
                style={{
                  backgroundColor: 'var(--color-bg-surface-elevated)',
                }}
              >
                <th className="section-label px-5 py-2.5">{t('steps.colDate')}</th>
                <th className="section-label px-4 py-2.5 text-right">{t('steps.colTotal')}</th>
                <th className="section-label px-4 py-2.5 text-right">{t('steps.colIphone')}</th>
                <th className="section-label px-4 py-2.5 text-right">{t('steps.colStrapAux')}</th>
                <th className="section-label px-5 py-2.5 text-right">{t('steps.colDistance')}</th>
              </tr>
            </thead>
            <tbody>
              {stepDaysRecent.map((d) => {
                const rowContent = (
                  <>
                    <td className="px-5 py-2.5">
                      <div className="flex items-center gap-2">
                        <span
                          className="tabular-nums font-medium"
                          style={{ color: 'var(--color-text-primary)' }}
                        >
                          {formatDateMedium(d.day, intlLocale)}
                        </span>
                        {d.provisional && <StatusPill label={t('common.partial')} tone="neutral" />}
                      </div>
                    </td>
                    <td
                      className="font-numeric px-4 py-2.5 text-right font-bold"
                      style={{ color: 'var(--color-text-primary)' }}
                    >
                      {formatNumber(d.total, 0, intlLocale)}
                    </td>
                    <td
                      className="font-numeric px-4 py-2.5 text-right"
                      style={{ color: 'var(--color-text-secondary)' }}
                    >
                      {formatNumber(d.iphone, 0, intlLocale)}
                    </td>
                    <td
                      className="font-numeric px-4 py-2.5 text-right"
                      style={{ color: 'var(--color-text-secondary)' }}
                    >
                      {formatNumber(d.strapAux, 0, intlLocale)}
                    </td>
                    <td
                      className="font-numeric px-5 py-2.5 text-right"
                      style={{ color: 'var(--color-text-secondary)' }}
                    >
                      {formatDistanceKm(d.distanceM)}
                    </td>
                  </>
                );

                return (
                  <tr
                    key={d.day}
                    className={`border-t transition-colors ${
                      onOpenDayDrawer
                        ? 'cursor-pointer hover:bg-[var(--color-bg-elevated)]'
                        : ''
                    }`}
                    style={{
                      borderColor: 'var(--color-border-subtle)',
                      fontSize: 'var(--font-size-caption)',
                    }}
                    tabIndex={onOpenDayDrawer ? 0 : undefined}
                    role={onOpenDayDrawer ? 'button' : undefined}
                    onClick={
                      onOpenDayDrawer ? () => onOpenDayDrawer(d.item) : undefined
                    }
                    onKeyDown={
                      onOpenDayDrawer
                        ? (ev) => {
                            if (ev.key === 'Enter' || ev.key === ' ') {
                              ev.preventDefault();
                              onOpenDayDrawer(d.item);
                            }
                          }
                        : undefined
                    }
                  >
                    {rowContent}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>

      <HowToReadAccordion metricIds={['hybrid_steps', 'calories']} />
    </div>
  );
}
