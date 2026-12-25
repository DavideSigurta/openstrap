import { useMemo } from 'react';
import type { WorkoutHrSampleResponse } from '../api/types';
import {
  computeSafeYBounds,
  formatElapsedClock,
  formatHrrDelta,
  formatNumber,
  formatTime24,
  isFiniteNumber,
} from '../lib/format';
import { useI18n } from '../lib/i18n';
import { readChartTheme } from '../styles/theme';
import type { ECOption } from './echarts';
import { EChart } from './EChart';

interface WorkoutHrChartProps {
  samples: WorkoutHrSampleResponse[];
  workoutDurationS: number;
  postWindowS: number;
  hrr1Min: number | null;
  hrr2Min: number | null;
  height?: number;
}

export function WorkoutHrChart({
  samples,
  workoutDurationS,
  postWindowS,
  hrr1Min,
  hrr2Min,
  height = 220,
}: WorkoutHrChartProps) {
  const { intlLocale, t } = useI18n();

  const validSamples = useMemo(
    () =>
      samples
        .filter((s) => Number.isFinite(s.elapsed_s) && Number.isFinite(s.bpm))
        .sort((a, b) => a.elapsed_s - b.elapsed_s),
    [samples],
  );

  const sampleByElapsed = useMemo(() => {
    const map = new Map<number, WorkoutHrSampleResponse>();
    for (const s of validSamples) {
      map.set(s.elapsed_s, s);
    }
    return map;
  }, [validSamples]);

  const option = useMemo<ECOption>(() => {
    const theme = readChartTheme();
    const workoutSeriesName = t('workouts.chartWorkoutSeries');
    const recoverySeriesName = t('workouts.chartRecoverySeries');

    const safeDurationS = Number.isFinite(workoutDurationS) && workoutDurationS > 0
      ? Math.round(workoutDurationS)
      : 0;

    const workoutPts: Array<[number, number]> = [];
    const recoveryPts: Array<[number, number]> = [];

    for (const s of validSamples) {
      const pt: [number, number] = [s.elapsed_s, Math.round(s.bpm)];
      if (s.phase === 'recovery') {
        recoveryPts.push(pt);
      } else {
        workoutPts.push(pt);
      }
    }

    const lastWorkout = workoutPts[workoutPts.length - 1];
    const firstRecovery = recoveryPts[0];
    const bridgedRecoveryPts: Array<[number, number]> =
      lastWorkout && firstRecovery && firstRecovery[0] - lastWorkout[0] <= 15
        ? [lastWorkout, ...recoveryPts]
        : recoveryPts;

    const minElapsed = validSamples[0]?.elapsed_s ?? 0;
    const maxSampleElapsed = validSamples[validSamples.length - 1]?.elapsed_s ?? safeDurationS;
    const xMin = Math.min(0, minElapsed);
    const xMax = Math.max(
      xMin + 60,
      safeDurationS,
      maxSampleElapsed,
      recoveryPts.length > 0 ? safeDurationS + Math.min(postWindowS, 180) : 0,
    );

    const yBounds = computeSafeYBounds(
      validSamples.map((s) => s.bpm),
      { minFloor: 40, maxCeil: 225, minSpan: 24 },
    );

    const hasRecoveryWindow = safeDurationS > 0 && xMax > safeDurationS;

    const markLineData: Array<{
      xAxis: number;
      lineStyle: { color: string; type: 'dashed' | 'dotted'; width: number };
      label: {
        show: boolean;
        formatter: string;
        color: string;
        fontSize: number;
        fontFamily: string;
        position: 'insideEndTop';
        distance: number;
      };
    }> = [];

    if (hasRecoveryWindow) {
      markLineData.push({
        xAxis: safeDurationS,
        lineStyle: { color: theme.borderStrong, type: 'dashed', width: 1 },
        label: {
          show: true,
          formatter: t('workouts.chartEndMarker'),
          color: theme.textSecondary,
          fontSize: 10,
          fontFamily: theme.fontNumeric,
          position: 'insideEndTop',
          distance: 4,
        },
      });

      if (recoveryPts.length > 0 && safeDurationS + 60 <= xMax) {
        markLineData.push({
          xAxis: safeDurationS + 60,
          lineStyle: { color: theme.accentTeal, type: 'dotted', width: 1 },
          label: {
            show: true,
            formatter: '+1′',
            color: theme.accentTeal,
            fontSize: 10,
            fontFamily: theme.fontNumeric,
            position: 'insideEndTop',
            distance: 4,
          },
        });
      }

      if (recoveryPts.length > 0 && safeDurationS + 120 <= xMax) {
        markLineData.push({
          xAxis: safeDurationS + 120,
          lineStyle: { color: theme.textTertiary, type: 'dotted', width: 1 },
          label: {
            show: true,
            formatter: '+2′',
            color: theme.textSecondary,
            fontSize: 10,
            fontFamily: theme.fontNumeric,
            position: 'insideEndTop',
            distance: 4,
          },
        });
      }
    }

    const markArea = hasRecoveryWindow
      ? {
          silent: true,
          itemStyle: {
            color: theme.chartBaselineBand,
          },
          label: {
            show: false,
          },
          data: [[{ xAxis: safeDurationS }, { xAxis: xMax }] as [{ xAxis: number }, { xAxis: number }]],
        }
      : undefined;

    const markLine =
      markLineData.length > 0
        ? {
            silent: true,
            symbol: ['none', 'none'] as [string, string],
            data: markLineData,
          }
        : undefined;

    return {
      animation: false,
      grid: {
        top: 22,
        left: 42,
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
          let elapsed: number | null = null;
          let bpm: number | null = null;
          let phase: 'workout' | 'recovery' = 'workout';

          for (const entry of list) {
            if (!entry || typeof entry !== 'object') continue;
            const item = entry as { seriesName?: string; value?: unknown };
            if (Array.isArray(item.value) && typeof item.value[0] === 'number') {
              const x = item.value[0];
              const y = item.value[1];
              if (typeof y === 'number' && Number.isFinite(y)) {
                if (elapsed === null || item.seriesName === recoverySeriesName) {
                  elapsed = x;
                  bpm = y;
                  phase = item.seriesName === recoverySeriesName ? 'recovery' : 'workout';
                }
              }
            }
          }

          if (elapsed === null || bpm === null) return '';
          const sample = sampleByElapsed.get(elapsed);
          const effectivePhase = sample?.phase ?? phase;
          const timeLabel = sample ? formatTime24(sample.ts, intlLocale) : null;
          const elapsedText =
            effectivePhase === 'recovery' && safeDurationS > 0 && elapsed > safeDurationS
              ? t('workouts.chartPostSession', { time: formatElapsedClock(elapsed - safeDurationS) })
              : formatElapsedClock(elapsed);
          const dotColor = effectivePhase === 'recovery' ? theme.accentTeal : theme.accentRecoveryBlue;
          const phaseText = effectivePhase === 'recovery' ? recoverySeriesName : workoutSeriesName;

          return [
            `<div style="font-family:${theme.fontNumeric};font-variant-numeric:tabular-nums;font-weight:700;margin-bottom:4px">${elapsedText}${timeLabel ? ` · ${timeLabel}` : ''}</div>`,
            `<div style="display:flex;align-items:center;gap:6px;font-family:${theme.fontNumeric};font-variant-numeric:tabular-nums"><span style="display:inline-block;width:8px;height:8px;border-radius:9999px;background:${dotColor}"></span><span>${phaseText}: <strong>${formatNumber(bpm, 0, intlLocale)} bpm</strong></span></div>`,
          ].join('');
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
        type: 'value',
        min: xMin,
        max: xMax,
        splitNumber: 5,
        axisLine: { lineStyle: { color: theme.borderSubtle } },
        axisTick: { show: false },
        splitLine: { show: false },
        axisLabel: {
          color: theme.textTertiary,
          fontSize: 11,
          fontFamily: theme.fontNumeric,
          formatter: (val: number) => {
            if (safeDurationS > 0 && val > safeDurationS) {
              return `+${Math.round(val - safeDurationS)}s`;
            }
            return formatElapsedClock(val);
          },
        },
      },
      yAxis: {
        type: 'value',
        min: yBounds.min,
        max: yBounds.max,
        splitNumber: 3,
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
          name: workoutSeriesName,
          type: 'line',
          showSymbol: workoutPts.length <= 4,
          symbolSize: 6,
          sampling: workoutPts.length > 900 ? 'lttb' : undefined,
          lineStyle: {
            color: theme.accentRecoveryBlue,
            width: 2,
          },
          itemStyle: {
            color: theme.accentRecoveryBlue,
          },
          areaStyle: {
            color: {
              type: 'linear',
              x: 0,
              y: 0,
              x2: 0,
              y2: 1,
              colorStops: [
                { offset: 0, color: 'rgba(103, 174, 230, 0.16)' },
                { offset: 1, color: 'rgba(103, 174, 230, 0.00)' },
              ],
            },
          },
          markArea,
          markLine,
          data: workoutPts,
          z: 3,
        },
        ...(bridgedRecoveryPts.length > 0
          ? [
              {
                name: recoverySeriesName,
                type: 'line' as const,
                showSymbol: bridgedRecoveryPts.length <= 4,
                symbolSize: 6,
                lineStyle: {
                  color: theme.accentTeal,
                  width: 2,
                },
                itemStyle: {
                  color: theme.accentTeal,
                },
                data: bridgedRecoveryPts,
                z: 4,
              },
            ]
          : []),
      ],
    };
  }, [validSamples, sampleByElapsed, workoutDurationS, postWindowS, intlLocale, t]);

  if (validSamples.length === 0) {
    return (
      <div
        className="flex h-[180px] flex-col items-center justify-center rounded-xl border border-dashed px-5 text-center"
        style={{
          borderColor: 'var(--color-border-strong)',
          backgroundColor: 'var(--color-bg-surface)',
        }}
      >
        <p
          className="font-medium"
          style={{ fontSize: 'var(--font-size-body)', color: 'var(--color-text-primary)' }}
        >
          {t('workouts.chartNoSeriesTitle')}
        </p>
        <p
          className="mt-1 max-w-xs"
          style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-secondary)' }}
        >
          {t('workouts.chartNoSeriesDesc')}
        </p>
      </div>
    );
  }

  const hasRecoverySamples = validSamples.some((s) => s.phase === 'recovery');

  return (
    <div className="space-y-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div
          className="flex flex-wrap items-center gap-3"
          style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-secondary)' }}
        >
          <span className="inline-flex items-center gap-1.5">
            <span
              className="h-2 w-2 rounded-full"
              style={{ backgroundColor: 'var(--color-accent-recovery-blue)' }}
            />
            {t('workouts.chartWorkoutSeries')}
          </span>
          {hasRecoverySamples && (
            <span className="inline-flex items-center gap-1.5">
              <span
                className="h-2 w-2 rounded-full"
                style={{ backgroundColor: 'var(--color-accent-teal)' }}
              />
              {t('workouts.chartRecoveryLegend', { seconds: postWindowS })}
            </span>
          )}
        </div>

        {(isFiniteNumber(hrr1Min) || isFiniteNumber(hrr2Min)) && (
          <div
            className="font-numeric flex items-center gap-2"
            style={{ fontSize: 'var(--font-size-label)' }}
          >
            {isFiniteNumber(hrr1Min) && (
              <span className="wh-pill-in-range font-numeric">
                HRR 1′ {formatHrrDelta(hrr1Min, 'bpm', intlLocale)}
              </span>
            )}
            {isFiniteNumber(hrr2Min) && (
              <span className="wh-pill-neutral font-numeric">
                HRR 2′ {formatHrrDelta(hrr2Min, 'bpm', intlLocale)}
              </span>
            )}
          </div>
        )}
      </div>

      <EChart option={option} height={height} />
    </div>
  );
}
