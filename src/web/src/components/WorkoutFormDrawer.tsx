import { Activity, AlertCircle, Check, Plus, X } from 'lucide-react';
import { useEffect, useMemo, useState, type FormEvent, type KeyboardEvent } from 'react';
import { ApiError, api } from '../api/client';
import type {
  DailyWorkoutSummaryResponse,
  ManualWorkoutRequest,
  ManualWorkoutResponse,
  RecoveryProtocol,
  WorkoutHrPreviewResponse,
} from '../api/types';
import {
  formatDurationSec,
  formatNumber,
  formatPct,
  getRecoveryProtocolLabel,
  isFiniteNumber,
  toIsoDay,
  toLocalAwareIso,
  toLocalTimeInputValue,
} from '../lib/format';
import { useI18n, type TranslationKey } from '../lib/i18n';
import { getCanonicalSports, getSportLabel } from '../lib/sports';
import { StatusPill } from './StatusPill';

interface WorkoutFormDrawerProps {
  open: boolean;
  deviceId: string;
  initialWorkout?: DailyWorkoutSummaryResponse | null;
  onClose: () => void;
  onSaved: (res: ManualWorkoutResponse, isEdit: boolean) => void;
}

const DURATION_PRESETS_MIN = [30, 45, 60, 75, 90] as const;
const SRPE_VALUES = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10] as const;
const QUICK_TAGS = ['hevy', 'upper', 'lower', 'match', 'zone2'] as const;

const RECOVERY_PROTOCOLS: ReadonlyArray<{
  value: RecoveryProtocol;
  hintKey: TranslationKey;
}> = [
  { value: 'unknown', hintKey: 'workouts.formProtocolUnknownHint' },
  { value: 'active', hintKey: 'workouts.formProtocolActiveHint' },
  { value: 'passive', hintKey: 'workouts.formProtocolPassiveHint' },
];

function parseLocalDateTime(isoDay: string, timeHHMM: string): Date | null {
  if (!isoDay || !timeHHMM) return null;
  const dParts = isoDay.split('-').map((p) => Number(p));
  const tParts = timeHHMM.split(':').map((p) => Number(p));
  const year = dParts[0];
  const month = dParts[1];
  const day = dParts[2];
  const hours = tParts[0];
  const mins = tParts[1];
  if (
    year === undefined ||
    month === undefined ||
    day === undefined ||
    hours === undefined ||
    mins === undefined ||
    !Number.isFinite(year) ||
    !Number.isFinite(month) ||
    !Number.isFinite(day) ||
    !Number.isFinite(hours) ||
    !Number.isFinite(mins)
  ) {
    return null;
  }
  const dt = new Date(year, month - 1, day, hours, mins, 0, 0);
  if (Number.isNaN(dt.getTime())) return null;
  return dt;
}

function normalizeProtocol(raw: string | null | undefined): RecoveryProtocol {
  if (raw === 'active' || raw === 'passive' || raw === 'unknown') return raw;
  return 'unknown';
}

function defaultStartEndDates(): { start: Date; end: Date } {
  const now = new Date();
  now.setSeconds(0, 0);
  const roundedMin = Math.floor(now.getMinutes() / 5) * 5;
  now.setMinutes(roundedMin);
  const start = new Date(now.getTime() - 60 * 60 * 1000);
  return { start, end: now };
}

export function WorkoutFormDrawer({
  open,
  deviceId,
  initialWorkout,
  onClose,
  onSaved,
}: WorkoutFormDrawerProps) {
  const { locale, intlLocale, t } = useI18n();
  const isEdit = Boolean(initialWorkout);

  const [category, setCategory] = useState<string>('padel');
  const [startDay, setStartDay] = useState<string>('');
  const [startTime, setStartTime] = useState<string>('');
  const [endDay, setEndDay] = useState<string>('');
  const [endTime, setEndTime] = useState<string>('');
  const [srpe, setSrpe] = useState<number | null>(null);
  const [recoveryProtocol, setRecoveryProtocol] = useState<RecoveryProtocol>('unknown');
  const [tags, setTags] = useState<string[]>([]);
  const [tagInput, setTagInput] = useState<string>('');
  const [notes, setNotes] = useState<string>('');

  const [preview, setPreview] = useState<WorkoutHrPreviewResponse | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);

  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setSubmitError(null);
    setPreview(null);
    setPreviewError(null);
    setTagInput('');

    if (initialWorkout) {
      const sDate = new Date(initialWorkout.start_ts);
      const eDate = new Date(initialWorkout.end_ts);
      const fallback = defaultStartEndDates();
      const validS = Number.isNaN(sDate.getTime()) ? fallback.start : sDate;
      const validE = Number.isNaN(eDate.getTime()) ? fallback.end : eDate;
      setCategory(initialWorkout.category || 'other');
      setStartDay(toIsoDay(validS));
      setStartTime(toLocalTimeInputValue(validS));
      setEndDay(toIsoDay(validE));
      setEndTime(toLocalTimeInputValue(validE));
      setSrpe(isFiniteNumber(initialWorkout.srpe) ? initialWorkout.srpe : null);
      setRecoveryProtocol(normalizeProtocol(initialWorkout.recovery_protocol));
      setTags(initialWorkout.tags ?? []);
      setNotes(initialWorkout.notes ?? '');
    } else {
      const { start, end } = defaultStartEndDates();
      setCategory('padel');
      setStartDay(toIsoDay(start));
      setStartTime(toLocalTimeInputValue(start));
      setEndDay(toIsoDay(end));
      setEndTime(toLocalTimeInputValue(end));
      setSrpe(null);
      setRecoveryProtocol('unknown');
      setTags([]);
      setNotes('');
    }
  }, [open, initialWorkout]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (ev: globalThis.KeyboardEvent) => {
      if (ev.key === 'Escape' && !submitting) onClose();
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [open, submitting, onClose]);

  const parsedWindow = useMemo(() => {
    const startDate = parseLocalDateTime(startDay, startTime);
    const endDate = parseLocalDateTime(endDay, endTime);
    if (!startDate || !endDate) {
      return {
        valid: false as const,
        error: t('workouts.formErrMissingDates'),
        durationS: null,
        startAware: null,
        endAware: null,
      };
    }
    const durationS = Math.round((endDate.getTime() - startDate.getTime()) / 1000);
    if (durationS <= 0) {
      return {
        valid: false as const,
        error: t('workouts.formErrEndBeforeStart'),
        durationS,
        startAware: null,
        endAware: null,
      };
    }
    if (durationS > 86_400) {
      return {
        valid: false as const,
        error: t('workouts.formErrMax24h'),
        durationS,
        startAware: null,
        endAware: null,
      };
    }
    return {
      valid: true as const,
      error: null,
      durationS,
      startAware: toLocalAwareIso(startDate),
      endAware: toLocalAwareIso(endDate),
    };
  }, [startDay, startTime, endDay, endTime, t]);

  useEffect(() => {
    if (!open || !deviceId || !parsedWindow.valid) {
      setPreview(null);
      setPreviewLoading(false);
      setPreviewError(null);
      return;
    }

    const controller = new AbortController();
    setPreviewLoading(true);
    setPreviewError(null);

    const timer = window.setTimeout(() => {
      api
        .getWorkoutHrPreview(
          deviceId,
          parsedWindow.startAware.iso,
          parsedWindow.endAware.iso,
          controller.signal,
        )
        .then((res) => {
          if (!controller.signal.aborted) {
            setPreview(res);
          }
        })
        .catch((err) => {
          if (err instanceof DOMException && err.name === 'AbortError') return;
          if (err instanceof ApiError && err.status === 401) return;
          if (!controller.signal.aborted) {
            setPreview(null);
            setPreviewError(
              err instanceof ApiError ? err.detail : t('workouts.formPreviewError'),
            );
          }
        })
        .finally(() => {
          if (!controller.signal.aborted) setPreviewLoading(false);
        });
    }, 350);

    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [
    open,
    deviceId,
    parsedWindow.valid,
    parsedWindow.startAware?.iso,
    parsedWindow.endAware?.iso,
    t,
  ]);

  if (!open) return null;

  const canonicalSports = getCanonicalSports(locale);
  const sportOptions =
    isEdit &&
    category &&
    !canonicalSports.some((s) => s.slug === category)
      ? [...canonicalSports, { slug: category, label: getSportLabel(category, locale) }]
      : canonicalSports;

  const applyDurationPreset = (minutes: number) => {
    const base = parseLocalDateTime(startDay, startTime);
    if (!base) return;
    const nextEnd = new Date(base.getTime() + minutes * 60 * 1000);
    setEndDay(toIsoDay(nextEnd));
    setEndTime(toLocalTimeInputValue(nextEnd));
  };

  const commitTagsFromText = (raw: string): string[] => {
    const parts = raw
      .split(',')
      .map((item) => item.trim())
      .filter((item) => item.length > 0);
    if (parts.length === 0) return tags;
    const next = [...tags];
    for (const part of parts) {
      if (next.length >= 20) break;
      if (!next.some((existing) => existing.toLowerCase() === part.toLowerCase())) {
        next.push(part);
      }
    }
    return next;
  };

  const handleTagKeyDown = (ev: KeyboardEvent<HTMLInputElement>) => {
    if (ev.key === 'Enter' || ev.key === ',') {
      ev.preventDefault();
      if (!tagInput.trim()) return;
      setTags(commitTagsFromText(tagInput));
      setTagInput('');
    } else if (ev.key === 'Backspace' && tagInput === '' && tags.length > 0) {
      setTags((prev) => prev.slice(0, -1));
    }
  };

  const toggleQuickTag = (tag: string) => {
    setTags((prev) => {
      const exists = prev.some((item) => item.toLowerCase() === tag.toLowerCase());
      if (exists) {
        return prev.filter((item) => item.toLowerCase() !== tag.toLowerCase());
      }
      if (prev.length >= 20) return prev;
      return [...prev, tag];
    });
  };

  const handleSubmit = async (ev: FormEvent) => {
    ev.preventDefault();
    if (!parsedWindow.valid) {
      setSubmitError(parsedWindow.error);
      return;
    }

    const finalTags = tagInput.trim() ? commitTagsFromText(tagInput) : tags;
    if (tagInput.trim()) {
      setTags(finalTags);
      setTagInput('');
    }

    const trimmedNotes = notes.trim();
    const payload: ManualWorkoutRequest = {
      ...(initialWorkout ? { workout_id: initialWorkout.workout_id } : {}),
      device_id: deviceId,
      category,
      start_ts: parsedWindow.startAware.iso,
      end_ts: parsedWindow.endAware.iso,
      tz_offset_min: parsedWindow.startAware.tzOffsetMin,
      srpe,
      recovery_protocol: recoveryProtocol,
      tags: finalTags,
      notes: trimmedNotes ? trimmedNotes : null,
    };

    setSubmitting(true);
    setSubmitError(null);
    try {
      const res = await api.upsertManualWorkout(payload);
      onSaved(res, isEdit);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) return;
      setSubmitError(
        err instanceof ApiError ? err.detail : t('workouts.formSaveError'),
      );
    } finally {
      setSubmitting(false);
    }
  };

  const previewTone: 'high' | 'mid' | 'low' =
    preview && preview.coverage_pct >= 70
      ? 'high'
      : preview && preview.coverage_pct >= 30
        ? 'mid'
        : 'low';

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end"
      role="dialog"
      aria-modal="true"
      aria-label={isEdit ? t('workouts.formEditTitle') : t('workouts.formCreateTitle')}
    >
      <div
        className="fixed inset-0 transition-opacity"
        style={{ backgroundColor: 'var(--color-bg-canvas)', opacity: 0.72 }}
        onClick={() => {
          if (!submitting) onClose();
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
          className="flex items-start justify-between gap-4 border-b px-6 py-5"
          style={{ borderColor: 'var(--color-border-subtle)' }}
        >
          <div className="min-w-0">
            <div className="section-label">
              {isEdit ? t('workouts.formEditHeader') : t('workouts.formCreateHeader')}
            </div>
            <h2
              className="mt-1 font-semibold"
              style={{
                fontSize: 'var(--font-size-title)',
                color: 'var(--color-text-primary)',
              }}
            >
              {isEdit ? t('workouts.formEditTitle') : t('workouts.formCreateTitle')}
            </h2>
            <p
              className="mt-0.5"
              style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-secondary)' }}
            >
              {t('workouts.formSubtitle')}
            </p>
          </div>

          <button
            type="button"
            onClick={onClose}
            disabled={submitting}
            aria-label={t('workouts.formCloseAria')}
            className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border transition-colors"
            style={{
              backgroundColor: 'var(--color-bg-surface)',
              borderColor: 'var(--color-border-subtle)',
              color: 'var(--color-text-secondary)',
            }}
          >
            <X size={16} />
          </button>
        </div>

        {/* Form body */}
        <form onSubmit={handleSubmit} className="flex flex-1 flex-col overflow-hidden">
          <div className="flex-1 space-y-5 overflow-y-auto px-6 py-5">
            {/* Sport picker */}
            <div>
              <div className="section-label mb-2">{t('workouts.formSport')}</div>
              <div className="grid grid-cols-4 gap-2">
                {sportOptions.map((sp) => {
                  const active = category === sp.slug;
                  return (
                    <button
                      key={sp.slug}
                      type="button"
                      onClick={() => setCategory(sp.slug)}
                      disabled={submitting}
                      className="cursor-pointer rounded-lg border px-2.5 py-2 text-center font-medium transition-colors"
                      style={{
                        fontSize: 'var(--font-size-caption)',
                        backgroundColor: active
                          ? 'var(--color-bg-surface-subtle)'
                          : 'var(--color-bg-surface)',
                        borderColor: active
                          ? 'var(--color-border-strong)'
                          : 'var(--color-border-subtle)',
                        color: active
                          ? 'var(--color-text-primary)'
                          : 'var(--color-text-secondary)',
                      }}
                    >
                      {sp.label}
                    </button>
                  );
                })}
              </div>
            </div>

            {/* Start / End date & time */}
            <div className="space-y-3">
              <div className="flex items-center justify-between gap-2">
                <span className="section-label">{t('workouts.formTimeWindow')}</span>
                {parsedWindow.valid && (
                  <span
                    className="font-numeric font-bold"
                    style={{
                      fontSize: 'var(--font-size-caption)',
                      color: 'var(--color-pillar-strain)',
                    }}
                  >
                    {t('workouts.formDuration', { value: formatDurationSec(parsedWindow.durationS) })}
                  </span>
                )}
              </div>

              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label
                    htmlFor="wk-start-day"
                    className="mb-1 block"
                    style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
                  >
                    {t('workouts.formStartDate')}
                  </label>
                  <input
                    id="wk-start-day"
                    type="date"
                    value={startDay}
                    onChange={(ev) => {
                      const next = ev.target.value;
                      setStartDay(next);
                      if (endDay === startDay || endDay < next) {
                        setEndDay(next);
                      }
                    }}
                    disabled={submitting}
                    className="input-dark tabular-nums w-full"
                    required
                  />
                </div>
                <div>
                  <label
                    htmlFor="wk-start-time"
                    className="mb-1 block"
                    style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
                  >
                    {t('workouts.formStartTime')}
                  </label>
                  <input
                    id="wk-start-time"
                    type="time"
                    value={startTime}
                    onChange={(ev) => setStartTime(ev.target.value)}
                    disabled={submitting}
                    className="input-dark tabular-nums w-full"
                    required
                  />
                </div>

                <div>
                  <label
                    htmlFor="wk-end-day"
                    className="mb-1 block"
                    style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
                  >
                    {t('workouts.formEndDate')}
                  </label>
                  <input
                    id="wk-end-day"
                    type="date"
                    value={endDay}
                    onChange={(ev) => setEndDay(ev.target.value)}
                    disabled={submitting}
                    className="input-dark tabular-nums w-full"
                    required
                  />
                </div>
                <div>
                  <label
                    htmlFor="wk-end-time"
                    className="mb-1 block"
                    style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
                  >
                    {t('workouts.formEndTime')}
                  </label>
                  <input
                    id="wk-end-time"
                    type="time"
                    value={endTime}
                    onChange={(ev) => setEndTime(ev.target.value)}
                    disabled={submitting}
                    className="input-dark tabular-nums w-full"
                    required
                  />
                </div>
              </div>

              {/* Quick duration shortcuts */}
              <div className="flex flex-wrap items-center gap-1.5">
                <span
                  style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
                >
                  {t('workouts.formQuickDuration')}
                </span>
                {DURATION_PRESETS_MIN.map((mins) => (
                  <button
                    key={mins}
                    type="button"
                    onClick={() => applyDurationPreset(mins)}
                    disabled={submitting}
                    className="tabular-nums rounded-full border px-2.5 py-0.5 transition-colors"
                    style={{
                      fontSize: 'var(--font-size-label)',
                      backgroundColor: 'var(--color-bg-surface)',
                      borderColor: 'var(--color-border-subtle)',
                      color: 'var(--color-text-secondary)',
                    }}
                  >
                    {mins} min
                  </button>
                ))}
              </div>

              {!parsedWindow.valid && (
                <div
                  className="flex items-center gap-2 rounded-lg px-3 py-2"
                  style={{
                    fontSize: 'var(--font-size-caption)',
                    backgroundColor: 'var(--color-recovery-low-bg)',
                    color: 'var(--color-recovery-low)',
                  }}
                >
                  <AlertCircle size={14} className="shrink-0" />
                  <span>{parsedWindow.error}</span>
                </div>
              )}
            </div>

            {/* Live HR Coverage Preview */}
            {parsedWindow.valid && (
              <div
                className="rounded-xl border p-4"
                style={{
                  backgroundColor: 'var(--color-bg-surface)',
                  borderColor: 'var(--color-border-subtle)',
                }}
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5">
                    <Activity size={14} style={{ color: 'var(--color-pillar-hrv)' }} />
                    <span className="section-label">{t('workouts.formPreviewTitle')}</span>
                  </div>
                  {previewLoading && (
                    <span
                      style={{
                        fontSize: 'var(--font-size-label)',
                        color: 'var(--color-text-tertiary)',
                      }}
                    >
                      {t('workouts.formPreviewChecking')}
                    </span>
                  )}
                  {!previewLoading && preview && preview.has_hr_data && (
                    <StatusPill
                      label={t('workouts.formPreviewCoverage', {
                        value: formatPct(preview.coverage_pct, 0, intlLocale),
                      })}
                      tone={previewTone}
                    />
                  )}
                  {!previewLoading && preview && !preview.has_hr_data && (
                    <StatusPill label={t('workouts.formPreviewNoHr')} tone="calibrating" />
                  )}
                </div>

                {previewLoading && !preview && (
                  <p
                    className="mt-2"
                    style={{
                      fontSize: 'var(--font-size-caption)',
                      color: 'var(--color-text-secondary)',
                    }}
                  >
                    {t('workouts.formPreviewSearching')}
                  </p>
                )}

                {!previewLoading && preview && preview.has_hr_data && (
                  <div className="mt-3 space-y-2.5">
                    <div
                      className="h-1.5 w-full overflow-hidden rounded-full"
                      style={{ backgroundColor: 'var(--ring-track-color)' }}
                    >
                      <div
                        className="h-full rounded-full transition-all"
                        style={{
                          width: `${Math.max(2, Math.min(100, preview.coverage_pct))}%`,
                          backgroundColor:
                            previewTone === 'high'
                              ? 'var(--color-recovery-high)'
                              : previewTone === 'mid'
                                ? 'var(--color-recovery-mid)'
                                : 'var(--color-recovery-low)',
                        }}
                      />
                    </div>
                    <div className="grid grid-cols-3 gap-2">
                      <div>
                        <div
                          style={{
                            fontSize: 'var(--font-size-label)',
                            color: 'var(--color-text-tertiary)',
                          }}
                        >
                          {t('workouts.formPreviewSamples')}
                        </div>
                        <div
                          className="tabular-nums font-medium"
                          style={{
                            fontSize: 'var(--font-size-caption)',
                            color: 'var(--color-text-primary)',
                          }}
                        >
                          {formatNumber(preview.sample_count, 0, intlLocale)} /{' '}
                          {formatNumber(preview.expected_samples, 0, intlLocale)}
                        </div>
                      </div>
                      <div>
                        <div
                          style={{
                            fontSize: 'var(--font-size-label)',
                            color: 'var(--color-text-tertiary)',
                          }}
                        >
                          {t('workouts.avgHr')}
                        </div>
                        <div
                          className="tabular-nums font-medium"
                          style={{
                            fontSize: 'var(--font-size-caption)',
                            color: 'var(--color-text-primary)',
                          }}
                        >
                          {formatNumber(preview.avg_hr, 0, intlLocale)} bpm
                        </div>
                      </div>
                      <div>
                        <div
                          style={{
                            fontSize: 'var(--font-size-label)',
                            color: 'var(--color-text-tertiary)',
                          }}
                        >
                          {t('workouts.peakHr')}
                        </div>
                        <div
                          className="tabular-nums font-medium"
                          style={{
                            fontSize: 'var(--font-size-caption)',
                            color: 'var(--color-text-primary)',
                          }}
                        >
                          {formatNumber(preview.peak_hr, 0, intlLocale)} bpm
                        </div>
                      </div>
                    </div>
                  </div>
                )}

                {!previewLoading && preview && !preview.has_hr_data && (
                  <p
                    className="mt-2"
                    style={{
                      fontSize: 'var(--font-size-caption)',
                      color: 'var(--color-text-secondary)',
                    }}
                  >
                    {t('workouts.formPreviewNoSamplesDesc')}
                  </p>
                )}

                {!previewLoading && previewError && (
                  <p
                    className="mt-2"
                    style={{
                      fontSize: 'var(--font-size-caption)',
                      color: 'var(--color-text-secondary)',
                    }}
                  >
                    {previewError}
                  </p>
                )}
              </div>
            )}

            {/* sRPE optional pill selector 1..10 */}
            <div className="space-y-2">
              <div className="flex items-center justify-between gap-2">
                <span className="section-label">{t('workouts.formSrpeTitle')}</span>
                {srpe !== null && (
                  <button
                    type="button"
                    onClick={() => setSrpe(null)}
                    disabled={submitting}
                    style={{
                      fontSize: 'var(--font-size-label)',
                      color: 'var(--color-text-secondary)',
                    }}
                  >
                    {t('workouts.formSrpeRemove', { value: srpe })}
                  </button>
                )}
              </div>
              <div className="grid grid-cols-10 gap-1.5">
                {SRPE_VALUES.map((val) => {
                  const active = srpe === val;
                  return (
                    <button
                      key={val}
                      type="button"
                      onClick={() => setSrpe(active ? null : val)}
                      disabled={submitting}
                      aria-pressed={active}
                      className="font-numeric flex h-8 cursor-pointer items-center justify-center rounded-lg border font-bold transition-colors"
                      style={{
                        fontSize: 'var(--font-size-caption)',
                        backgroundColor: active
                          ? 'var(--color-pillar-strain)'
                          : 'var(--color-bg-surface)',
                        borderColor: active
                          ? 'var(--color-pillar-strain)'
                          : 'var(--color-border-subtle)',
                        color: active ? 'var(--color-bg-canvas)' : 'var(--color-text-secondary)',
                      }}
                    >
                      {val}
                    </button>
                  );
                })}
              </div>
              <div
                style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
              >
                {t('workouts.formSrpeScale')}
              </div>
            </div>

            {/* Recovery protocol selector */}
            <div className="space-y-2">
              <div className="section-label">{t('workouts.formProtocolTitle')}</div>
              <div className="grid grid-cols-3 gap-2">
                {RECOVERY_PROTOCOLS.map((opt) => {
                  const active = recoveryProtocol === opt.value;
                  return (
                    <button
                      key={opt.value}
                      type="button"
                      onClick={() => setRecoveryProtocol(opt.value)}
                      disabled={submitting}
                      className="cursor-pointer rounded-lg border px-2.5 py-2 text-left transition-colors"
                      style={{
                        backgroundColor: active
                          ? 'var(--color-bg-surface-subtle)'
                          : 'var(--color-bg-surface)',
                        borderColor: active
                          ? 'var(--color-border-strong)'
                          : 'var(--color-border-subtle)',
                      }}
                    >
                      <div
                        className="font-medium"
                        style={{
                          fontSize: 'var(--font-size-caption)',
                          color: active
                            ? 'var(--color-text-primary)'
                            : 'var(--color-text-secondary)',
                        }}
                      >
                        {getRecoveryProtocolLabel(opt.value, locale)}
                      </div>
                      <div
                        className="mt-0.5 truncate"
                        style={{ fontSize: '10px', color: 'var(--color-text-tertiary)' }}
                      >
                        {t(opt.hintKey)}
                      </div>
                    </button>
                  );
                })}
              </div>
            </div>

            {/* Tags chips input */}
            <div className="space-y-2">
              <label htmlFor="wk-tags-input" className="section-label block">
                {t('workouts.formTagsLabel')}
              </label>
              <div
                className="flex flex-wrap items-center gap-1.5 rounded-lg border px-2.5 py-2"
                style={{
                  backgroundColor: 'var(--color-bg-canvas-bottom)',
                  borderColor: 'var(--color-border-strong)',
                }}
              >
                {tags.map((tag) => (
                  <span
                    key={tag}
                    className="inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5"
                    style={{
                      fontSize: 'var(--font-size-label)',
                      backgroundColor: 'var(--color-bg-surface-elevated)',
                      borderColor: 'var(--color-border-strong)',
                      color: 'var(--color-text-primary)',
                    }}
                  >
                    <span>#{tag}</span>
                    <button
                      type="button"
                      onClick={() => setTags((prev) => prev.filter((item) => item !== tag))}
                      disabled={submitting}
                      aria-label={t('workouts.formTagRemoveAria', { tag })}
                      style={{ color: 'var(--color-text-tertiary)' }}
                    >
                      <X size={11} />
                    </button>
                  </span>
                ))}
                <input
                  id="wk-tags-input"
                  type="text"
                  value={tagInput}
                  onChange={(ev) => setTagInput(ev.target.value)}
                  onKeyDown={handleTagKeyDown}
                  onBlur={() => {
                    if (tagInput.trim()) {
                      setTags(commitTagsFromText(tagInput));
                      setTagInput('');
                    }
                  }}
                  disabled={submitting}
                  placeholder={
                    tags.length === 0
                      ? t('workouts.formTagPlaceholderEmpty')
                      : t('workouts.formTagPlaceholderMore')
                  }
                  className="min-w-[120px] flex-1 bg-transparent text-xs outline-none"
                  style={{ color: 'var(--color-text-primary)' }}
                />
              </div>

              <div className="flex flex-wrap items-center gap-1.5">
                {QUICK_TAGS.map((qt) => {
                  const selected = tags.some((item) => item.toLowerCase() === qt);
                  return (
                    <button
                      key={qt}
                      type="button"
                      onClick={() => toggleQuickTag(qt)}
                      disabled={submitting}
                      className="inline-flex cursor-pointer items-center gap-1 rounded-full border px-2 py-0.5 transition-colors"
                      style={{
                        fontSize: 'var(--font-size-label)',
                        backgroundColor: selected
                          ? 'var(--color-bg-surface-subtle)'
                          : 'var(--color-bg-surface)',
                        borderColor: selected
                          ? 'var(--color-border-strong)'
                          : 'var(--color-border-subtle)',
                        color: selected
                          ? 'var(--color-text-primary)'
                          : 'var(--color-text-tertiary)',
                      }}
                    >
                      {selected ? <Check size={10} /> : <Plus size={10} />}
                      <span>{qt}</span>
                    </button>
                  );
                })}
              </div>
            </div>

            {/* Notes textarea */}
            <div>
              <label htmlFor="wk-notes" className="section-label mb-1.5 block">
                {t('workouts.formNotesLabel')}
              </label>
              <textarea
                id="wk-notes"
                rows={3}
                maxLength={2000}
                value={notes}
                onChange={(ev) => setNotes(ev.target.value)}
                disabled={submitting}
                placeholder={t('workouts.formNotesPlaceholder')}
                className="input-dark w-full resize-none"
                style={{ fontSize: 'var(--font-size-caption)' }}
              />
            </div>

            {submitError && (
              <div
                role="alert"
                className="flex items-center gap-2 rounded-lg px-3.5 py-2.5"
                style={{
                  fontSize: 'var(--font-size-caption)',
                  backgroundColor: 'var(--color-recovery-low-bg)',
                  color: 'var(--color-recovery-low)',
                }}
              >
                <AlertCircle size={14} className="shrink-0" />
                <span>{submitError}</span>
              </div>
            )}
          </div>

          {/* Sticky footer actions */}
          <div
            className="flex items-center justify-end gap-3 border-t px-6 py-4"
            style={{
              borderColor: 'var(--color-border-subtle)',
              backgroundColor: 'var(--color-bg-surface-elevated)',
            }}
          >
            <button
              type="button"
              onClick={onClose}
              disabled={submitting}
              className="btn-secondary px-4 py-2 text-sm"
            >
              {t('common.cancel')}
            </button>
            <button
              type="submit"
              disabled={!parsedWindow.valid || submitting}
              className="btn-primary px-5 py-2 text-sm"
            >
              {submitting
                ? t('workouts.formSaving')
                : isEdit
                  ? t('workouts.formSaveChanges')
                  : t('workouts.formSaveWorkout')}
            </button>
          </div>
        </form>
      </aside>
    </div>
  );
}
