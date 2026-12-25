import { useMemo } from 'react';
import type { LabDayComparison } from '../api/types';
import {
  computeSafeYBounds,
  formatDateMedium,
  formatDateShort,
  formatDurationMin,
  formatNumber,
  formatSignedDelta,
  isFiniteNumber,
} from '../lib/format';
import { useI18n, type IntlLocale, type TranslationKey } from '../lib/i18n';
import { readChartTheme, type ChartTheme } from '../styles/theme';
import type { ECOption } from './echarts';
import { EChart } from './EChart';

export type LabChartMetricKey =
  | 'recovery'
  | 'strain'
  | 'hybrid_load'
  | 'total_sleep_min'
  | 'avg_hrv'
  | 'resting_hr';

interface LabOverlayChartProps {
  days: LabDayComparison[];
  metric: LabChartMetricKey;
  height?: number;
}

interface MetricConfig {
  labelKey?: TranslationKey;
  staticLabel?: string;
  unit: string;
  decimals: number;
  yMin?: number;
  yMax?: number;
  minSpan: number;
  getProd: (d: LabDayComparison) => number | null;
  getCand: (d: LabDayComparison) => number | null;
  getDelta: (d: LabDayComparison) => number | null;
  formatValue: (v: number | null, intlLocale: IntlLocale) => string;
  resolveColor: (theme: ChartTheme) => string;
}

const METRIC_CONFIG: Record<LabChartMetricKey, MetricConfig> = {
  recovery: {
    staticLabel: 'Recovery',
    unit: '%',
    decimals: 0,
    yMin: 0,
    yMax: 100,
    minSpan: 20,
    getProd: (d) => d.production.recovery,
    getCand: (d) => d.candidate.recovery,
    getDelta: (d) => d.deltas.recovery,
    formatValue: (v, il) => (isFiniteNumber(v) ? `${formatNumber(v, 0, il)}%` : '--'),
    resolveColor: (t) => t.recoveryHigh,
  },
  strain: {
    staticLabel: 'Strain',
    unit: '',
    decimals: 1,
    yMin: 0,
    yMax: 21,
    minSpan: 4,
    getProd: (d) => d.production.strain,
    getCand: (d) => d.candidate.strain,
    getDelta: (d) => d.deltas.strain,
    formatValue: (v, il) => formatNumber(v, 1, il),
    resolveColor: (t) => t.pillarStrain,
  },
  hybrid_load: {
    labelKey: 'workouts.hybridLoad',
    unit: 'AU',
    decimals: 0,
    yMin: 0,
    minSpan: 20,
    getProd: (d) => d.production.hybrid_load,
    getCand: (d) => d.candidate.hybrid_load,
    getDelta: (d) => d.deltas.hybrid_load,
    formatValue: (v, il) => (isFiniteNumber(v) ? `${formatNumber(v, 0, il)} AU` : '--'),
    resolveColor: (t) => t.pillarStrain,
  },
  total_sleep_min: {
    labelKey: 'nav.sleep',
    unit: 'min',
    decimals: 0,
    yMin: 0,
    minSpan: 60,
    getProd: (d) => d.production.total_sleep_min,
    getCand: (d) => d.candidate.total_sleep_min,
    getDelta: (d) => d.deltas.total_sleep_min,
    formatValue: (v) => formatDurationMin(v),
    resolveColor: (t) => t.pillarSleep,
  },
  avg_hrv: {
    staticLabel: 'HRV (RMSSD)',
    unit: 'ms',
    decimals: 0,
    yMin: 0,
    minSpan: 14,
    getProd: (d) => d.production.avg_hrv,
    getCand: (d) => d.candidate.avg_hrv,
    getDelta: (d) => d.deltas.avg_hrv,
    formatValue: (v, il) => (isFiniteNumber(v) ? `${formatNumber(v, 0, il)} ms` : '--'),
    resolveColor: (t) => t.pillarHrv,
  },
  resting_hr: {
    staticLabel: 'RHR',
    unit: 'bpm',
    decimals: 0,
    yMin: 30,
    minSpan: 10,
    getProd: (d) => d.production.resting_hr,
    getCand: (d) => d.candidate.resting_hr,
    getDelta: (d) => d.deltas.resting_hr,
    formatValue: (v, il) => (isFiniteNumber(v) ? `${formatNumber(v, 0, il)} bpm` : '--'),
    resolveColor: (t) => t.textPrimary,
  },
};

export function LabOverlayChart({ days, metric, height = 260 }: LabOverlayChartProps) {
  const { intlLocale, t } = useI18n();
  const cfg = METRIC_CONFIG[metric];
  const metricLabel = cfg.labelKey ? t(cfg.labelKey) : (cfg.staticLabel ?? metric);

  const ordered = useMemo(
    () => [...days].sort((a, b) => a.day.localeCompare(b.day)),
    [days],
  );

  const hasAnyValue = useMemo(
    () =>
      ordered.some(
        (d) => isFiniteNumber(cfg.getProd(d)) || isFiniteNumber(cfg.getCand(d)),
      ),
    [ordered, cfg],
  );

  const option = useMemo<ECOption>(() => {
    const theme = readChartTheme();
    const candidateColor = cfg.resolveColor(theme);
    const categories = ordered.map((d) => d.day);

    const prodVals = ordered.map((d) => {
      const v = cfg.getProd(d);
      return isFiniteNumber(v) ? v : null;
    });
    const candVals = ordered.map((d) => {
      const v = cfg.getCand(d);
      return isFiniteNumber(v) ? v : null;
    });

    const bounds = computeSafeYBounds([...prodVals, ...candVals], {
      minFloor: cfg.yMin,
      maxCeil: cfg.yMax,
      minSpan: cfg.minSpan,
    });
    const finalMin = cfg.yMin !== undefined && cfg.yMax !== undefined ? cfg.yMin : bounds.min;
    const finalMax = cfg.yMin !== undefined && cfg.yMax !== undefined ? cfg.yMax : bounds.max;

    const showSymbols = ordered.length <= 12;
    const symbolSize = ordered.length <= 3 ? 9 : 6;

    const referenceLines =
      metric === 'recovery'
        ? {
            silent: true,
            symbol: ['none', 'none'] as [string, string],
            lineStyle: { color: theme.borderStrong, type: 'dashed' as const, width: 1 },
            label: { show: false },
            data: [{ yAxis: 34 }, { yAxis: 67 }],
          }
        : undefined;

    return {
      animation: false,
      grid: {
        top: 16,
        left: 52,
        right: 16,
        bottom: 28,
      },
      tooltip: {
        trigger: 'axis',
        axisPointer: {
          type: 'line',
          lineStyle: { color: theme.borderStrong, width: 1 },
        },
        backgroundColor: theme.bgSurfaceElevated,
        borderColor: theme.borderStrong,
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
          if (idx === undefined || idx < 0 || idx >= ordered.length) return '';
          const row = ordered[idx];
          if (!row) return '';

          const prodVal = cfg.getProd(row);
          const candVal = cfg.getCand(row);
          const deltaVal = cfg.getDelta(row);

          const lines = [
            `<div style="font-weight:600;margin-bottom:4px">${formatDateMedium(row.day, intlLocale)}</div>`,
            `<div style="display:flex;align-items:center;justify-content:space-between;gap:12px;font-family:${theme.fontNumeric};font-variant-numeric:tabular-nums"><span style="color:${theme.textSecondary}">${t('lab.chartProd')}</span><strong>${cfg.formatValue(prodVal, intlLocale)}</strong></div>`,
            `<div style="display:flex;align-items:center;justify-content:space-between;gap:12px;font-family:${theme.fontNumeric};font-variant-numeric:tabular-nums;margin-top:2px"><span style="color:${candidateColor}">${t('lab.chartCand')}</span><strong>${cfg.formatValue(candVal, intlLocale)}</strong></div>`,
          ];
          if (isFiniteNumber(deltaVal)) {
            lines.push(
              `<div style="display:flex;align-items:center;justify-content:space-between;gap:12px;font-family:${theme.fontNumeric};font-variant-numeric:tabular-nums;margin-top:4px;padding-top:4px;border-top:1px solid ${theme.borderSubtle};color:${theme.textSecondary}"><span>${t('lab.chartDelta')}</span><strong style="color:${theme.textPrimary}">${formatSignedDelta(deltaVal, cfg.unit, cfg.decimals, intlLocale)}</strong></div>`,
            );
          }
          if (metric === 'recovery' && row.recovery_band_changed) {
            lines.push(
              `<div style="margin-top:4px;color:${theme.recoveryMid};font-weight:600">${t('lab.chartBandChanged')}</div>`,
            );
          }
          return lines.join('');
        },
      },
      xAxis: {
        type: 'category',
        data: categories,
        axisLine: { lineStyle: { color: theme.borderSubtle } },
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
            metric === 'total_sleep_min'
              ? `${formatNumber(val / 60, 1, intlLocale)}h`
              : formatNumber(val, cfg.decimals > 0 && finalMax - finalMin <= 5 ? 1 : 0, intlLocale),
        },
      },
      series: [
        {
          name: t('lab.chartProd'),
          type: 'line',
          connectNulls: false,
          smooth: ordered.length > 3 ? 0.15 : false,
          showSymbol: showSymbols,
          symbol: 'circle',
          symbolSize: Math.max(5, symbolSize - 1),
          lineStyle: {
            color: theme.textSecondary,
            width: 1.8,
            type: 'dashed',
          },
          itemStyle: {
            color: theme.bgSurface,
            borderColor: theme.textSecondary,
            borderWidth: 1.8,
          },
          markLine: referenceLines,
          data: prodVals,
          z: 2,
        },
        {
          name: t('lab.chartCand'),
          type: 'line',
          connectNulls: false,
          smooth: ordered.length > 3 ? 0.15 : false,
          showSymbol: showSymbols,
          symbol: 'circle',
          symbolSize,
          lineStyle: {
            color: candidateColor,
            width: 2.2,
          },
          itemStyle: {
            color: candidateColor,
            borderColor: theme.bgSurface,
            borderWidth: 1.5,
          },
          data: candVals,
          z: 3,
        },
      ],
    };
  }, [ordered, cfg, metric, intlLocale, t]);

  if (!hasAnyValue) {
    return (
      <div
        className="flex h-[220px] flex-col items-center justify-center rounded-xl border border-dashed px-6 text-center"
        style={{
          borderColor: 'var(--color-border-strong)',
          backgroundColor: 'var(--color-bg-surface-elevated)',
        }}
      >
        <p
          className="font-medium"
          style={{ fontSize: 'var(--font-size-body)', color: 'var(--color-text-primary)' }}
        >
          {t('lab.chartNoValuesTitle', { metric: metricLabel })}
        </p>
        <p
          className="mt-1 max-w-sm"
          style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-secondary)' }}
        >
          {t('lab.chartNoValuesDesc')}
        </p>
      </div>
    );
  }

  return (
    <div className="space-y-2.5">
      <div
        className="flex flex-wrap items-center gap-4"
        style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-secondary)' }}
      >
        <span className="inline-flex items-center gap-2">
          <span
            className="inline-block h-0.5 w-4 border-t-2 border-dashed"
            style={{ borderColor: 'var(--color-text-secondary)' }}
          />
          {t('lab.chartProdDefault')}
        </span>
        <span className="inline-flex items-center gap-2">
          <span
            className="inline-block h-0.5 w-4"
            style={{
              backgroundColor:
                metric === 'recovery'
                  ? 'var(--color-recovery-high)'
                  : metric === 'total_sleep_min'
                    ? 'var(--color-pillar-sleep)'
                    : metric === 'avg_hrv'
                      ? 'var(--color-pillar-hrv)'
                      : metric === 'resting_hr'
                        ? 'var(--color-text-primary)'
                        : 'var(--color-pillar-strain)',
            }}
          />
          {t('lab.chartCandSim')}
        </span>
      </div>
      <EChart option={option} height={height} />
    </div>
  );
}
