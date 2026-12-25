import { useMemo } from 'react';
import type {
  DailySleepSessionResponse,
  DailyWorkoutSummaryResponse,
  HrIntradayResponse,
} from '../api/types';
import {
  computeSafeYBounds,
  formatNumber,
  formatPct,
  isFiniteNumber,
  parseIsoDay,
} from '../lib/format';
import { useI18n } from '../lib/i18n';
import { getSportLabel } from '../lib/sports';
import { readChartTheme } from '../styles/theme';
import type { ECOption } from './echarts';
import { EChart } from './EChart';

export interface IntradayHrChartProps {
  data: HrIntradayResponse | null;
  loading?: boolean;
  error?: string | null;
  sleepSessions?: DailySleepSessionResponse[];
  workouts?: DailyWorkoutSummaryResponse[];
  height?: number;
  compact?: boolean;
}

interface ParsedHrPoint {
  xMin: number;
  tsMs: number;
  avgBpm: number;
  minBpm: number;
  maxBpm: number;
  sampleCount: number;
}

interface OverlayInterval {
  kind: 'sleep' | 'workout';
  x0: number;
  x1: number;
  label: string;
}

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function formatClockInOffset(tsMs: number, tzOffsetMin: number): string {
  if (!Number.isFinite(tsMs)) return '--';
  const shifted = new Date(tsMs + tzOffsetMin * 60_000);
  const hh = String(shifted.getUTCHours()).padStart(2, '0');
  const mm = String(shifted.getUTCMinutes()).padStart(2, '0');
  return `${hh}:${mm}`;
}

function formatIntradayAxisTick(
  val: number,
  windowSpanMin: number,
  intervalMin: number,
): string {
  if (!Number.isFinite(val)) return '';
  if (Math.abs(val - windowSpanMin) < 0.5) {
    return '24:00';
  }
  if (val <= 0.5) {
    return '00:00';
  }
  if (windowSpanMin - val < intervalMin / 2 || val >= 1440 - 0.5) {
    return '';
  }
  const roundedMin = Math.round(val);
  const hh = String(Math.floor(roundedMin / 60)).padStart(2, '0');
  const mm = String(roundedMin % 60).padStart(2, '0');
  return `${hh}:${mm}`;
}

function resolveWindowBounds(data: HrIntradayResponse): {
  windowStartMs: number;
  windowEndMs: number;
  windowSpanMin: number;
  tzOffsetMin: number;
} {
  let windowStartMs = Date.parse(data.window_start_ts);
  let windowEndMs = Date.parse(data.window_end_ts);

  if (Number.isNaN(windowStartMs) || Number.isNaN(windowEndMs) || windowEndMs <= windowStartMs) {
    const base = parseIsoDay(data.day);
    const localMidnight = new Date(base.getFullYear(), base.getMonth(), base.getDate(), 0, 0, 0);
    windowStartMs = localMidnight.getTime();
    windowEndMs = windowStartMs + 24 * 60 * 60 * 1000;
  }

  const tzOffsetMin = isFiniteNumber(data.tz_offset_min)
    ? data.tz_offset_min
    : -new Date(windowStartMs).getTimezoneOffset();
  const windowSpanMin = Math.max(60, (windowEndMs - windowStartMs) / 60_000);

  return { windowStartMs, windowEndMs, windowSpanMin, tzOffsetMin };
}

export function IntradayHrChart({
  data,
  loading = false,
  error = null,
  sleepSessions = [],
  workouts = [],
  height = 230,
  compact = false,
}: IntradayHrChartProps) {
  const { locale, intlLocale, t } = useI18n();

  const prepared = useMemo(() => {
    if (!data) return null;
    const { windowStartMs, windowEndMs, windowSpanMin, tzOffsetMin } = resolveWindowBounds(data);
    const bucketMin = isFiniteNumber(data.bucket_min) && data.bucket_min > 0 ? data.bucket_min : 5;
    const gapThresholdMin = Math.max(bucketMin * 3, 15);

    const parsed: ParsedHrPoint[] = [];
    for (const raw of data.points) {
      const tsMs = Date.parse(raw.ts);
      if (
        Number.isNaN(tsMs) ||
        !isFiniteNumber(raw.avg_bpm) ||
        !isFiniteNumber(raw.min_bpm) ||
        !isFiniteNumber(raw.max_bpm)
      ) {
        continue;
      }
      const rawXMin = (tsMs - windowStartMs) / 60_000;
      if (rawXMin < -bucketMin || rawXMin > windowSpanMin + bucketMin) continue;
      const xMin = Math.max(0, Math.min(windowSpanMin, rawXMin));
      const minBpm = Math.min(raw.min_bpm, raw.avg_bpm, raw.max_bpm);
      const maxBpm = Math.max(raw.min_bpm, raw.avg_bpm, raw.max_bpm);
      parsed.push({
        xMin,
        tsMs,
        avgBpm: raw.avg_bpm,
        minBpm,
        maxBpm,
        sampleCount: isFiniteNumber(raw.sample_count) ? raw.sample_count : 0,
      });
    }

    parsed.sort((a, b) => a.xMin - b.xMin);

    const deduped: ParsedHrPoint[] = [];
    for (const pt of parsed) {
      const prev = deduped[deduped.length - 1];
      if (prev && Math.abs(prev.xMin - pt.xMin) < 0.01) {
        deduped[deduped.length - 1] = pt;
      } else {
        deduped.push(pt);
      }
    }

    const segments: ParsedHrPoint[][] = [];
    for (const pt of deduped) {
      const seg = segments[segments.length - 1];
      if (!seg || pt.xMin - seg[seg.length - 1]!.xMin > gapThresholdMin) {
        segments.push([pt]);
      } else {
        seg.push(pt);
      }
    }

    const overlays: OverlayInterval[] = [];
    for (const sess of sleepSessions) {
      const sMs = Date.parse(sess.start_ts);
      const eMs = Date.parse(sess.end_ts);
      if (Number.isNaN(sMs) || Number.isNaN(eMs) || eMs <= sMs) continue;
      const clampedStart = Math.max(sMs, windowStartMs);
      const clampedEnd = Math.min(eMs, windowEndMs);
      if (clampedEnd <= clampedStart) continue;
      overlays.push({
        kind: 'sleep',
        x0: (clampedStart - windowStartMs) / 60_000,
        x1: (clampedEnd - windowStartMs) / 60_000,
        label: sess.is_nap ? t('heart.intradayNapOverlay') : t('heart.intradaySleepOverlay'),
      });
    }

    for (const wk of workouts) {
      const sMs = Date.parse(wk.start_ts);
      const eMs = Date.parse(wk.end_ts);
      if (Number.isNaN(sMs) || Number.isNaN(eMs) || eMs <= sMs) continue;
      const clampedStart = Math.max(sMs, windowStartMs);
      const clampedEnd = Math.min(eMs, windowEndMs);
      if (clampedEnd <= clampedStart) continue;
      overlays.push({
        kind: 'workout',
        x0: (clampedStart - windowStartMs) / 60_000,
        x1: (clampedEnd - windowStartMs) / 60_000,
        label: getSportLabel(wk.category, locale),
      });
    }

    const computedMin =
      deduped.length > 0 ? Math.min(...deduped.map((p) => p.minBpm)) : null;
    const computedMax =
      deduped.length > 0 ? Math.max(...deduped.map((p) => p.maxBpm)) : null;
    const computedAvg =
      deduped.length > 0
        ? deduped.reduce((sum, p) => sum + p.avgBpm, 0) / deduped.length
        : null;

    return {
      windowStartMs,
      windowEndMs,
      windowSpanMin,
      tzOffsetMin,
      bucketMin,
      points: deduped,
      segments,
      overlays,
      minBpm: isFiniteNumber(data.min_bpm) ? data.min_bpm : computedMin,
      avgBpm: isFiniteNumber(data.avg_bpm) ? data.avg_bpm : computedAvg,
      maxBpm: isFiniteNumber(data.max_bpm) ? data.max_bpm : computedMax,
      coveragePct: isFiniteNumber(data.coverage_pct) ? data.coverage_pct : null,
    };
  }, [data, sleepSessions, workouts, locale, t]);

  const option = useMemo<ECOption | null>(() => {
    if (!prepared || prepared.points.length === 0) return null;

    const theme = readChartTheme();
    const { windowSpanMin, tzOffsetMin, bucketMin, points, segments, overlays } = prepared;
    const xInterval = 360;
    const avgSeriesName = t('heart.intradayAvgSeries');

    const pointByX = new Map<number, ParsedHrPoint>();
    for (const pt of points) {
      pointByX.set(pt.xMin, pt);
    }

    const lineData: Array<
      | [number, number | null]
      | { value: [number, number]; symbol: string; symbolSize: number }
    > = [];
    for (let sIdx = 0; sIdx < segments.length; sIdx++) {
      const seg = segments[sIdx]!;
      if (sIdx > 0) {
        const prevSeg = segments[sIdx - 1]!;
        const gapX = Math.min(windowSpanMin, prevSeg[prevSeg.length - 1]!.xMin + bucketMin);
        lineData.push([gapX, null]);
      }
      for (const pt of seg) {
        if (seg.length === 1) {
          lineData.push({
            value: [pt.xMin, pt.avgBpm],
            symbol: 'circle',
            symbolSize: 6,
          });
        } else {
          lineData.push([pt.xMin, pt.avgBpm]);
        }
      }
    }

    const allBpms: number[] = [];
    for (const pt of points) {
      allBpms.push(pt.minBpm, pt.maxBpm);
    }
    const yBounds = computeSafeYBounds(allBpms, {
      minFloor: 35,
      maxCeil: 225,
      minSpan: 24,
    });

    const markAreaData = overlays.map((ov) => {
      const isSleep = ov.kind === 'sleep';
      const spanMin = ov.x1 - ov.x0;
      const showLabel = !compact && spanMin >= (isSleep ? 60 : 30);
      const color = isSleep ? theme.pillarSleep : theme.pillarStrain;
      return [
        {
          xAxis: ov.x0,
          name: showLabel ? ov.label : '',
          itemStyle: {
            color,
            opacity: isSleep ? 0.1 : 0.12,
          },
          label: {
            show: showLabel,
            position: 'insideTop' as const,
            distance: 6,
            color: theme.textSecondary,
            fontSize: 10,
            fontFamily: theme.fontSans,
            fontWeight: 600,
          },
        },
        {
          xAxis: ov.x1,
        },
      ] as [{ xAxis: number; name?: string; itemStyle?: { color: string; opacity: number }; label?: Record<string, unknown> }, { xAxis: number }];
    });

    const markArea =
      markAreaData.length > 0
        ? {
            silent: true,
            data: markAreaData,
          }
        : undefined;

    const findOverlayLabel = (xMin: number): string | null => {
      for (const ov of overlays) {
        if (ov.kind === 'workout' && xMin >= ov.x0 && xMin <= ov.x1) return ov.label;
      }
      for (const ov of overlays) {
        if (ov.kind === 'sleep' && xMin >= ov.x0 && xMin <= ov.x1) return ov.label;
      }
      return null;
    };

    return {
      animation: false,
      grid: {
        top: compact ? 14 : 20,
        left: 38,
        right: 22,
        bottom: 26,
      },
      tooltip: {
        trigger: 'axis',
        axisPointer: {
          type: 'line',
          lineStyle: { color: theme.borderStrong, width: 1 },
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
          let matched: ParsedHrPoint | null = null;

          for (const entry of list) {
            if (!entry || typeof entry !== 'object') continue;
            const item = entry as { seriesName?: string; value?: unknown };
            if (item.seriesName !== avgSeriesName || !Array.isArray(item.value)) continue;
            const xVal = item.value[0];
            const yVal = item.value[1];
            if (typeof xVal === 'number' && typeof yVal === 'number' && Number.isFinite(yVal)) {
              matched = pointByX.get(xVal) ?? null;
              break;
            }
          }

          if (!matched) return '';
          const clockText = formatClockInOffset(matched.tsMs, tzOffsetMin);
          const ctxLabel = findOverlayLabel(matched.xMin);
          const headerText = ctxLabel
            ? `${clockText} · ${escapeHtml(ctxLabel)}`
            : clockText;

          return [
            `<div style="font-variant-numeric:tabular-nums;font-weight:600;margin-bottom:5px">${headerText}</div>`,
            `<div style="display:flex;justify-content:space-between;gap:16px;font-variant-numeric:tabular-nums"><span style="color:${theme.textSecondary}">${t('common.avg')}</span><strong>${formatNumber(matched.avgBpm, 0, intlLocale)} bpm</strong></div>`,
            `<div style="display:flex;justify-content:space-between;gap:16px;font-variant-numeric:tabular-nums;margin-top:2px"><span style="color:${theme.textSecondary}">${t('common.min')}</span><span>${formatNumber(matched.minBpm, 0, intlLocale)} bpm</span></div>`,
            `<div style="display:flex;justify-content:space-between;gap:16px;font-variant-numeric:tabular-nums;margin-top:2px"><span style="color:${theme.textSecondary}">${t('common.max')}</span><span>${formatNumber(matched.maxBpm, 0, intlLocale)} bpm</span></div>`,
          ].join('');
        },
      },
      xAxis: {
        type: 'value',
        min: 0,
        max: windowSpanMin,
        interval: xInterval,
        axisLine: { show: false },
        axisTick: { show: false },
        splitLine: { show: false },
        axisLabel: {
          color: theme.textTertiary,
          fontSize: 11,
          fontFamily: theme.fontNumeric,
          showMinLabel: true,
          showMaxLabel: true,
          hideOverlap: false,
          formatter: (val: number) => formatIntradayAxisTick(val, windowSpanMin, xInterval),
        },
      },
      yAxis: {
        type: 'value',
        min: yBounds.min,
        max: yBounds.max,
        splitNumber: compact ? 3 : 4,
        axisLine: { show: false },
        axisTick: { show: false },
        splitLine: {
          lineStyle: { color: theme.chartGridline },
        },
        axisLabel: {
          color: theme.textTertiary,
          fontSize: 11,
          fontFamily: theme.fontNumeric,
          formatter: (val: number) => `${Math.round(val)}`,
        },
      },
      series: [
        {
          name: 'Min–Max',
          type: 'custom',
          silent: true,
          clip: true,
          z: 2,
          renderItem: (params, api) => {
            const seg = segments[params.dataIndex];
            if (!seg || seg.length === 0) return null;

            if (seg.length === 1) {
              const p = seg[0]!;
              const top = api.coord([p.xMin, p.maxBpm]);
              const bottom = api.coord([p.xMin, p.minBpm]);
              const x = top[0] ?? 0;
              const yTop = top[1] ?? 0;
              const yBottom = bottom[1] ?? yTop;
              const barW = 5;
              return {
                type: 'rect',
                shape: {
                  x: x - barW / 2,
                  y: Math.min(yTop, yBottom),
                  width: barW,
                  height: Math.max(2, Math.abs(yBottom - yTop)),
                  r: 2,
                },
                style: {
                  fill: theme.accentRecoveryBlue,
                  opacity: 0.14,
                },
              };
            }

            const polyPoints: Array<[number, number]> = [];
            for (const p of seg) {
              const pt = api.coord([p.xMin, p.maxBpm]);
              polyPoints.push([pt[0] ?? 0, pt[1] ?? 0]);
            }
            for (let i = seg.length - 1; i >= 0; i--) {
              const p = seg[i]!;
              const pt = api.coord([p.xMin, p.minBpm]);
              polyPoints.push([pt[0] ?? 0, pt[1] ?? 0]);
            }

            return {
              type: 'polygon',
              shape: {
                points: polyPoints,
              },
              style: {
                fill: theme.accentRecoveryBlue,
                opacity: 0.09,
              },
            };
          },
          data: segments.map((seg, idx) => [seg[0]!.xMin, seg[0]!.avgBpm, idx]),
        },
        {
          name: avgSeriesName,
          type: 'line',
          connectNulls: false,
          smooth: 0.25,
          showSymbol: points.length <= 6,
          symbolSize: 6,
          lineStyle: {
            color: theme.accentRecoveryBlue,
            width: 2,
          },
          areaStyle: {
            color: {
              type: 'linear',
              x: 0,
              y: 0,
              x2: 0,
              y2: 1,
              colorStops: [
                { offset: 0, color: 'rgba(103, 174, 230, 0.20)' },
                { offset: 1, color: 'rgba(103, 174, 230, 0.0)' },
              ],
            },
          },
          itemStyle: {
            color: theme.accentRecoveryBlue,
            borderColor: theme.bgSurface,
            borderWidth: 1.5,
          },
          markArea,
          data: lineData,
          z: 4,
        },
      ],
    };
  }, [prepared, compact, intlLocale, t]);

  if (loading) {
    return (
      <div className="space-y-3">
        <div className="grid grid-cols-3 gap-2">
          <div
            className="h-11 animate-pulse rounded-lg"
            style={{ backgroundColor: 'var(--color-bg-elevated)' }}
          />
          <div
            className="h-11 animate-pulse rounded-lg"
            style={{ backgroundColor: 'var(--color-bg-elevated)' }}
          />
          <div
            className="h-11 animate-pulse rounded-lg"
            style={{ backgroundColor: 'var(--color-bg-elevated)' }}
          />
        </div>
        <div
          className="animate-pulse rounded-lg"
          style={{ height: `${height}px`, backgroundColor: 'var(--color-bg-elevated)' }}
        />
      </div>
    );
  }

  if (error) {
    return (
      <div
        className="flex flex-col items-center justify-center rounded-xl border border-dashed px-5 py-8 text-center"
        style={{
          borderColor: 'var(--color-border-strong)',
          backgroundColor: 'var(--color-bg-surface)',
          fontSize: 'var(--font-size-caption)',
          color: 'var(--color-text-secondary)',
        }}
      >
        {error}
      </div>
    );
  }

  const hasPoints = Boolean(prepared && prepared.points.length > 0 && option);
  const hasSleepOverlay = Boolean(prepared?.overlays.some((o) => o.kind === 'sleep'));
  const hasWorkoutOverlay = Boolean(prepared?.overlays.some((o) => o.kind === 'workout'));

  return (
    <div className="space-y-3">
      {/* Min / Avg / Max summary strip */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-5 sm:gap-7">
          <div>
            <div className="section-label">{t('common.min')}</div>
            <div
              className="font-numeric mt-0.5 font-bold"
              style={{ fontSize: 'var(--font-size-subtitle)', color: 'var(--color-text-primary)' }}
            >
              {isFiniteNumber(prepared?.minBpm) ? `${formatNumber(prepared.minBpm, 0, intlLocale)}` : '--'}
              <span
                className="ml-1 font-normal"
                style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
              >
                bpm
              </span>
            </div>
          </div>

          <div>
            <div className="section-label">{t('common.avg')}</div>
            <div
              className="font-numeric mt-0.5 font-bold"
              style={{ fontSize: 'var(--font-size-subtitle)', color: 'var(--color-accent-recovery-blue)' }}
            >
              {isFiniteNumber(prepared?.avgBpm) ? `${formatNumber(prepared.avgBpm, 0, intlLocale)}` : '--'}
              <span
                className="ml-1 font-normal"
                style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
              >
                bpm
              </span>
            </div>
          </div>

          <div>
            <div className="section-label">{t('common.max')}</div>
            <div
              className="font-numeric mt-0.5 font-bold"
              style={{ fontSize: 'var(--font-size-subtitle)', color: 'var(--color-text-primary)' }}
            >
              {isFiniteNumber(prepared?.maxBpm) ? `${formatNumber(prepared.maxBpm, 0, intlLocale)}` : '--'}
              <span
                className="ml-1 font-normal"
                style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
              >
                bpm
              </span>
            </div>
          </div>
        </div>

        {/* Minimal contextual legend */}
        {hasPoints && (
          <div
            className="tabular-nums flex flex-wrap items-center gap-3.5"
            style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-secondary)' }}
          >
            <span className="inline-flex items-center gap-1.5">
              <span
                className="h-0.5 w-3 rounded-full"
                style={{ backgroundColor: 'var(--color-accent-recovery-blue)' }}
              />
              {t('common.avg')}
            </span>
            <span className="inline-flex items-center gap-1.5">
              <span
                className="h-2.5 w-2.5 rounded-sm"
                style={{ backgroundColor: 'var(--color-accent-recovery-blue)', opacity: 0.25 }}
              />
              Min–Max
            </span>
            {hasSleepOverlay && (
              <span className="inline-flex items-center gap-1.5">
                <span
                  className="h-2.5 w-2.5 rounded-sm"
                  style={{ backgroundColor: 'var(--color-pillar-sleep)', opacity: 0.45 }}
                />
                {t('heart.intradaySleepOverlay')}
              </span>
            )}
            {hasWorkoutOverlay && (
              <span className="inline-flex items-center gap-1.5">
                <span
                  className="h-2.5 w-2.5 rounded-sm"
                  style={{ backgroundColor: 'var(--color-pillar-strain)', opacity: 0.45 }}
                />
                {t('heart.intradayWorkoutOverlay')}
              </span>
            )}
            {!compact && isFiniteNumber(prepared?.coveragePct) && (
              <span className="font-numeric" style={{ color: 'var(--color-text-tertiary)' }}>
                {t('heart.intradayCoverage', { value: formatPct(prepared.coveragePct, 0, intlLocale) })}
              </span>
            )}
          </div>
        )}
      </div>

      {hasPoints && option ? (
        <EChart option={option} height={height} />
      ) : (
        <div
          className="flex flex-col items-center justify-center rounded-xl border border-dashed px-5 text-center"
          style={{
            height: `${Math.min(height, 180)}px`,
            borderColor: 'var(--color-border-strong)',
            backgroundColor: 'var(--color-bg-surface)',
          }}
        >
          <p
            className="font-medium"
            style={{ fontSize: 'var(--font-size-body)', color: 'var(--color-text-primary)' }}
          >
            {t('heart.intradayNoDataTitle')}
          </p>
          <p
            className="mt-1 max-w-xs"
            style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-secondary)' }}
          >
            {t('heart.intradayNoDataDesc')}
          </p>
        </div>
      )}
    </div>
  );
}

export default IntradayHrChart;
