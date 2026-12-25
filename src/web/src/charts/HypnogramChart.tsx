import { useMemo } from 'react';
import type { SleepHrPointResponse, SleepStageEpochResponse } from '../api/types';
import { computeSafeYBounds, formatNumber, formatTime24 } from '../lib/format';
import { useI18n } from '../lib/i18n';
import { readChartTheme } from '../styles/theme';
import type { ECOption } from './echarts';
import { EChart } from './EChart';

interface HypnogramChartProps {
  stages: SleepStageEpochResponse[];
  hrSeries: SleepHrPointResponse[];
  height?: number;
}

interface StageBlock {
  startMs: number;
  endMs: number;
  stage: string;
  level: number;
}

const STAGE_LEVEL: Record<string, number> = {
  deep: 0,
  light: 1,
  rem: 2,
  wake: 3,
  unknown: 1.5,
};

function coalesceEpochs(stages: SleepStageEpochResponse[]): StageBlock[] {
  if (stages.length === 0) return [];
  const sorted = [...stages].sort((a, b) => a.ts - b.ts);
  const blocks: StageBlock[] = [];

  for (const ep of sorted) {
    const startMs = ep.ts * 1000;
    const endMs = (ep.ts + 30) * 1000;
    const stage = ep.stage.toLowerCase();
    const level = STAGE_LEVEL[stage] ?? 1;
    const prev = blocks[blocks.length - 1];

    if (prev && prev.stage === stage && Math.abs(prev.endMs - startMs) <= 1000) {
      prev.endMs = endMs;
    } else {
      blocks.push({ startMs, endMs, stage, level });
    }
  }
  return blocks;
}

export function HypnogramChart({ stages, hrSeries, height = 270 }: HypnogramChartProps) {
  const { intlLocale, t } = useI18n();

  const option = useMemo<ECOption>(() => {
    const theme = readChartTheme();
    const blocks = coalesceEpochs(stages);
    const stageLabels: Record<string, string> = {
      deep: t('sleep.stageDeep'),
      light: t('sleep.stageLight'),
      rem: t('sleep.stageRem'),
      wake: t('sleep.stageWake'),
      unknown: t('sleep.stageUnknown'),
    };
    const yLevelLabels: Record<number, string> = {
      0: t('sleep.stageDeep'),
      1: t('sleep.stageLight'),
      2: t('sleep.stageRem'),
      3: t('sleep.stageWake'),
    };
    const hrSeriesName = t('sleep.chartHrSeries');
    const stageSeriesName = t('sleep.chartStageSeries');

    const stageColor = (stage: string): string => {
      switch (stage) {
        case 'deep':
          return theme.sleepDeep;
        case 'rem':
          return theme.sleepRem;
        case 'light':
          return theme.sleepLight;
        case 'wake':
          return theme.sleepWake;
        default:
          return theme.sleepUnknown;
      }
    };

    const hrPoints: Array<[number, number]> = hrSeries
      .map((p): [number, number] | null => {
        const ms = new Date(p.ts).getTime();
        if (Number.isNaN(ms) || !Number.isFinite(p.avg_bpm)) return null;
        return [ms, Math.round(p.avg_bpm)];
      })
      .filter((pt): pt is [number, number] => pt !== null);

    const hasHr = hrPoints.length > 0;
    const hrBounds = computeSafeYBounds(
      hrPoints.map((p) => p[1]),
      { minFloor: 35, maxCeil: 140, minSpan: 14 },
    );

    const allStartMs = [
      ...blocks.map((b) => b.startMs),
      ...hrPoints.map((p) => p[0]),
    ];
    const allEndMs = [
      ...blocks.map((b) => b.endMs),
      ...hrPoints.map((p) => p[0]),
    ];
    const minX = allStartMs.length > 0 ? Math.min(...allStartMs) : undefined;
    const maxX = allEndMs.length > 0 ? Math.max(...allEndMs) : undefined;

    const customData = blocks.map((b) => [b.startMs, b.endMs, b.level, b.stage]);

    const stageByMs = (tsMs: number): string | null => {
      let lo = 0;
      let hi = blocks.length - 1;
      while (lo <= hi) {
        const mid = (lo + hi) >> 1;
        const blk = blocks[mid];
        if (!blk) break;
        if (tsMs < blk.startMs) {
          hi = mid - 1;
        } else if (tsMs >= blk.endMs) {
          lo = mid + 1;
        } else {
          return blk.stage;
        }
      }
      return null;
    };

    return {
      animation: false,
      grid: {
        top: 18,
        left: 72,
        right: hasHr ? 48 : 18,
        bottom: 34,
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
          let tsMs: number | null = null;
          let hrVal: number | null = null;
          let stageFromCustom: string | null = null;

          for (const entry of list) {
            if (!entry || typeof entry !== 'object') continue;
            const item = entry as { seriesName?: string; value?: unknown; axisValue?: unknown };
            if (typeof item.axisValue === 'number') {
              tsMs = item.axisValue;
            }
            if (item.seriesName === hrSeriesName && Array.isArray(item.value)) {
              const v = item.value[1];
              if (typeof v === 'number' && Number.isFinite(v)) hrVal = v;
              if (tsMs === null && typeof item.value[0] === 'number') tsMs = item.value[0];
            } else if (item.seriesName === stageSeriesName && Array.isArray(item.value)) {
              if (typeof item.value[3] === 'string') stageFromCustom = item.value[3];
              if (tsMs === null && typeof item.value[0] === 'number') tsMs = item.value[0];
            }
          }

          if (tsMs === null) return '';
          const stage = stageFromCustom ?? stageByMs(tsMs);
          const stageLabel = stage ? (stageLabels[stage] ?? stage) : '--';
          const lines = [
            `<div style="font-variant-numeric:tabular-nums;font-weight:600;margin-bottom:4px">${formatTime24(tsMs, intlLocale)}</div>`,
            `<div style="display:flex;align-items:center;gap:6px"><span style="display:inline-block;width:8px;height:8px;border-radius:9999px;background:${stage ? stageColor(stage) : theme.textMuted}"></span><span>${t('sleep.chartStageLabel')}: <strong>${stageLabel}</strong></span></div>`,
          ];
          if (hrVal !== null) {
            lines.push(
              `<div style="margin-top:2px;font-variant-numeric:tabular-nums;color:${theme.textSecondary}">${hrSeriesName}: <strong style="color:${theme.textPrimary}">${formatNumber(hrVal, 0, intlLocale)} bpm</strong></div>`,
            );
          }
          return lines.join('');
        },
      },
      dataZoom: [
        {
          type: 'inside',
          xAxisIndex: 0,
          filterMode: 'none',
          zoomOnMouseWheel: false,
          preventDefaultMouseMove: false,
        },
      ],
      xAxis: {
        type: 'time',
        min: minX,
        max: maxX,
        axisLine: { show: false },
        axisTick: { show: false },
        splitLine: { show: false },
        axisLabel: {
          color: theme.textTertiary,
          fontSize: 11,
          fontFamily: theme.fontNumeric,
          formatter: (val: number) => formatTime24(val, intlLocale),
        },
      },
      yAxis: [
        {
          type: 'value',
          min: -0.5,
          max: 3.5,
          interval: 1,
          axisLine: { show: false },
          axisTick: { show: false },
          splitLine: {
            show: true,
            lineStyle: { color: theme.chartGridline, type: 'solid' },
          },
          axisLabel: {
            color: theme.textSecondary,
            fontSize: 11,
            fontFamily: theme.fontSans,
            formatter: (val: number) => yLevelLabels[val] ?? '',
          },
        },
        {
          type: 'value',
          show: hasHr,
          min: hrBounds.min,
          max: hrBounds.max,
          splitNumber: 3,
          axisLine: { show: false },
          axisTick: { show: false },
          splitLine: { show: false },
          axisLabel: {
            color: theme.textTertiary,
            fontSize: 11,
            fontFamily: theme.fontNumeric,
            formatter: (val: number) => `${Math.round(val)}`,
          },
        },
      ],
      series: [
        {
          name: stageSeriesName,
          type: 'custom',
          yAxisIndex: 0,
          silent: false,
          z: 2,
          renderItem: (_params, api) => {
            const startMs = Number(api.value(0));
            const endMs = Number(api.value(1));
            const level = Number(api.value(2));
            const stage = String(api.value(3));

            if (stage === 'unknown') {
              const topLeft = api.coord([startMs, 3.45]);
              const bottomRight = api.coord([endMs, -0.45]);
              const x0 = topLeft[0] ?? 0;
              const y0 = topLeft[1] ?? 0;
              const x1 = bottomRight[0] ?? x0;
              const y1 = bottomRight[1] ?? y0;
              const width = Math.max(1.5, x1 - x0);
              const rectHeight = Math.max(2, y1 - y0);
              return {
                type: 'rect',
                shape: {
                  x: x0,
                  y: y0,
                  width,
                  height: rectHeight,
                },
                style: {
                  fill: theme.sleepUnknown,
                },
              };
            }

            const startPt = api.coord([startMs, level]);
            const endPt = api.coord([endMs, level]);
            const startX = startPt[0] ?? 0;
            const startY = startPt[1] ?? 0;
            const endX = endPt[0] ?? startX;
            const bandSize = api.size ? api.size([0, 1]) : [0, 28];
            const bandHeight = Array.isArray(bandSize) ? (bandSize[1] ?? 28) : 28;
            const barHeight = Math.max(12, Math.min(26, bandHeight * 0.56));
            const width = Math.max(1.5, endX - startX);

            return {
              type: 'rect',
              shape: {
                x: startX,
                y: startY - barHeight / 2,
                width,
                height: barHeight,
                r: width > 4 ? 3 : 1,
              },
              style: {
                fill: stageColor(stage),
              },
            };
          },
          encode: { x: [0, 1], y: 2 },
          data: customData,
        },
        ...(hasHr
          ? [
              {
                name: hrSeriesName,
                type: 'line' as const,
                yAxisIndex: 1,
                z: 4,
                smooth: 0.25,
                showSymbol: hrPoints.length <= 3,
                symbolSize: 5,
                lineStyle: {
                  color: theme.accentRecoveryBlue,
                  width: 1.6,
                  opacity: 0.85,
                },
                itemStyle: {
                  color: theme.accentRecoveryBlue,
                },
                data: hrPoints,
              },
            ]
          : []),
      ],
    };
  }, [stages, hrSeries, intlLocale, t]);

  return <EChart option={option} height={height} />;
}
