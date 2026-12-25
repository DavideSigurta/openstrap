import { useMemo } from 'react';
import type { DailyMetricsItemResponse } from '../api/types';
import {
  computeSafeYBounds,
  formatDateMedium,
  formatDateShort,
  formatDurationMin,
  formatPct,
  isFiniteNumber,
} from '../lib/format';
import { useI18n } from '../lib/i18n';
import { readChartTheme } from '../styles/theme';
import type { ECOption } from './echarts';
import { EChart, type EChartClickEvent } from './EChart';

interface SleepDurationChartProps {
  days: DailyMetricsItemResponse[];
  selectedDay: string | null;
  onSelectDay: (day: string) => void;
  height?: number;
}

export function SleepDurationChart({
  days,
  selectedDay,
  onSelectDay,
  height = 220,
}: SleepDurationChartProps) {
  const { intlLocale, t } = useI18n();

  const option = useMemo<ECOption>(() => {
    const theme = readChartTheme();
    const categories = days.map((d) => d.day);

    const hours = days.map((d) =>
      isFiniteNumber(d.total_sleep_min) ? Number((d.total_sleep_min / 60).toFixed(2)) : null,
    );
    const latestTargetMin =
      [...days].reverse().find((d) => isFiniteNumber(d.sleep_target_min))?.sleep_target_min ?? 450;
    const targetHours = Number((latestTargetMin / 60).toFixed(2));

    const bounds = computeSafeYBounds([...hours, targetHours], {
      minFloor: 0,
      maxCeil: 14,
      minSpan: 4,
    });

    return {
      animation: false,
      grid: {
        top: 18,
        left: 42,
        right: 16,
        bottom: 28,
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
          if (idx === undefined) return '';
          const item = days[idx];
          if (!item) return '';
          return [
            `<div style="font-weight:600;margin-bottom:4px">${formatDateMedium(item.day, intlLocale)}</div>`,
            `<div style="font-variant-numeric:tabular-nums">${t('sleep.chartActualSleep')}: <strong>${formatDurationMin(item.total_sleep_min)}</strong></div>`,
            `<div style="font-variant-numeric:tabular-nums;color:${theme.textSecondary};margin-top:2px">${t('sleep.chartPerfEff', { perf: formatPct(item.sleep_performance_pct, 0, intlLocale), eff: formatPct(item.efficiency, 0, intlLocale) })}</div>`,
            `<div style="font-size:11px;color:${theme.textMuted};margin-top:4px">${t('sleep.chartClickToOpen')}</div>`,
          ].join('');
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
        min: 0,
        max: Math.max(bounds.max, Math.ceil(targetHours + 1)),
        splitNumber: 4,
        axisLine: { show: false },
        axisTick: { show: false },
        splitLine: { lineStyle: { color: theme.chartGridline } },
        axisLabel: {
          color: theme.textTertiary,
          fontSize: 11,
          fontFamily: theme.fontNumeric,
          formatter: (val: number) => `${val}h`,
        },
      },
      series: [
        {
          name: t('sleep.chartActualSleep'),
          type: 'bar',
          barMaxWidth: days.length <= 7 ? 30 : 18,
          cursor: 'pointer',
          data: days.map((d, i) => {
            const isSelected = d.day === selectedDay;
            return {
              value: hours[i] ?? null,
              itemStyle: {
                color: isSelected ? theme.textPrimary : theme.pillarSleep,
                opacity: isSelected ? 0.95 : 0.78,
                borderRadius: [4, 4, 0, 0],
              },
            };
          }),
          markLine: {
            silent: true,
            symbol: ['none', 'none'],
            lineStyle: {
              color: theme.textMuted,
              type: 'dashed',
              width: 1,
            },
            label: {
              show: true,
              position: 'insideEndTop',
              formatter: t('sleep.chartTarget', { value: formatDurationMin(latestTargetMin) }),
              color: theme.textSecondary,
              fontSize: 11,
              fontFamily: theme.fontNumeric,
            },
            data: [{ yAxis: targetHours }],
          },
        },
      ],
    };
  }, [days, selectedDay, intlLocale, t]);

  const handleClick = (ev: EChartClickEvent) => {
    if (ev.dataIndex === undefined) return;
    const item = days[ev.dataIndex];
    if (item) onSelectDay(item.day);
  };

  return <EChart option={option} height={height} onPointClick={handleClick} />;
}
