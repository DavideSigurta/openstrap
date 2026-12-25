import { useMemo } from 'react';
import type { DailyMetricsItemResponse } from '../api/types';
import {
  clockMinutesFromIso,
  computeSafeYBounds,
  formatClockMinutes,
  formatDateMedium,
  formatDateShort,
  isFiniteNumber,
} from '../lib/format';
import { useI18n } from '../lib/i18n';
import { readChartTheme } from '../styles/theme';
import type { ECOption } from './echarts';
import { EChart, type EChartClickEvent } from './EChart';

interface SleepScheduleChartProps {
  days: DailyMetricsItemResponse[];
  onSelectDay?: (day: string) => void;
  height?: number;
}

export function SleepScheduleChart({ days, onSelectDay, height = 220 }: SleepScheduleChartProps) {
  const { intlLocale, t } = useI18n();

  const option = useMemo<ECOption>(() => {
    const theme = readChartTheme();
    const categories = days.map((d) => d.day);

    const onsetMins = days.map((d) => clockMinutesFromIso(d.sleep_start, true));
    const wakeMins = days.map((d) => {
      const m = clockMinutesFromIso(d.sleep_end, false);
      return m !== null ? m + 1440 : null;
    });

    const bounds = computeSafeYBounds([...onsetMins, ...wakeMins], {
      minFloor: 18 * 60,
      maxCeil: 38 * 60,
      minSpan: 180,
    });

    const validCount = onsetMins.filter(isFiniteNumber).length;

    return {
      animation: false,
      grid: {
        top: 16,
        left: 50,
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
            `<div style="font-variant-numeric:tabular-nums">${t('sleep.chartOnset')}: <strong>${formatClockMinutes(onsetMins[idx])}</strong></div>`,
            `<div style="font-variant-numeric:tabular-nums;margin-top:2px">${t('sleep.chartWake')}: <strong>${formatClockMinutes(wakeMins[idx])}</strong></div>`,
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
        inverse: true,
        min: Math.floor(bounds.min / 60) * 60,
        max: Math.ceil(bounds.max / 60) * 60,
        interval: 120,
        axisLine: { show: false },
        axisTick: { show: false },
        splitLine: { lineStyle: { color: theme.chartGridline } },
        axisLabel: {
          color: theme.textTertiary,
          fontSize: 11,
          fontFamily: theme.fontNumeric,
          formatter: (val: number) => formatClockMinutes(val),
        },
      },
      series: [
        {
          name: t('sleep.chartOnset'),
          type: 'line',
          showSymbol: validCount <= 12,
          symbolSize: validCount <= 3 ? 9 : 6,
          lineStyle: { color: theme.sleepDeep, width: 2 },
          itemStyle: { color: theme.sleepDeep },
          data: onsetMins,
        },
        {
          name: t('sleep.chartWake'),
          type: 'line',
          showSymbol: validCount <= 12,
          symbolSize: validCount <= 3 ? 9 : 6,
          lineStyle: { color: theme.pillarSleep, width: 2 },
          itemStyle: { color: theme.pillarSleep },
          data: wakeMins,
        },
      ],
    };
  }, [days, intlLocale, t]);

  const handleClick = (ev: EChartClickEvent) => {
    if (!onSelectDay || ev.dataIndex === undefined) return;
    const item = days[ev.dataIndex];
    if (item) onSelectDay(item.day);
  };

  return <EChart option={option} height={height} onPointClick={onSelectDay ? handleClick : undefined} />;
}
