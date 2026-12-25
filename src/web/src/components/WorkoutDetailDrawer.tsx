import { Flame, Pencil, Trash2, X } from 'lucide-react';
import { useEffect, useState } from 'react';
import { ApiError, api } from '../api/client';
import type { DailyWorkoutSummaryResponse, WorkoutSeriesResponse } from '../api/types';
import { WorkoutHrChart } from '../charts/WorkoutHrChart';
import {
  formatDateFull,
  formatDurationSec,
  formatHrrDelta,
  formatNumber,
  formatPct,
  formatTime24,
  getRecoveryProtocolLabel,
  isFiniteNumber,
  toIsoDay,
} from '../lib/format';
import type { MetricGlossaryId } from '../lib/glossary';
import { useI18n, type TranslationKey } from '../lib/i18n';
import { getSportLabel } from '../lib/sports';
import { HowToReadAccordion } from './HowToReadAccordion';
import { MetricInfoPopover } from './MetricInfoPopover';

interface WorkoutDetailDrawerProps {
  workout: DailyWorkoutSummaryResponse | null;
  deviceId: string;
  onClose: () => void;
  onEdit: (workout: DailyWorkoutSummaryResponse) => void;
  onDeleted: (workoutId: string) => void;
  onOpenGuide: (metricId: MetricGlossaryId) => void;
}

const ZONE_DETAILS: ReadonlyArray<{
  key: string;
  label: string;
  range: string;
  descKey: TranslationKey;
  color: string;
}> = [
  { key: '1', label: 'Z1', range: '50–60%', descKey: 'workouts.zone1Desc', color: 'var(--color-zone-z1)' },
  { key: '2', label: 'Z2', range: '60–70%', descKey: 'workouts.zone2Desc', color: 'var(--color-zone-z2)' },
  { key: '3', label: 'Z3', range: '70–80%', descKey: 'workouts.zone3Desc', color: 'var(--color-zone-z3)' },
  { key: '4', label: 'Z4', range: '80–90%', descKey: 'workouts.zone4Desc', color: 'var(--color-zone-z4)' },
  { key: '5', label: 'Z5', range: '90–100%', descKey: 'workouts.zone5Desc', color: 'var(--color-zone-z5)' },
];

const DETAIL_GUIDE_IDS: MetricGlossaryId[] = [
  'strain',
  'trimp',
  'hybrid_load',
  'srpe',
  'hrr',
  'time_above_85',
  'calories',
];

export function WorkoutDetailDrawer({
  workout,
  deviceId,
  onClose,
  onEdit,
  onDeleted,
  onOpenGuide,
}: WorkoutDetailDrawerProps) {
  const { locale, intlLocale, t } = useI18n();
  const [series, setSeries] = useState<WorkoutSeriesResponse | null>(null);
  const [loadingSeries, setLoadingSeries] = useState(false);
  const [seriesError, setSeriesError] = useState<string | null>(null);

  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);

  const workoutId = workout?.workout_id ?? null;

  useEffect(() => {
    setConfirmingDelete(false);
    setDeleteError(null);
    setDeleting(false);
  }, [workoutId]);

  useEffect(() => {
    if (!workoutId) return;
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === 'Escape' && !deleting) onClose();
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [workoutId, deleting, onClose]);

  useEffect(() => {
    if (!workoutId || !deviceId) {
      setSeries(null);
      setSeriesError(null);
      return;
    }

    const controller = new AbortController();
    setLoadingSeries(true);
    setSeriesError(null);
    setSeries(null);

    api
      .getWorkoutSeries(workoutId, deviceId, 180, controller.signal)
      .then((res) => {
        if (!controller.signal.aborted) {
          setSeries(res);
        }
      })
      .catch((err) => {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        if (err instanceof ApiError && err.status === 401) return;
        if (!controller.signal.aborted) {
          setSeriesError(
            err instanceof ApiError ? err.detail : t('workouts.seriesLoadError'),
          );
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoadingSeries(false);
      });

    return () => controller.abort();
  }, [workoutId, deviceId, t]);

  if (!workout) return null;

  const activeWorkout = series?.workout ?? workout;
  const startDate = new Date(activeWorkout.start_ts);
  const endDate = new Date(activeWorkout.end_ts);
  const durationSec = Math.max(
    0,
    Math.round((endDate.getTime() - startDate.getTime()) / 1000),
  );
  const localDayIso = Number.isNaN(startDate.getTime()) ? null : toIsoDay(startDate);
  const totalZonePct = ZONE_DETAILS.reduce(
    (sum, z) => sum + (activeWorkout.zone_time_pct[z.key] ?? 0),
    0,
  );
  const workoutCaloriesKcal = isFiniteNumber(activeWorkout.calories_kcal)
    ? activeWorkout.calories_kcal
    : isFiniteNumber(series?.calories_kcal)
      ? series.calories_kcal
      : null;

  const handleConfirmDelete = async () => {
    setDeleting(true);
    setDeleteError(null);
    try {
      await api.deleteManualWorkout(activeWorkout.workout_id);
      onDeleted(activeWorkout.workout_id);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) return;
      setDeleteError(
        err instanceof ApiError ? err.detail : t('workouts.deleteError'),
      );
      setDeleting(false);
    }
  };

  const sportLabel = getSportLabel(activeWorkout.category, locale);

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end"
      role="dialog"
      aria-modal="true"
      aria-label={t('workouts.detailAria', { sport: sportLabel })}
    >
      <div
        className="fixed inset-0 transition-opacity"
        style={{ backgroundColor: 'var(--color-bg-canvas)', opacity: 0.72 }}
        onClick={() => {
          if (!deleting) onClose();
        }}
      />

      <aside
        className="relative z-10 flex h-full w-full flex-col border-l"
        style={{
          maxWidth: 'var(--layout-drawer-width)',
          backgroundColor: 'var(--color-bg-surface-elevated)',
          borderColor: 'var(--color-border-strong)',
        }}
      >
        {/* Header */}
        <div
          className="flex items-start justify-between gap-3 border-b px-6 py-5"
          style={{ borderColor: 'var(--color-border-subtle)' }}
        >
          <div className="min-w-0">
            <div className="section-label">{t('workouts.detailTitle')}</div>
            <h2
              className="mt-1 truncate font-bold uppercase"
              style={{
                fontSize: 'var(--font-size-title)',
                letterSpacing: '0.04em',
                color: 'var(--color-text-primary)',
              }}
            >
              {sportLabel}
            </h2>
            <div
              className="font-numeric mt-1"
              style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-secondary)' }}
            >
              {localDayIso ? formatDateFull(localDayIso, intlLocale) : '--'}
            </div>
            <div
              className="font-numeric mt-0.5"
              style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-tertiary)' }}
            >
              {formatTime24(activeWorkout.start_ts, intlLocale)} – {formatTime24(activeWorkout.end_ts, intlLocale)} ·{' '}
              {formatDurationSec(durationSec)}
            </div>
          </div>

          <div className="flex shrink-0 items-center gap-1.5">
            <button
              type="button"
              onClick={() => onEdit(activeWorkout)}
              disabled={deleting}
              aria-label={t('workouts.editAria')}
              title={t('common.edit')}
              className="flex h-8 cursor-pointer items-center gap-1.5 rounded-lg border px-2.5 text-xs font-medium transition-colors"
              style={{
                backgroundColor: 'var(--color-bg-surface)',
                borderColor: 'var(--color-border-default)',
                color: 'var(--color-text-primary)',
              }}
            >
              <Pencil size={13} />
              <span>{t('common.edit')}</span>
            </button>
            <button
              type="button"
              onClick={() => {
                setConfirmingDelete((prev) => !prev);
                setDeleteError(null);
              }}
              disabled={deleting}
              aria-label={t('workouts.deleteAria')}
              title={t('common.delete')}
              className="flex h-8 w-8 cursor-pointer items-center justify-center rounded-lg border transition-colors"
              style={{
                backgroundColor: confirmingDelete
                  ? 'var(--color-recovery-low-bg)'
                  : 'var(--color-bg-surface)',
                borderColor: confirmingDelete
                  ? 'var(--color-recovery-low)'
                  : 'var(--color-border-default)',
                color: confirmingDelete
                  ? 'var(--color-recovery-low)'
                  : 'var(--color-text-secondary)',
              }}
            >
              <Trash2 size={14} />
            </button>
            <button
              type="button"
              onClick={onClose}
              disabled={deleting}
              aria-label={t('workouts.closeDetailAria')}
              className="flex h-8 w-8 cursor-pointer items-center justify-center rounded-lg border transition-colors"
              style={{
                backgroundColor: 'var(--color-bg-surface)',
                borderColor: 'var(--color-border-default)',
                color: 'var(--color-text-secondary)',
              }}
            >
              <X size={16} />
            </button>
          </div>
        </div>

        {/* Scrollable Body */}
        <div className="flex-1 space-y-6 overflow-y-auto px-6 py-5">
          {/* Inline delete confirmation strip */}
          {confirmingDelete && (
            <div
              role="alert"
              className="space-y-3 rounded-xl border p-4"
              style={{
                backgroundColor: 'var(--color-recovery-low-bg)',
                borderColor: 'var(--color-recovery-low)',
              }}
            >
              <p
                className="font-medium"
                style={{
                  fontSize: 'var(--font-size-caption)',
                  color: 'var(--color-text-primary)',
                }}
              >
                {t('workouts.deleteConfirmText')}
              </p>
              {deleteError && (
                <p
                  style={{
                    fontSize: 'var(--font-size-caption)',
                    color: 'var(--color-recovery-low)',
                  }}
                >
                  {deleteError}
                </p>
              )}
              <div className="flex items-center justify-end gap-2">
                <button
                  type="button"
                  onClick={() => {
                    setConfirmingDelete(false);
                    setDeleteError(null);
                  }}
                  disabled={deleting}
                  className="btn-secondary px-3 py-1.5 text-xs"
                >
                  {t('common.cancel')}
                </button>
                <button
                  type="button"
                  onClick={handleConfirmDelete}
                  disabled={deleting}
                  className="rounded-lg px-3.5 py-1.5 text-xs font-semibold transition-opacity hover:opacity-90 disabled:opacity-50"
                  style={{
                    backgroundColor: 'var(--color-recovery-low)',
                    color: 'var(--color-text-primary)',
                  }}
                >
                  {deleting ? t('workouts.deleting') : t('workouts.confirmDelete')}
                </button>
              </div>
            </div>
          )}

          {/* 1 Hz Heart Rate & +180s Recovery Chart */}
          <section className="space-y-3">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-1.5">
                <h3 className="section-label">{t('workouts.hrCurveTitle')}</h3>
                <MetricInfoPopover metricId="hrr" onOpenGuide={onOpenGuide} />
              </div>
              <span
                style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
              >
                {t('workouts.protocolLabel', {
                  label: getRecoveryProtocolLabel(activeWorkout.recovery_protocol, locale),
                })}
              </span>
            </div>

            <div className="surface-card p-4">
              {loadingSeries ? (
                <div
                  className="h-[220px] animate-pulse rounded-lg"
                  style={{ backgroundColor: 'var(--color-bg-surface-elevated)' }}
                />
              ) : seriesError ? (
                <div
                  className="py-8 text-center"
                  style={{
                    fontSize: 'var(--font-size-caption)',
                    color: 'var(--color-text-secondary)',
                  }}
                >
                  {seriesError}
                </div>
              ) : (
                <WorkoutHrChart
                  samples={series?.samples ?? []}
                  workoutDurationS={durationSec}
                  postWindowS={series?.post_window_s ?? 180}
                  hrr1Min={activeWorkout.hrr_1min}
                  hrr2Min={activeWorkout.hrr_2min}
                />
              )}

              {/* Compact HR / HRR summary row */}
              <div
                className="mt-3 grid grid-cols-4 gap-2 border-t pt-3"
                style={{ borderColor: 'var(--color-border-subtle)' }}
              >
                <div>
                  <div
                    className="section-label"
                    style={{ fontSize: '10px', color: 'var(--color-text-tertiary)' }}
                  >
                    {t('workouts.avgHr')}
                  </div>
                  <div
                    className="font-numeric mt-0.5 font-bold"
                    style={{ fontSize: 'var(--font-size-body)', color: 'var(--color-text-primary)' }}
                  >
                    {isFiniteNumber(activeWorkout.avg_hr)
                      ? `${formatNumber(activeWorkout.avg_hr, 0, intlLocale)} bpm`
                      : '--'}
                  </div>
                </div>
                <div>
                  <div
                    className="section-label"
                    style={{ fontSize: '10px', color: 'var(--color-text-tertiary)' }}
                  >
                    {t('workouts.peakHr')}
                  </div>
                  <div
                    className="font-numeric mt-0.5 font-bold"
                    style={{ fontSize: 'var(--font-size-body)', color: 'var(--color-text-primary)' }}
                  >
                    {isFiniteNumber(activeWorkout.peak_hr)
                      ? `${formatNumber(activeWorkout.peak_hr, 0, intlLocale)} bpm`
                      : '--'}
                  </div>
                </div>
                <div>
                  <div
                    className="section-label"
                    style={{ fontSize: '10px', color: 'var(--color-text-tertiary)' }}
                  >
                    HRR 1′
                  </div>
                  <div
                    className="font-numeric mt-0.5 font-bold"
                    style={{ fontSize: 'var(--font-size-body)', color: 'var(--color-accent-teal)' }}
                  >
                    {formatHrrDelta(activeWorkout.hrr_1min, 'bpm', intlLocale)}
                  </div>
                </div>
                <div>
                  <div
                    className="section-label"
                    style={{ fontSize: '10px', color: 'var(--color-text-tertiary)' }}
                  >
                    HRR 2′
                  </div>
                  <div
                    className="font-numeric mt-0.5 font-bold"
                    style={{ fontSize: 'var(--font-size-body)', color: 'var(--color-text-primary)' }}
                  >
                    {formatHrrDelta(activeWorkout.hrr_2min, 'bpm', intlLocale)}
                  </div>
                </div>
              </div>
            </div>
          </section>

          {/* Load metrics grid */}
          <section className="space-y-3">
            <h3 className="section-label">{t('workouts.loadAndIntensity')}</h3>
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
              <div className="surface-card p-3.5">
                <div className="flex items-center justify-between gap-1">
                  <span className="section-label">Strain</span>
                  <MetricInfoPopover metricId="strain" onOpenGuide={onOpenGuide} />
                </div>
                <div
                  className="text-metric mt-1.5"
                  style={{ color: 'var(--color-pillar-strain)' }}
                >
                  {formatNumber(activeWorkout.strain, 1, intlLocale)}
                </div>
                <div style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}>
                  {t('workouts.on021Scale')}
                </div>
              </div>

              <div className="surface-card p-3.5">
                <div className="flex items-center justify-between gap-1">
                  <span className="section-label">{t('workouts.hybridLoad')}</span>
                  <MetricInfoPopover metricId="hybrid_load" onOpenGuide={onOpenGuide} />
                </div>
                <div
                  className="text-metric mt-1.5"
                  style={{ color: 'var(--color-text-primary)' }}
                >
                  {formatNumber(activeWorkout.hybrid_load, 0, intlLocale)}
                </div>
                <div style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}>
                  {t('workouts.auCardioSrpe')}
                </div>
              </div>

              <div className="surface-card p-3.5">
                <div className="flex items-center justify-between gap-1">
                  <span className="section-label">TRIMP</span>
                  <MetricInfoPopover metricId="trimp" onOpenGuide={onOpenGuide} align="right" />
                </div>
                <div
                  className="text-metric mt-1.5"
                  style={{ color: 'var(--color-text-primary)' }}
                >
                  {formatNumber(activeWorkout.trimp, 0, intlLocale)}
                </div>
                <div style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}>
                  {t('workouts.edwardsPoints')}
                </div>
              </div>

              <div className="surface-card p-3.5">
                <div className="flex items-center justify-between gap-1">
                  <span className="section-label">sRPE</span>
                  <MetricInfoPopover metricId="srpe" onOpenGuide={onOpenGuide} />
                </div>
                <div
                  className="text-metric mt-1.5"
                  style={{ color: 'var(--color-text-primary)' }}
                >
                  {isFiniteNumber(activeWorkout.srpe) ? `${activeWorkout.srpe}/10` : '--'}
                </div>
                <div
                  className="font-numeric"
                  style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
                >
                  {isFiniteNumber(activeWorkout.srpe_load)
                    ? `${formatNumber(activeWorkout.srpe_load, 0, intlLocale)} AU`
                    : t('workouts.notEntered')}
                </div>
              </div>

              <div className="surface-card p-3.5 sm:col-span-2">
                <div className="flex items-center justify-between gap-1">
                  <span className="section-label">{t('workouts.timeAbove85')}</span>
                  <MetricInfoPopover metricId="time_above_85" onOpenGuide={onOpenGuide} align="right" />
                </div>
                <div className="mt-1.5 flex items-baseline justify-between gap-2">
                  <span
                    className="text-metric"
                    style={{ color: 'var(--color-text-primary)' }}
                  >
                    {isFiniteNumber(activeWorkout.time_above_85_hrmax_s)
                      ? activeWorkout.time_above_85_hrmax_s > 0
                        ? formatDurationSec(activeWorkout.time_above_85_hrmax_s)
                        : '0 min'
                      : '--'}
                  </span>
                  {isFiniteNumber(activeWorkout.hrmax_used) && (
                    <span
                      className="font-numeric"
                      style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
                    >
                      {t('workouts.hrmaxRef', { value: formatNumber(activeWorkout.hrmax_used, 0, intlLocale) })}
                    </span>
                  )}
                </div>
              </div>
            </div>
          </section>

          {/* Heart rate zones Z1-Z5 horizontal rounded bars */}
          <section className="space-y-3">
            <h3 className="section-label">{t('workouts.hrZonesTitle')}</h3>
            <div className="surface-card space-y-3.5 p-4">
              {totalZonePct > 0 ? (
                ZONE_DETAILS.map((z) => {
                  const pct = Math.max(0, Math.min(100, activeWorkout.zone_time_pct[z.key] ?? 0));
                  const estSec = Math.round((durationSec * pct) / 100);
                  return (
                    <div key={z.key} className="space-y-1.5">
                      <div className="flex items-baseline justify-between gap-3">
                        <div className="flex min-w-0 items-center gap-2">
                          <span
                            className="h-2 w-2 shrink-0 rounded-full"
                            style={{ backgroundColor: z.color }}
                          />
                          <span
                            className="font-numeric font-bold"
                            style={{ fontSize: 'var(--font-size-caption)', color: z.color }}
                          >
                            {z.label}
                          </span>
                          <span
                            className="truncate"
                            style={{
                              fontSize: 'var(--font-size-label)',
                              color: 'var(--color-text-secondary)',
                            }}
                          >
                            {z.range} · {t(z.descKey)}
                          </span>
                        </div>
                        <div className="font-numeric flex shrink-0 items-baseline gap-2">
                          <span
                            className="font-bold"
                            style={{
                              fontSize: 'var(--font-size-body)',
                              color: 'var(--color-text-primary)',
                            }}
                          >
                            {pct > 0 ? formatDurationSec(estSec) : '0m'}
                          </span>
                          <span
                            style={{
                              fontSize: 'var(--font-size-caption)',
                              color: 'var(--color-text-tertiary)',
                            }}
                          >
                            {formatPct(pct, 0, intlLocale)}
                          </span>
                        </div>
                      </div>
                      <div
                        className="h-2 w-full overflow-hidden rounded-full"
                        style={{ backgroundColor: 'var(--ring-track-color)' }}
                      >
                        <div
                          className="h-full rounded-full transition-all duration-300"
                          style={{
                            width: `${pct > 0 ? Math.max(2, pct) : 0}%`,
                            backgroundColor: z.color,
                          }}
                        />
                      </div>
                    </div>
                  );
                })
              ) : (
                <p
                  style={{
                    fontSize: 'var(--font-size-caption)',
                    color: 'var(--color-text-secondary)',
                  }}
                >
                  {t('workouts.zonesUnavailable')}
                </p>
              )}
            </div>
          </section>

          {/* Tags & Notes */}
          {(activeWorkout.tags.length > 0 || activeWorkout.notes) && (
            <section className="space-y-3">
              <h3 className="section-label">{t('workouts.tagsAndNotes')}</h3>
              <div className="surface-card space-y-3 p-4">
                {activeWorkout.tags.length > 0 && (
                  <div className="flex flex-wrap gap-1.5">
                    {activeWorkout.tags.map((tag) => (
                      <span
                        key={tag}
                        className="rounded-full border px-2.5 py-0.5"
                        style={{
                          fontSize: 'var(--font-size-label)',
                          backgroundColor: 'var(--color-bg-surface-elevated)',
                          borderColor: 'var(--color-border-subtle)',
                          color: 'var(--color-text-secondary)',
                        }}
                      >
                        #{tag}
                      </span>
                    ))}
                  </div>
                )}
                {activeWorkout.notes && (
                  <p
                    className="whitespace-pre-wrap"
                    style={{
                      fontSize: 'var(--font-size-body)',
                      color: 'var(--color-text-primary)',
                    }}
                  >
                    {activeWorkout.notes}
                  </p>
                )}
              </div>
            </section>
          )}

          {/* Estimated workout calories */}
          <section className="surface-card p-4">
            <div className="flex items-center justify-between gap-1">
              <span className="section-label">{t('workouts.estimatedCalories')}</span>
              <MetricInfoPopover metricId="calories" onOpenGuide={onOpenGuide} align="right" />
            </div>
            <div className="mt-1.5 flex items-baseline justify-between gap-2">
              <span
                className="text-metric flex items-center gap-2"
                style={{ color: 'var(--color-text-primary)' }}
              >
                <Flame size={16} style={{ color: 'var(--color-pillar-strain)' }} />
                {isFiniteNumber(workoutCaloriesKcal)
                  ? `${formatNumber(workoutCaloriesKcal, 0, intlLocale)} kcal`
                  : '--'}
              </span>
              <span
                style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
              >
                {t('workouts.sessionEstimate')}
              </span>
            </div>
          </section>

          <HowToReadAccordion metricIds={DETAIL_GUIDE_IDS} />
        </div>
      </aside>
    </div>
  );
}
