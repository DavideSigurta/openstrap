import { useMemo } from 'react';
import { computeSafeYBounds, formatDateMedium, formatDateShort, formatNumber, isFiniteNumber } from '../lib/format';
import { useI18n } from '../lib/i18n';
import { readChartTheme, type ChartTheme } from '../styles/theme';
import type { ECOption } from './echarts';
import { EChart, type EChartClickEvent } from './EChart';

export interface TrendPoint {
  day: string;
  value: number | null;
  baselineMean?: number | null;
  baselineLow?: number | null;
  baselineHigh?: number | null;
  extraLabel?: string;
  colorKey?: 'high' | 'mid' | 'low' | 'calibrating';
}

interface MetricTrendChartProps {
  points: TrendPoint[];
  unit: string;
  decimals?: number;
  accent: 'hrv' | 'rhr' | 'recovery' | 'strain' | 'sleep';
  chartType?: 'line' | 'bar';
  yMin?: number;
  yMax?: number;
  minSpan?: number;
  referenceLines?: Array<{ value: number; label?: string }>;
  height?: number;
  onSelectDay?: (day: string) => void;
}

function resolveAccentColor(theme: ChartTheme, accent: MetricTrendChartProps['accent']): string {
  switch (accent) {
    case 'hrv':
      return theme.pillarHrv;
    case 'rhr':
      return theme.accentRecoveryBlue;
    case 'recovery':
      return theme.recoveryHigh;
    case 'strain':
      return theme.pillarStrain;
    case 'sleep':
      return theme.pillarSleep;
  }
}

function resolvePointColor(theme: ChartTheme, key: TrendPoint['colorKey'], fallback: string): string {
  switch (key) {
    case 'high':
      return theme.recoveryHigh;
    case 'mid':
      return theme.recoveryMid;
    case 'low':
      return theme.recoveryLow;
    case 'calibrating':
      return theme.recoveryCalibrating;
    default:
      return fallback;
  }
}

export function MetricTrendChart({
  points,
  unit,
  decimals = 0,
  accent,
  chartType = 'line',
  yMin,
  yMax,
  minSpan = 6,
  referenceLines = [],
  height = 220,
  onSelectDay,
}: MetricTrendChartProps) {
  const { intlLocale, t } = useI18n();

  const option = useMemo<ECOption>(() => {
    const theme = readChartTheme();
    const accentColor = resolveAccentColor(theme, accent);
    const categories = points.map((p) => p.day);

    const hasBand = points.some(
      (p) => isFiniteNumber(p.baselineLow) && isFiniteNumber(p.baselineHigh),
    );
    const hasMean = points.some((p) => isFiniteNumber(p.baselineMean));

    const allNumeric: Array<number | null | undefined> = [];
    for (const p of points) {
      allNumeric.push(p.value, p.baselineLow, p.baselineHigh, p.baselineMean);
    }
    for (const r of referenceLines) {
      allNumeric.push(r.value);
    }

    const bounds = computeSafeYBounds(allNumeric, {
      minFloor: yMin,
      maxCeil: yMax,
      minSpan,
    });
    const finalMin = yMin !== undefined && yMax !== undefined ? yMin : bounds.min;
    const finalMax = yMin !== undefined && yMax !== undefined ? yMax : bounds.max;

    const nonNullCount = points.filter((p) => isFiniteNumber(p.value)).length;
    const showSymbols = nonNullCount <= 10;
    const symbolSize = nonNullCount <= 3 ? 9 : 6;

    const bandBaseData = points.map((p) =>
      isFiniteNumber(p.baselineLow) && isFiniteNumber(p.baselineHigh) ? p.baselineLow : null,
    );
    const bandDeltaData = points.map((p) =>
      isFiniteNumber(p.baselineLow) && isFiniteNumber(p.baselineHigh)
        ? Math.max(0, p.baselineHigh - p.baselineLow)
        : null,
    );

    const series: ECOption['series'] = [];

    if (hasBand) {
      series.push(
        {
          name: '_band_low',
          type: 'line',
          stack: 'baseline-band',
          silent: true,
          symbol: 'none',
          lineStyle: { opacity: 0 },
          areaStyle: { opacity: 0 },
          data: bandBaseData,
          z: 1,
        },
        {
          name: t('common.personalBand'),
          type: 'line',
          stack: 'baseline-band',
          silent: true,
          symbol: 'none',
          lineStyle: { opacity: 0 },
          areaStyle: { color: theme.chartBaselineBand },
          data: bandDeltaData,
          z: 1,
        },
      );
    }

    if (hasMean) {
      series.push({
        name: t('common.personalMean'),
        type: 'line',
        silent: true,
        symbol: 'none',
        lineStyle: {
          color: theme.textMuted,
          width: 1,
          type: 'dashed',
        },
        data: points.map((p) => (isFiniteNumber(p.baselineMean) ? p.baselineMean : null)),
        z: 2,
      });
    }

    const markLine =
      referenceLines.length > 0
        ? {
            silent: true,
            symbol: ['none', 'none'],
            lineStyle: {
              color: theme.borderStrong,
              type: 'dashed' as const,
              width: 1,
            },
            label: {
              show: false,
            },
            data: referenceLines.map((rl) => ({ yAxis: rl.value })),
          }
        : undefined;

    if (chartType === 'bar') {
      series.push({
        name: t('common.value'),
        type: 'bar',
        barMaxWidth: points.length <= 7 ? 28 : 16,
        itemStyle: {
          borderRadius: [4, 4, 0, 0],
        },
        markLine,
        data: points.map((p) => ({
          value: isFiniteNumber(p.value) ? p.value : null,
          itemStyle: {
            color: resolvePointColor(theme, p.colorKey, accentColor),
          },
        })),
        z: 3,
      });
    } else {
      series.push({
        name: t('common.value'),
        type: 'line',
        connectNulls: false,
        smooth: points.length > 3 ? 0.2 : false,
        showSymbol: showSymbols,
        symbolSize,
        lineStyle: {
          color: accentColor,
          width: 2,
        },
        itemStyle: {
          color: accentColor,
          borderColor: theme.bgSurface,
          borderWidth: 1.5,
        },
        markLine,
        data: points.map((p) => ({
          value: isFiniteNumber(p.value) ? p.value : null,
          itemStyle: p.colorKey
            ? {
                color: resolvePointColor(theme, p.colorKey, accentColor),
                borderColor: theme.bgSurface,
                borderWidth: 1.5,
              }
            : undefined,
        })),
        z: 3,
      });
    }

    return {
      animation: false,
      grid: {
        top: 16,
        left: 44,
        right: 16,
        bottom: 28,
      },
      tooltip: {
        trigger: 'axis',
        axisPointer: {
          type: chartType === 'bar' ? 'shadow' : 'line',
          lineStyle: { color: theme.borderStrong, width: 1 },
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
          if (idx === undefined || idx < 0 || idx >= points.length) return '';
          const pt = points[idx];
          if (!pt) return '';

          const lines = [
            `<div style="font-weight:600;margin-bottom:4px">${formatDateMedium(pt.day, intlLocale)}</div>`,
            `<div style="font-variant-numeric:tabular-nums">${t('common.value')}: <strong>${isFiniteNumber(pt.value) ? `${formatNumber(pt.value, decimals, intlLocale)} ${unit}`.trim() : '--'}</strong></div>`,
          ];
          if (isFiniteNumber(pt.baselineLow) && isFiniteNumber(pt.baselineHigh)) {
            lines.push(
              `<div style="font-variant-numeric:tabular-nums;color:${theme.textSecondary};margin-top:2px">${t('common.personalBand')}: ${formatNumber(pt.baselineLow, decimals, intlLocale)}–${formatNumber(pt.baselineHigh, decimals, intlLocale)} ${unit}</div>`,
            );
          }
          if (pt.extraLabel) {
            lines.push(
              `<div style="font-variant-numeric:tabular-nums;color:${theme.textSecondary};margin-top:2px">${pt.extraLabel}</div>`,
            );
          }
          return lines.join('');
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
          formatter: (val: string) => formatDateShort(val, intlLocale),
        },
      },
      yAxis: {
        type: 'value',
        min: finalMin,
        max: finalMax,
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
          formatter: (val: number) =>
            formatNumber(val, decimals > 0 && finalMax - finalMin <= 5 ? 1 : 0, intlLocale),
        },
      },
      series,
    };
  }, [points, unit, decimals, accent, chartType, yMin, yMax, minSpan, referenceLines, intlLocale, t]);

  const handleClick = (ev: EChartClickEvent) => {
    if (!onSelectDay || ev.dataIndex === undefined) return;
    const pt = points[ev.dataIndex];
    if (pt) onSelectDay(pt.day);
  };

  return (
    <EChart
      option={option}
      height={height}
      onPointClick={onSelectDay ? handleClick : undefined}
    />
  );
}
