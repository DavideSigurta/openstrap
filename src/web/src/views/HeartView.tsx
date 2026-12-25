import { Activity, Check, ChevronLeft, ChevronRight, Flame, HeartPulse, Thermometer, Wind } from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';
import { ApiError, api } from '../api/client';
import type {
  BaselineItemResponse,
  DailyMetricsItemResponse,
  DailyWorkoutSummaryResponse,
  HrIntradayResponse,
  TimeframeDays,
} from '../api/types';
import { IntradayHrChart } from '../charts/IntradayHrChart';
import { MetricTrendChart, type TrendPoint } from '../charts/MetricTrendChart';
import { EmptyState } from '../components/EmptyState';
import { HowToReadAccordion } from '../components/HowToReadAccordion';
import { MetricInfoPopover } from '../components/MetricInfoPopover';
import { StatusPill } from '../components/StatusPill';
import {
  formatDateMedium,
  formatDurationSec,
  formatHrrDelta,
  formatNumber,
  formatPct,
  formatSignedDelta,
  getCalibrationNightsText,
  getMetadataNumber,
  getRecoveryCssVar,
  getRecoveryProtocolLabel,
  isFiniteNumber,
  lnRmssdToMs,
  shiftIsoDay,
  toIsoDay,
} from '../lib/format';
import type { MetricGlossaryId } from '../lib/glossary';
import { useI18n, type IntlLocale, type TranslationKey } from '../lib/i18n';
import { getSportLabel } from '../lib/sports';

interface HeartViewProps {
  deviceId?: string | null;
  dailyItems: DailyMetricsItemResponse[];
  baselinesByDay: Map<string, { hrv?: BaselineItemResponse; rhr?: BaselineItemResponse }>;
  workouts: DailyWorkoutSummaryResponse[];
  timeframe: TimeframeDays;
  loading: boolean;
  onOpenDayDrawer: (day: DailyMetricsItemResponse) => void;
  onOpenGuide: (metricId: MetricGlossaryId) => void;
}

type ProtocolFilter = 'all' | 'active' | 'passive' | 'unknown';
type TranslateFn = (key: TranslationKey, vars?: Record<string, string | number>) => string;

function recoveryColorKey(
  band: string | null | undefined,
  calibrating: boolean,
): TrendPoint['colorKey'] {
  if (calibrating) return 'calibrating';
  if (band === 'green') return 'high';
  if (band === 'yellow') return 'mid';
  if (band === 'red') return 'low';
  return 'calibrating';
}

type SkinTempTone = 'teal' | 'mid' | 'neutral' | 'calibrating';

function getSkinTempPresentation(
  devZ: number | null | undefined,
  baseline: BaselineItemResponse | undefined,
  intlLocale: IntlLocale,
  t: TranslateFn,
): { label: string; tone: SkinTempTone; subtext: string; detail: string; inRange: boolean } {
  const confidence = baseline?.confidence ?? 'calibrating';
  const hasValue = isFiniteNumber(devZ);
  const detail = hasValue ? `z = ${formatNumber(devZ, 2, intlLocale)}` : '';

  if (!hasValue || confidence === 'calibrating') {
    return {
      label: t('common.calibrating'),
      tone: 'neutral',
      subtext: t('heart.respNeedNights'),
      detail,
      inRange: false,
    };
  }

  const absZ = Math.abs(devZ);
  if (confidence === 'low') {
    return {
      label: absZ <= 1.8 ? t('common.withinNormal') : t('heart.skinTempRefining'),
      tone: 'neutral',
      subtext: t('heart.respRefining'),
      detail,
      inRange: absZ <= 1.8,
    };
  }

  if (absZ <= 1.0) {
    return {
      label: t('common.inRange'),
      tone: 'teal',
      subtext: t('heart.skinTempNormalDesc'),
      detail,
      inRange: true,
    };
  }
  if (absZ <= 1.8) {
    return {
      label: devZ > 0 ? t('heart.skinTempSlightlyHigh') : t('heart.skinTempSlightlyLow'),
      tone: 'mid',
      subtext: t('heart.skinTempSlightDesc'),
      detail,
      inRange: false,
    };
  }
  return {
    label: devZ > 0 ? t('common.aboveBand') : t('common.belowBand'),
    tone: 'mid',
    subtext: t('heart.skinTempOutDesc'),
    detail,
    inRange: false,
  };
}

export function HeartView({
  deviceId,
  dailyItems,
  baselinesByDay,
  workouts,
  timeframe,
  loading,
  onOpenDayDrawer,
  onOpenGuide,
}: HeartViewProps) {
  const { locale, intlLocale, t } = useI18n();
  const [protocolFilter, setProtocolFilter] = useState<ProtocolFilter>('all');

  const chronologicalDays = useMemo(
    () => [...dailyItems].sort((a, b) => a.day.localeCompare(b.day)),
    [dailyItems],
  );

  const descendingDays = useMemo(
    () => [...chronologicalDays].reverse(),
    [chronologicalDays],
  );

  const defaultHrDay = descendingDays[0]?.day ?? null;
  const [selectedHrDay, setSelectedHrDay] = useState<string | null>(defaultHrDay);
  const [intraday, setIntraday] = useState<HrIntradayResponse | null>(null);
  const [intradayLoading, setIntradayLoading] = useState(false);
  const [intradayError, setIntradayError] = useState<string | null>(null);

  useEffect(() => {
    if (!selectedHrDay || !chronologicalDays.some((d) => d.day === selectedHrDay)) {
      setSelectedHrDay(defaultHrDay);
    }
  }, [defaultHrDay, chronologicalDays, selectedHrDay]);

  const selectedHrItem = useMemo(
    () => chronologicalDays.find((d) => d.day === selectedHrDay) ?? null,
    [chronologicalDays, selectedHrDay],
  );

  const selectedHrChronoIdx = useMemo(
    () => chronologicalDays.findIndex((d) => d.day === selectedHrDay),
    [chronologicalDays, selectedHrDay],
  );

  const effectiveDeviceId = deviceId ?? selectedHrItem?.device_id ?? null;

  const [waveBBaselinesByDay, setWaveBBaselinesByDay] = useState<
    Map<string, { resp_rate?: BaselineItemResponse; skin_temp?: BaselineItemResponse }>
  >(new Map());

  useEffect(() => {
    if (!effectiveDeviceId) {
      setWaveBBaselinesByDay(new Map());
      return;
    }

    const controller = new AbortController();
    api
      .getBaselines(effectiveDeviceId, { limit: timeframe }, controller.signal)
      .then((res) => {
        if (controller.signal.aborted) return;
        const map = new Map<
          string,
          { resp_rate?: BaselineItemResponse; skin_temp?: BaselineItemResponse }
        >();
        for (const item of res.items) {
          const bucket = map.get(item.day) ?? {};
          if (item.metric_id === 'resp_rate') bucket.resp_rate = item;
          else if (item.metric_id === 'skin_temp') bucket.skin_temp = item;
          map.set(item.day, bucket);
        }
        setWaveBBaselinesByDay(map);
      })
      .catch((err) => {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        if (err instanceof ApiError && err.status === 401) return;
        if (!controller.signal.aborted) {
          setWaveBBaselinesByDay(new Map());
        }
      });

    return () => controller.abort();
  }, [effectiveDeviceId, timeframe]);

  useEffect(() => {
    if (!effectiveDeviceId || !selectedHrDay) {
      setIntraday(null);
      setIntradayLoading(false);
      setIntradayError(null);
      return;
    }

    const controller = new AbortController();
    setIntradayLoading(true);
    setIntradayError(null);

    api
      .getHrIntraday(effectiveDeviceId, selectedHrDay, 5, controller.signal)
      .then((res) => {
        if (!controller.signal.aborted) {
          setIntraday(res);
        }
      })
      .catch((err) => {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        if (err instanceof ApiError && err.status === 401) return;
        if (!controller.signal.aborted) {
          setIntraday(null);
          setIntradayError(
            err instanceof ApiError ? err.detail : t('heart.intradayLoadError'),
          );
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) {
          setIntradayLoading(false);
        }
      });

    return () => controller.abort();
  }, [effectiveDeviceId, selectedHrDay, t]);

  const dayByIso = useMemo(() => {
    const map = new Map<string, DailyMetricsItemResponse>();
    for (const d of dailyItems) map.set(d.day, d);
    return map;
  }, [dailyItems]);

  const hrvPoints = useMemo<TrendPoint[]>(() => {
    return chronologicalDays.map((d) => {
      const base = baselinesByDay.get(d.day)?.hrv;
      const hasBase =
        base !== undefined &&
        isFiniteNumber(base.ewma_mean) &&
        isFiniteNumber(base.mad_sigma);
      return {
        day: d.day,
        value: d.avg_hrv,
        baselineMean: hasBase ? lnRmssdToMs(base.ewma_mean) : null,
        baselineLow: hasBase ? lnRmssdToMs(base.ewma_mean! - base.mad_sigma!) : null,
        baselineHigh: hasBase ? lnRmssdToMs(base.ewma_mean! + base.mad_sigma!) : null,
      };
    });
  }, [chronologicalDays, baselinesByDay]);

  const rhrPoints = useMemo<TrendPoint[]>(() => {
    return chronologicalDays.map((d) => {
      const base = baselinesByDay.get(d.day)?.rhr;
      const hasBase =
        base !== undefined &&
        isFiniteNumber(base.ewma_mean) &&
        isFiniteNumber(base.mad_sigma);
      return {
        day: d.day,
        value: d.resting_hr,
        baselineMean: hasBase ? base.ewma_mean : null,
        baselineLow: hasBase ? base.ewma_mean! - base.mad_sigma! : null,
        baselineHigh: hasBase ? base.ewma_mean! + base.mad_sigma! : null,
      };
    });
  }, [chronologicalDays, baselinesByDay]);

  const recoveryPoints = useMemo<TrendPoint[]>(() => {
    return chronologicalDays.map((d) => ({
      day: d.day,
      value: d.recovery,
      colorKey: recoveryColorKey(d.recovery_band, d.calibrating || d.recovery === null),
      extraLabel: d.calibrating ? t('common.calibrating') : undefined,
    }));
  }, [chronologicalDays, t]);

  const strainPoints = useMemo<TrendPoint[]>(() => {
    return chronologicalDays.map((d) => ({
      day: d.day,
      value: d.strain,
      extraLabel: `${t('workouts.hybridLoad')}: ${formatNumber(d.hybrid_load, 0, intlLocale)} · TRIMP: ${formatNumber(d.trimp, 0, intlLocale)}`,
    }));
  }, [chronologicalDays, intlLocale, t]);

  const respRatePoints = useMemo<TrendPoint[]>(() => {
    return chronologicalDays.map((d) => {
      const base = waveBBaselinesByDay.get(d.day)?.resp_rate;
      const hasBase =
        base !== undefined &&
        base.confidence !== 'calibrating' &&
        isFiniteNumber(base.ewma_mean) &&
        isFiniteNumber(base.mad_sigma);
      return {
        day: d.day,
        value: d.resp_rate_bpm ?? null,
        baselineMean: hasBase ? base.ewma_mean : null,
        baselineLow: hasBase ? base.ewma_mean! - base.mad_sigma! : null,
        baselineHigh: hasBase ? base.ewma_mean! + base.mad_sigma! : null,
      };
    });
  }, [chronologicalDays, waveBBaselinesByDay]);

  const skinTempPoints = useMemo<TrendPoint[]>(() => {
    return chronologicalDays.map((d) => ({
      day: d.day,
      value: d.skin_temp_dev_z ?? null,
      baselineMean: 0,
      baselineLow: -1,
      baselineHigh: 1,
      extraLabel: isFiniteNumber(d.skin_temp_dev_z)
        ? `z = ${formatNumber(d.skin_temp_dev_z, 2, intlLocale)}`
        : undefined,
    }));
  }, [chronologicalDays, intlLocale]);

  const caloriesPoints = useMemo<TrendPoint[]>(() => {
    return chronologicalDays.map((d) => ({
      day: d.day,
      value: d.calories_kcal ?? null,
    }));
  }, [chronologicalDays]);

  const hrrWorkouts = useMemo(
    () =>
      workouts.filter(
        (w) => isFiniteNumber(w.hrr_1min) || isFiniteNumber(w.hrr_2min),
      ),
    [workouts],
  );

  const filteredHrrWorkouts = useMemo(() => {
    if (protocolFilter === 'all') return hrrWorkouts;
    return hrrWorkouts.filter((w) => (w.recovery_protocol || 'unknown') === protocolFilter);
  }, [hrrWorkouts, protocolFilter]);

  const highIntensityWorkouts = useMemo(
    () => workouts.filter((w) => isFiniteNumber(w.time_above_85_hrmax_s) && w.time_above_85_hrmax_s > 0),
    [workouts],
  );

  const totalAbove85Sec = useMemo(
    () =>
      workouts.reduce(
        (sum, w) => sum + (isFiniteNumber(w.time_above_85_hrmax_s) ? w.time_above_85_hrmax_s : 0),
        0,
      ),
    [workouts],
  );

  if (loading && dailyItems.length === 0) {
    return (
      <div className="space-y-4">
        <div className="grid grid-cols-2 gap-4 md:grid-cols-4">
          <div className="surface-card h-28 animate-pulse" />
          <div className="surface-card h-28 animate-pulse" />
          <div className="surface-card h-28 animate-pulse" />
          <div className="surface-card h-28 animate-pulse" />
        </div>
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          <div className="surface-card h-72 animate-pulse" />
          <div className="surface-card h-72 animate-pulse" />
        </div>
      </div>
    );
  }

  if (dailyItems.length === 0) {
    return (
      <EmptyState
        icon={<HeartPulse size={20} strokeWidth={1.6} />}
        title={t('heart.emptyTitle')}
        description={t('heart.emptyDesc')}
      />
    );
  }

  const latest = dailyItems[0]!;
  const latestBases = baselinesByDay.get(latest.day);
  const isCalibrating = latest.calibrating || latest.recovery === null;
  const calibrationText = getCalibrationNightsText(latestBases?.hrv, isCalibrating, locale);

  const latestWaveBBases = waveBBaselinesByDay.get(latest.day);
  let respBaseline = latestWaveBBases?.resp_rate;
  let skinTempBaseline = latestWaveBBases?.skin_temp;
  for (const [day, bucket] of waveBBaselinesByDay) {
    if (day > latest.day) continue;
    if (bucket.resp_rate && (!respBaseline || day > respBaseline.day)) {
      respBaseline = bucket.resp_rate;
    }
    if (bucket.skin_temp && (!skinTempBaseline || day > skinTempBaseline.day)) {
      skinTempBaseline = bucket.skin_temp;
    }
  }

  const respConfidence = respBaseline?.confidence ?? 'calibrating';
  const respValue = latest.resp_rate_bpm;
  const respBandLow =
    respBaseline &&
    isFiniteNumber(respBaseline.ewma_mean) &&
    isFiniteNumber(respBaseline.mad_sigma)
      ? respBaseline.ewma_mean - respBaseline.mad_sigma
      : null;
  const respBandHigh =
    respBaseline &&
    isFiniteNumber(respBaseline.ewma_mean) &&
    isFiniteNumber(respBaseline.mad_sigma)
      ? respBaseline.ewma_mean + respBaseline.mad_sigma
      : null;

  let respStatusLabel = t('common.calibrating');
  let respStatusTone: 'teal' | 'mid' | 'calibrating' = 'calibrating';
  let respStatusNote = t('heart.respNeedNights');
  let respInRange = false;
  if (isFiniteNumber(respValue) && respConfidence !== 'calibrating' && respBaseline) {
    if (respConfidence === 'low') {
      respStatusNote = t('heart.respRefining');
      if (isFiniteNumber(respBandLow) && isFiniteNumber(respBandHigh)) {
        if (respValue > respBandHigh) {
          respStatusLabel = t('common.aboveBand');
          respStatusTone = 'mid';
        } else if (respValue < respBandLow) {
          respStatusLabel = t('common.belowBand');
          respStatusTone = 'mid';
        } else {
          respStatusLabel = t('common.withinNormal');
          respStatusTone = 'calibrating';
          respInRange = true;
        }
      }
    } else {
      respStatusNote = t('heart.respCompared');
      if (isFiniteNumber(respBandLow) && isFiniteNumber(respBandHigh)) {
        if (respValue > respBandHigh) {
          respStatusLabel = t('common.aboveBand');
          respStatusTone = 'mid';
        } else if (respValue < respBandLow) {
          respStatusLabel = t('common.belowBand');
          respStatusTone = 'mid';
        } else {
          respStatusLabel = t('common.inRange');
          respStatusTone = 'teal';
          respInRange = true;
        }
      }
    }
  }

  const skinTempStatus = getSkinTempPresentation(
    latest.skin_temp_dev_z,
    skinTempBaseline,
    intlLocale,
    t,
  );

  const caloriesBmr = getMetadataNumber(latest.metadata, 'calories_bmr_kcal');
  const caloriesActiveRaw = getMetadataNumber(latest.metadata, 'calories_active_kcal');
  const caloriesWorkouts = getMetadataNumber(latest.metadata, 'calories_workouts_kcal');
  const caloriesActiveDaily = isFiniteNumber(caloriesActiveRaw)
    ? isFiniteNumber(caloriesWorkouts)
      ? Math.max(0, caloriesActiveRaw - caloriesWorkouts)
      : caloriesActiveRaw
    : null;

  const latestHrvMeanMs =
    latestBases?.hrv && isFiniteNumber(latestBases.hrv.ewma_mean)
      ? lnRmssdToMs(latestBases.hrv.ewma_mean)
      : null;
  const hrvDeltaMs =
    isFiniteNumber(latest.avg_hrv) && isFiniteNumber(latestHrvMeanMs)
      ? latest.avg_hrv - latestHrvMeanMs
      : null;
  const rhrDelta =
    isFiniteNumber(latest.resting_hr) &&
    latestBases?.rhr &&
    isFiniteNumber(latestBases.rhr.ewma_mean)
      ? latest.resting_hr - latestBases.rhr.ewma_mean
      : null;

  const validStrains = dailyItems.map((d) => d.strain).filter(isFiniteNumber);
  const avgStrain =
    validStrains.length > 0
      ? validStrains.reduce((a, b) => a + b, 0) / validStrains.length
      : null;
  const validHybrids = dailyItems.map((d) => d.hybrid_load).filter(isFiniteNumber);
  const avgHybrid =
    validHybrids.length > 0
      ? validHybrids.reduce((a, b) => a + b, 0) / validHybrids.length
      : null;

  const hasAnyRecovery = recoveryPoints.some((p) => isFiniteNumber(p.value));
  const hasHrvBand = hrvPoints.some((p) => isFiniteNumber(p.baselineLow));
  const hasRhrBand = rhrPoints.some((p) => isFiniteNumber(p.baselineLow));

  const openByDay = (isoDay: string) => {
    const found = dayByIso.get(isoDay);
    if (found) onOpenDayDrawer(found);
  };

  const hrvConfidence = latestBases?.hrv?.confidence ?? 'calibrating';
  const hrvLow =
    latestBases?.hrv &&
    isFiniteNumber(latestBases.hrv.ewma_mean) &&
    isFiniteNumber(latestBases.hrv.mad_sigma)
      ? lnRmssdToMs(latestBases.hrv.ewma_mean - latestBases.hrv.mad_sigma)
      : null;
  const hrvHigh =
    latestBases?.hrv &&
    isFiniteNumber(latestBases.hrv.ewma_mean) &&
    isFiniteNumber(latestBases.hrv.mad_sigma)
      ? lnRmssdToMs(latestBases.hrv.ewma_mean + latestBases.hrv.mad_sigma)
      : null;
  const hrvChecked =
    isFiniteNumber(latest.avg_hrv) &&
    hrvConfidence !== 'calibrating' &&
    isFiniteNumber(hrvLow) &&
    isFiniteNumber(hrvHigh);
  const hrvInRange =
    hrvChecked && latest.avg_hrv! >= hrvLow! && latest.avg_hrv! <= hrvHigh!;

  const rhrConfidence = latestBases?.rhr?.confidence ?? 'calibrating';
  const rhrLow =
    latestBases?.rhr &&
    isFiniteNumber(latestBases.rhr.ewma_mean) &&
    isFiniteNumber(latestBases.rhr.mad_sigma)
      ? latestBases.rhr.ewma_mean - latestBases.rhr.mad_sigma
      : null;
  const rhrHigh =
    latestBases?.rhr &&
    isFiniteNumber(latestBases.rhr.ewma_mean) &&
    isFiniteNumber(latestBases.rhr.mad_sigma)
      ? latestBases.rhr.ewma_mean + latestBases.rhr.mad_sigma
      : null;
  const rhrChecked =
    isFiniteNumber(latest.resting_hr) &&
    rhrConfidence !== 'calibrating' &&
    isFiniteNumber(rhrLow) &&
    isFiniteNumber(rhrHigh);
  const rhrInRange =
    rhrChecked && latest.resting_hr! >= rhrLow! && latest.resting_hr! <= rhrHigh!;

  const respChecked =
    isFiniteNumber(respValue) &&
    respConfidence !== 'calibrating' &&
    isFiniteNumber(respBandLow) &&
    isFiniteNumber(respBandHigh);
  const skinTempChecked =
    isFiniteNumber(latest.skin_temp_dev_z) &&
    (skinTempBaseline?.confidence ?? 'calibrating') !== 'calibrating';

  const hmCheckedCount =
    (hrvChecked ? 1 : 0) +
    (rhrChecked ? 1 : 0) +
    (respChecked ? 1 : 0) +
    (skinTempChecked ? 1 : 0);
  const hmInRangeCount =
    (hrvInRange ? 1 : 0) +
    (rhrInRange ? 1 : 0) +
    (respInRange ? 1 : 0) +
    (skinTempChecked && skinTempStatus.inRange ? 1 : 0);
  const hmAllInRange = hmCheckedCount > 0 && hmInRangeCount === hmCheckedCount;

  const breathsUnit = t('common.unitBreathsPerMin');

  return (
    <div className="space-y-6">
      {/* 1. 24h Continuous Heart Rate Waveform */}
      {selectedHrItem && (
        <section className="surface-card p-5">
          <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
            <div>
              <h2 className="section-label">{t('heart.intradayTitle')}</h2>
              <p
                className="mt-1"
                style={{
                  fontSize: 'var(--font-size-caption)',
                  color: 'var(--color-text-secondary)',
                }}
              >
                {t('heart.intradayDesc')}
              </p>
            </div>

            <div className="wh-date-switcher">
              <button
                type="button"
                aria-label={t('common.prevDay')}
                disabled={selectedHrChronoIdx <= 0}
                onClick={() => {
                  const prev = chronologicalDays[selectedHrChronoIdx - 1];
                  if (prev) setSelectedHrDay(prev.day);
                }}
                className="rounded-full p-1.5 transition-opacity disabled:opacity-30"
                style={{ color: 'var(--color-text-secondary)' }}
              >
                <ChevronLeft size={15} strokeWidth={1.75} />
              </button>
              <select
                aria-label={t('heart.intradaySelectAria')}
                value={selectedHrDay ?? ''}
                onChange={(ev) => setSelectedHrDay(ev.target.value)}
                className="wh-date-switcher-label cursor-pointer bg-transparent focus:outline-none"
              >
                {descendingDays.map((d) => (
                  <option
                    key={d.day}
                    value={d.day}
                    style={{
                      backgroundColor: 'var(--color-bg-surface-elevated)',
                      color: 'var(--color-text-primary)',
                    }}
                  >
                    {formatDateMedium(d.day, intlLocale).toUpperCase()}
                  </option>
                ))}
              </select>
              <button
                type="button"
                aria-label={t('common.nextDay')}
                disabled={
                  selectedHrChronoIdx < 0 ||
                  selectedHrChronoIdx >= chronologicalDays.length - 1
                }
                onClick={() => {
                  const next = chronologicalDays[selectedHrChronoIdx + 1];
                  if (next) setSelectedHrDay(next.day);
                }}
                className="rounded-full p-1.5 transition-opacity disabled:opacity-30"
                style={{ color: 'var(--color-text-secondary)' }}
              >
                <ChevronRight size={15} strokeWidth={1.75} />
              </button>
            </div>
          </div>

          <IntradayHrChart
            data={intraday}
            loading={intradayLoading}
            error={intradayError}
            sleepSessions={[
              ...selectedHrItem.sleep_sessions,
              ...(selectedHrDay
                ? (dayByIso.get(shiftIsoDay(selectedHrDay, 1))?.sleep_sessions ?? [])
                : []),
            ]}
            workouts={selectedHrItem.workouts}
            height={240}
          />
        </section>
      )}

      {/* 2. Health Monitor Biometric Grid */}
      <section className="space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <h2 className="section-label">{t('today.healthMonitor')}</h2>
            <MetricInfoPopover metricId="baselines_calibrating" onOpenGuide={onOpenGuide} />
          </div>
          {hmCheckedCount > 0 ? (
            <span className={hmAllInRange ? 'wh-pill-in-range' : 'wh-pill-caution'}>
              {hmAllInRange && <Check size={11} strokeWidth={2.5} />}
              {t('today.metricsInRange', { inRange: hmInRangeCount, checked: hmCheckedCount })}
            </span>
          ) : (
            <span className="wh-pill-neutral">{t('heart.baselineCalibrating')}</span>
          )}
        </div>

        {/* Primary Biometrics: HRV + RHR */}
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          {/* HRV */}
          <div className="surface-card p-5">
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-center gap-1.5">
                <HeartPulse size={15} strokeWidth={1.75} style={{ color: 'var(--color-pillar-hrv)' }} />
                <span className="section-label">HRV (RMSSD)</span>
                <MetricInfoPopover metricId="hrv" onOpenGuide={onOpenGuide} />
              </div>
              {hrvChecked ? (
                <span className={hrvInRange ? 'wh-pill-in-range' : 'wh-pill-caution'}>
                  {hrvInRange && <Check size={11} strokeWidth={2.5} />}
                  {hrvInRange ? t('common.inRange') : t('common.outOfBand')}
                </span>
              ) : (
                <span className="wh-pill-neutral">{t('common.calibrating')}</span>
              )}
            </div>

            <div className="mt-3 flex flex-wrap items-baseline justify-between gap-2">
              <div className="text-kpi" style={{ color: 'var(--color-text-primary)' }}>
                {isFiniteNumber(latest.avg_hrv) ? formatNumber(latest.avg_hrv, 0, intlLocale) : '--'}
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
              <span
                className="tabular-nums"
                style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-secondary)' }}
              >
                {hrvDeltaMs !== null
                  ? t('today.vsNorm', { delta: formatSignedDelta(hrvDeltaMs, 'ms', 0, intlLocale) })
                  : hasHrvBand
                    ? t('heart.compareEwmaMad')
                    : t('heart.bandAfter4Nights')}
              </span>
            </div>

            <div className="mt-3">
              <MetricTrendChart
                points={hrvPoints}
                unit="ms"
                decimals={0}
                accent="hrv"
                yMin={0}
                minSpan={16}
                height={200}
                onSelectDay={openByDay}
              />
            </div>
          </div>

          {/* RHR */}
          <div className="surface-card p-5">
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-center gap-1.5">
                <Activity size={15} strokeWidth={1.75} style={{ color: 'var(--color-accent-recovery-blue)' }} />
                <span className="section-label">{t('heart.rhrTitle')}</span>
                <MetricInfoPopover metricId="rhr" onOpenGuide={onOpenGuide} />
              </div>
              {rhrChecked ? (
                <span className={rhrInRange ? 'wh-pill-in-range' : 'wh-pill-caution'}>
                  {rhrInRange && <Check size={11} strokeWidth={2.5} />}
                  {rhrInRange ? t('common.inRange') : t('common.outOfBand')}
                </span>
              ) : (
                <span className="wh-pill-neutral">{t('common.calibrating')}</span>
              )}
            </div>

            <div className="mt-3 flex flex-wrap items-baseline justify-between gap-2">
              <div className="text-kpi" style={{ color: 'var(--color-text-primary)' }}>
                {isFiniteNumber(latest.resting_hr) ? formatNumber(latest.resting_hr, 0, intlLocale) : '--'}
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
              <span
                className="tabular-nums"
                style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-secondary)' }}
              >
                {rhrDelta !== null
                  ? t('today.vsNorm', { delta: formatSignedDelta(rhrDelta, 'bpm', 0, intlLocale) })
                  : hasRhrBand
                    ? t('heart.compareEwmaMad')
                    : t('heart.bandAfter4Nights')}
              </span>
            </div>

            <div className="mt-3">
              <MetricTrendChart
                points={rhrPoints}
                unit="bpm"
                decimals={0}
                accent="rhr"
                yMin={30}
                minSpan={10}
                height={200}
                onSelectDay={openByDay}
              />
            </div>
          </div>
        </div>

        {/* Secondary Biometrics: Respiratory Rate, Skin Temperature, Calories */}
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
          {/* Respiratory rate */}
          <div className="surface-card p-5">
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-center gap-1.5">
                <Wind size={15} strokeWidth={1.75} style={{ color: 'var(--color-accent-teal)' }} />
                <span className="section-label">{t('heart.respRateTitle')}</span>
                <MetricInfoPopover metricId="resp_rate" onOpenGuide={onOpenGuide} />
              </div>
            </div>

            <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
              <div className="text-kpi" style={{ color: 'var(--color-text-primary)' }}>
                {isFiniteNumber(respValue) ? formatNumber(respValue, 1, intlLocale) : '--'}
                <span
                  className="ml-1 font-normal"
                  style={{
                    fontFamily: 'var(--font-family-sans)',
                    fontSize: 'var(--font-size-caption)',
                    color: 'var(--color-text-tertiary)',
                  }}
                >
                  {breathsUnit}
                </span>
              </div>
              {respStatusTone === 'teal' ? (
                <span className="wh-pill-in-range">
                  <Check size={11} strokeWidth={2.5} />
                  {respStatusLabel}
                </span>
              ) : (
                <StatusPill label={respStatusLabel} tone={respStatusTone} />
              )}
            </div>
            <p
              className="mt-1.5"
              style={{
                fontSize: 'var(--font-size-label)',
                color: 'var(--color-text-tertiary)',
              }}
            >
              {respStatusNote}
            </p>

            <div className="mt-3">
              <MetricTrendChart
                points={respRatePoints}
                unit={breathsUnit}
                decimals={1}
                accent="hrv"
                minSpan={4}
                height={175}
                onSelectDay={openByDay}
              />
            </div>
          </div>

          {/* Skin temperature */}
          <div className="surface-card p-5">
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-center gap-1.5">
                <Thermometer size={15} strokeWidth={1.75} style={{ color: 'var(--color-pillar-sleep)' }} />
                <span className="section-label">{t('heart.skinTempTitle')}</span>
                <MetricInfoPopover metricId="skin_temp" onOpenGuide={onOpenGuide} />
              </div>
            </div>

            <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
              {skinTempStatus.tone === 'teal' ? (
                <span className="wh-pill-in-range">
                  <Check size={11} strokeWidth={2.5} />
                  {skinTempStatus.label}
                </span>
              ) : (
                <StatusPill label={skinTempStatus.label} tone={skinTempStatus.tone} />
              )}
              {skinTempStatus.detail && (
                <span
                  className="font-numeric"
                  style={{
                    fontSize: 'var(--font-size-caption)',
                    color: 'var(--color-text-secondary)',
                  }}
                >
                  {skinTempStatus.detail}
                </span>
              )}
            </div>
            <p
              className="mt-1.5"
              style={{
                fontSize: 'var(--font-size-label)',
                color: 'var(--color-text-tertiary)',
              }}
            >
              {skinTempStatus.subtext}
            </p>

            <div className="mt-3">
              <MetricTrendChart
                points={skinTempPoints}
                unit=""
                decimals={2}
                accent="rhr"
                minSpan={4}
                height={175}
                onSelectDay={openByDay}
              />
            </div>
          </div>

          {/* Calories */}
          <div className="surface-card p-5">
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-center gap-1.5">
                <Flame size={15} strokeWidth={1.75} style={{ color: 'var(--color-pillar-strain)' }} />
                <span className="section-label">{t('today.calories')}</span>
                <MetricInfoPopover metricId="calories" onOpenGuide={onOpenGuide} />
              </div>
              {latest.provisional && <StatusPill label={t('common.partial')} tone="neutral" />}
            </div>

            <div className="mt-3 flex flex-wrap items-baseline justify-between gap-2">
              <div className="text-kpi" style={{ color: 'var(--color-text-primary)' }}>
                {formatNumber(latest.calories_kcal, 0, intlLocale)}
                <span
                  className="ml-1 font-normal"
                  style={{
                    fontFamily: 'var(--font-family-sans)',
                    fontSize: 'var(--font-size-caption)',
                    color: 'var(--color-text-tertiary)',
                  }}
                >
                  kcal
                </span>
              </div>
            </div>

            <div className="mt-3 grid grid-cols-3 gap-2">
              <div className="surface-elevated px-2.5 py-2">
                <div
                  style={{
                    fontSize: '10px',
                    color: 'var(--color-text-tertiary)',
                    textTransform: 'uppercase',
                    letterSpacing: '0.06em',
                  }}
                >
                  {t('heart.caloriesBmrShort')}
                </div>
                <div
                  className="font-numeric mt-0.5 font-bold"
                  style={{
                    fontSize: 'var(--font-size-caption)',
                    color: 'var(--color-text-primary)',
                  }}
                >
                  {isFiniteNumber(caloriesBmr) ? formatNumber(caloriesBmr, 0, intlLocale) : '--'}
                </div>
              </div>
              <div className="surface-elevated px-2.5 py-2">
                <div
                  style={{
                    fontSize: '10px',
                    color: 'var(--color-text-tertiary)',
                    textTransform: 'uppercase',
                    letterSpacing: '0.06em',
                  }}
                >
                  {t('heart.caloriesDailyShort')}
                </div>
                <div
                  className="font-numeric mt-0.5 font-bold"
                  style={{
                    fontSize: 'var(--font-size-caption)',
                    color: 'var(--color-text-primary)',
                  }}
                >
                  {isFiniteNumber(caloriesActiveDaily)
                    ? formatNumber(caloriesActiveDaily, 0, intlLocale)
                    : '--'}
                </div>
              </div>
              <div className="surface-elevated px-2.5 py-2">
                <div
                  style={{
                    fontSize: '10px',
                    color: 'var(--color-text-tertiary)',
                    textTransform: 'uppercase',
                    letterSpacing: '0.06em',
                  }}
                >
                  {t('heart.caloriesWorkoutShort')}
                </div>
                <div
                  className="font-numeric mt-0.5 font-bold"
                  style={{
                    fontSize: 'var(--font-size-caption)',
                    color: 'var(--color-pillar-strain)',
                  }}
                >
                  {isFiniteNumber(caloriesWorkouts)
                    ? formatNumber(caloriesWorkouts, 0, intlLocale)
                    : '--'}
                </div>
              </div>
            </div>
            {latest.provisional && (
              <p
                className="mt-2"
                style={{
                  fontSize: 'var(--font-size-label)',
                  color: 'var(--color-text-tertiary)',
                }}
              >
                {t('heart.caloriesProvisional')}
              </p>
            )}

            <div className="mt-3">
              <MetricTrendChart
                points={caloriesPoints}
                unit="kcal"
                decimals={0}
                accent="strain"
                yMin={0}
                minSpan={200}
                height={150}
                onSelectDay={openByDay}
              />
            </div>
          </div>
        </div>
      </section>

      {/* 3. Recovery & Strain Trends */}
      <section className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <div className="surface-card p-5">
          <div className="mb-3 flex items-start justify-between gap-2">
            <div>
              <div className="flex items-center gap-1.5">
                <h2 className="section-label">{t('heart.recoveryTrendTitle')}</h2>
                <MetricInfoPopover metricId="recovery" onOpenGuide={onOpenGuide} />
              </div>
              <p
                className="mt-1"
                style={{
                  fontSize: 'var(--font-size-caption)',
                  color: 'var(--color-text-secondary)',
                }}
              >
                {t('heart.recoveryTrendDesc')}
              </p>
            </div>
            <div className="text-right">
              <div
                className="text-metric"
                style={{ color: getRecoveryCssVar(latest.recovery_band, isCalibrating) }}
              >
                {isCalibrating ? '--%' : formatPct(latest.recovery, 0, intlLocale)}
              </div>
              <div
                className="tabular-nums"
                style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
              >
                {isCalibrating ? calibrationText : t('heart.latest')}
              </div>
            </div>
          </div>

          {hasAnyRecovery ? (
            <MetricTrendChart
              points={recoveryPoints}
              unit="%"
              decimals={0}
              accent="recovery"
              chartType="bar"
              yMin={0}
              yMax={100}
              referenceLines={[{ value: 34 }, { value: 67 }]}
              onSelectDay={openByDay}
            />
          ) : (
            <div
              className="flex h-[220px] flex-col items-center justify-center rounded-xl border border-dashed px-6 text-center"
              style={{
                borderColor: 'var(--color-border-strong)',
                backgroundColor: 'var(--color-recovery-calibrating-bg)',
              }}
            >
              <StatusPill label={calibrationText || t('common.calibrating')} tone="calibrating" />
              <p
                className="mt-3 max-w-xs"
                style={{
                  fontSize: 'var(--font-size-caption)',
                  color: 'var(--color-text-secondary)',
                }}
              >
                {t('heart.recoveryCalibHint')}
              </p>
            </div>
          )}
        </div>

        <div className="surface-card p-5">
          <div className="mb-3 flex items-start justify-between gap-2">
            <div>
              <div className="flex items-center gap-1.5">
                <h2 className="section-label">{t('heart.strainTrendTitle')}</h2>
                <MetricInfoPopover metricId="strain" onOpenGuide={onOpenGuide} />
              </div>
              <p
                className="mt-1"
                style={{
                  fontSize: 'var(--font-size-caption)',
                  color: 'var(--color-text-secondary)',
                }}
              >
                {t('heart.strainTrendDesc', { days: timeframe })}
              </p>
            </div>
            <div className="text-right">
              <div className="text-metric" style={{ color: 'var(--color-pillar-strain)' }}>
                {formatNumber(avgStrain, 1, intlLocale)}
              </div>
              <div
                className="tabular-nums"
                style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
              >
                {t('heart.avgHybrid', { value: formatNumber(avgHybrid, 0, intlLocale) })}
              </div>
            </div>
          </div>
          <MetricTrendChart
            points={strainPoints}
            unit=""
            decimals={1}
            accent="strain"
            chartType="bar"
            yMin={0}
            yMax={21}
            onSelectDay={openByDay}
          />
        </div>
      </section>

      {/* 4. Validated Cardiometabolic Signals: HRR 1'/2' & Time >= 85% HRmax */}
      <section className="space-y-4">
        <div className="flex items-center gap-2">
          <h2 className="section-label">{t('heart.cardiometabolicTitle')}</h2>
        </div>

        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          {/* HRR 1' / 2' */}
          <div className="surface-card p-5">
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div>
                <div className="flex items-center gap-1.5">
                  <Activity size={15} strokeWidth={1.75} style={{ color: 'var(--color-accent-teal)' }} />
                  <h3 className="section-label">{t('heart.hrrTitle')}</h3>
                  <MetricInfoPopover metricId="hrr" onOpenGuide={onOpenGuide} />
                </div>
                <p
                  className="mt-1"
                  style={{
                    fontSize: 'var(--font-size-caption)',
                    color: 'var(--color-text-secondary)',
                  }}
                >
                  {t('heart.hrrDesc')}
                </p>
              </div>
            </div>

            {hrrWorkouts.length > 0 ? (
              <div className="mt-4 space-y-3">
                <div className="flex flex-wrap gap-1.5">
                  {(
                    [
                      { key: 'all', labelKey: 'heart.filterAll' },
                      { key: 'active', labelKey: 'heart.filterActive' },
                      { key: 'passive', labelKey: 'heart.filterPassive' },
                      { key: 'unknown', labelKey: 'heart.filterUnspecified' },
                    ] as const
                  ).map((opt) => {
                    const active = protocolFilter === opt.key;
                    return (
                      <button
                        key={opt.key}
                        type="button"
                        onClick={() => setProtocolFilter(opt.key)}
                        className="rounded-full border px-2.5 py-0.5 font-medium transition-colors"
                        style={{
                          fontSize: 'var(--font-size-label)',
                          backgroundColor: active
                            ? 'var(--color-bg-surface-subtle)'
                            : 'var(--color-bg-surface-elevated)',
                          borderColor: active
                            ? 'var(--color-border-strong)'
                            : 'var(--color-border-subtle)',
                          color: active
                            ? 'var(--color-text-primary)'
                            : 'var(--color-text-secondary)',
                        }}
                      >
                        {t(opt.labelKey)}
                      </button>
                    );
                  })}
                </div>

                {filteredHrrWorkouts.length > 0 ? (
                  <div className="divide-y" style={{ borderColor: 'var(--color-border-subtle)' }}>
                    {filteredHrrWorkouts.slice(0, 6).map((wk) => {
                      const wkDay = toIsoDay(new Date(wk.start_ts));
                      return (
                        <div
                          key={wk.workout_id}
                          className="flex items-center justify-between gap-3 py-2.5"
                        >
                          <div className="min-w-0">
                            <div
                              className="truncate font-semibold uppercase"
                              style={{
                                fontSize: 'var(--font-size-caption)',
                                letterSpacing: '0.05em',
                                color: 'var(--color-text-primary)',
                              }}
                            >
                              {getSportLabel(wk.category, locale)}
                            </div>
                            <div
                              className="tabular-nums"
                              style={{
                                fontSize: 'var(--font-size-caption)',
                                color: 'var(--color-text-tertiary)',
                              }}
                            >
                              {formatDateMedium(wkDay, intlLocale)} ·{' '}
                              {getRecoveryProtocolLabel(wk.recovery_protocol, locale)}
                            </div>
                          </div>

                          <div className="font-numeric flex shrink-0 items-center gap-4 text-right">
                            <div>
                              <div
                                className="font-bold"
                                style={{
                                  fontSize: 'var(--font-size-body)',
                                  color: 'var(--color-accent-teal)',
                                }}
                              >
                                {formatHrrDelta(wk.hrr_1min, '', intlLocale)}
                              </div>
                              <div style={{ fontSize: '10px', color: 'var(--color-text-tertiary)' }}>
                                HRR 1′ bpm
                              </div>
                            </div>
                            <div>
                              <div
                                className="font-bold"
                                style={{
                                  fontSize: 'var(--font-size-body)',
                                  color: 'var(--color-text-primary)',
                                }}
                              >
                                {formatHrrDelta(wk.hrr_2min, '', intlLocale)}
                              </div>
                              <div style={{ fontSize: '10px', color: 'var(--color-text-tertiary)' }}>
                                HRR 2′ bpm
                              </div>
                            </div>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                ) : (
                  <p
                    className="py-4"
                    style={{
                      fontSize: 'var(--font-size-caption)',
                      color: 'var(--color-text-secondary)',
                    }}
                  >
                    {t('heart.hrrNoMatch')}
                  </p>
                )}
              </div>
            ) : (
              <div
                className="mt-4 rounded-xl border border-dashed px-4 py-6 text-center"
                style={{
                  borderColor: 'var(--color-border-default)',
                  fontSize: 'var(--font-size-caption)',
                  color: 'var(--color-text-secondary)',
                }}
              >
                {t('heart.hrrEmpty', { days: timeframe })}
              </div>
            )}
          </div>

          {/* Time >= 85% HRmax */}
          <div className="surface-card p-5">
            <div className="flex items-start justify-between gap-2">
              <div>
                <div className="flex items-center gap-1.5">
                  <Flame size={15} strokeWidth={1.75} style={{ color: 'var(--color-zone-z4)' }} />
                  <h3 className="section-label">{t('workouts.timeAbove85')}</h3>
                  <MetricInfoPopover metricId="time_above_85" onOpenGuide={onOpenGuide} align="right" />
                </div>
                <p
                  className="mt-1"
                  style={{
                    fontSize: 'var(--font-size-caption)',
                    color: 'var(--color-text-secondary)',
                  }}
                >
                  {t('heart.above85Desc', { days: timeframe })}
                </p>
              </div>
              <div className="text-right">
                <div className="text-metric" style={{ color: 'var(--color-text-primary)' }}>
                  {workouts.length === 0
                    ? '--'
                    : totalAbove85Sec > 0
                      ? formatDurationSec(totalAbove85Sec)
                      : '0 min'}
                </div>
                <div style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}>
                  {t('heart.totalWindow', { days: timeframe })}
                </div>
              </div>
            </div>

            {highIntensityWorkouts.length > 0 ? (
              <div className="mt-4 space-y-3">
                {highIntensityWorkouts.slice(0, 6).map((wk) => {
                  const sec = wk.time_above_85_hrmax_s ?? 0;
                  const ratio = totalAbove85Sec > 0 ? Math.min(100, (sec / totalAbove85Sec) * 100) : 0;
                  const wkDay = toIsoDay(new Date(wk.start_ts));
                  return (
                    <div key={wk.workout_id} className="space-y-1.5">
                      <div className="flex items-baseline justify-between gap-2">
                        <span
                          className="truncate font-semibold uppercase"
                          style={{
                            fontSize: 'var(--font-size-label)',
                            letterSpacing: '0.05em',
                            color: 'var(--color-text-primary)',
                          }}
                        >
                          {getSportLabel(wk.category, locale)} ·{' '}
                          <span
                            className="font-normal normal-case tracking-normal"
                            style={{ color: 'var(--color-text-tertiary)' }}
                          >
                            {formatDateMedium(wkDay, intlLocale)}
                          </span>
                        </span>
                        <span
                          className="font-numeric shrink-0 font-bold"
                          style={{
                            fontSize: 'var(--font-size-caption)',
                            color: 'var(--color-text-primary)',
                          }}
                        >
                          {formatDurationSec(sec)}
                        </span>
                      </div>
                      <div
                        className="h-1.5 w-full overflow-hidden rounded-full"
                        style={{ backgroundColor: 'var(--ring-track-color)' }}
                      >
                        <div
                          className="h-full rounded-full"
                          style={{
                            width: `${Math.max(4, ratio)}%`,
                            backgroundColor: 'var(--color-zone-z4)',
                          }}
                        />
                      </div>
                    </div>
                  );
                })}
              </div>
            ) : (
              <div
                className="mt-4 rounded-xl border border-dashed px-4 py-6 text-center"
                style={{
                  borderColor: 'var(--color-border-default)',
                  fontSize: 'var(--font-size-caption)',
                  color: 'var(--color-text-secondary)',
                }}
              >
                {t('heart.above85Empty', { days: timeframe })}
              </div>
            )}
          </div>
        </div>
      </section>

      <HowToReadAccordion
        metricIds={[
          'hrv',
          'rhr',
          'baselines_calibrating',
          'hrr',
          'time_above_85',
          'resp_rate',
          'skin_temp',
          'calories',
        ]}
        title={t('heart.howToReadHeart')}
      />
    </div>
  );
}
