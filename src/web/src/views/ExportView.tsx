import {
  AlertCircle,
  Check,
  Copy,
  Download,
  FileJson,
  FileSpreadsheet,
  RefreshCw,
  Sparkles,
} from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ApiError, api } from '../api/client';
import type { CoachBriefResponse, ExportFormat, ExportKind } from '../api/types';
import { StatusPill } from '../components/StatusPill';
import { formatDateShort, formatNumber } from '../lib/format';
import { useI18n } from '../lib/i18n';
import { getCanonicalSports } from '../lib/sports';

interface ExportViewProps {
  deviceId: string;
}

const BRIEF_WINDOWS = [7, 14, 30, 60, 90] as const;
type BriefFormat = 'markdown' | 'json';

function triggerBlobDownload(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  anchor.rel = 'noopener';
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function copyTextWithFallback(text: string): Promise<boolean> {
  if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // Fall through to textarea copy fallback
    }
  }
  try {
    const area = document.createElement('textarea');
    area.value = text;
    area.setAttribute('readonly', 'true');
    area.style.position = 'fixed';
    area.style.opacity = '0';
    area.style.pointerEvents = 'none';
    document.body.appendChild(area);
    area.focus();
    area.select();
    const ok = document.execCommand('copy');
    area.remove();
    return ok;
  } catch {
    return false;
  }
}

export function ExportView({ deviceId }: ExportViewProps) {
  const { locale, intlLocale, t } = useI18n();

  // ── AI Coach Brief state ──────────────────────────────────────────────────
  const [briefDays, setBriefDays] = useState<number>(14);
  const [briefFormat, setBriefFormat] = useState<BriefFormat>('markdown');
  const [briefTick, setBriefTick] = useState(0);

  const [briefText, setBriefText] = useState<string>('');
  const [briefMeta, setBriefMeta] = useState<CoachBriefResponse | null>(null);
  const [briefLoading, setBriefLoading] = useState(false);
  const [briefError, setBriefError] = useState<string | null>(null);

  const [copied, setCopied] = useState(false);
  const [copyError, setCopyError] = useState<string | null>(null);
  const copiedTimerRef = useRef<number | null>(null);

  // ── Structured Exports state ──────────────────────────────────────────────
  const [startDay, setStartDay] = useState<string>('');
  const [endDay, setEndDay] = useState<string>('');
  const [workoutCategory, setWorkoutCategory] = useState<string>('');
  const [workoutTag, setWorkoutTag] = useState<string>('');

  const [busyDownloadKey, setBusyDownloadKey] = useState<string | null>(null);
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const [downloadSuccess, setDownloadSuccess] = useState<string | null>(null);

  useEffect(() => {
    return () => {
      if (copiedTimerRef.current !== null) {
        window.clearTimeout(copiedTimerRef.current);
      }
    };
  }, []);

  useEffect(() => {
    if (!deviceId) {
      setBriefText('');
      setBriefMeta(null);
      return;
    }

    const controller = new AbortController();
    setBriefLoading(true);
    setBriefError(null);
    setCopyError(null);

    const load = async () => {
      if (briefFormat === 'markdown') {
        const md = await api.getCoachBriefMarkdown(deviceId, briefDays, controller.signal);
        if (!controller.signal.aborted) {
          setBriefText(md);
          setBriefMeta(null);
        }
      } else {
        const jsonData = await api.getCoachBriefJson(deviceId, briefDays, controller.signal);
        if (!controller.signal.aborted) {
          setBriefMeta(jsonData);
          setBriefText(JSON.stringify(jsonData, null, 2));
        }
      }
    };

    load()
      .catch((err) => {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        if (err instanceof ApiError && err.status === 401) return;
        if (!controller.signal.aborted) {
          setBriefText('');
          setBriefMeta(null);
          setBriefError(err instanceof ApiError ? err.detail : t('export.briefError'));
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setBriefLoading(false);
      });

    return () => controller.abort();
  }, [deviceId, briefDays, briefFormat, briefTick, t]);

  const handleCopyBrief = useCallback(async () => {
    if (!briefText) return;
    setCopyError(null);
    const ok = await copyTextWithFallback(briefText);
    if (ok) {
      setCopied(true);
      if (copiedTimerRef.current !== null) {
        window.clearTimeout(copiedTimerRef.current);
      }
      copiedTimerRef.current = window.setTimeout(() => {
        setCopied(false);
      }, 2600);
    } else {
      setCopyError(t('export.copyUnavailable'));
    }
  }, [briefText, t]);

  const handleDownloadBrief = useCallback(() => {
    if (!briefText) return;
    const isMd = briefFormat === 'markdown';
    const blob = new Blob([briefText], {
      type: isMd ? 'text/markdown;charset=utf-8' : 'application/json;charset=utf-8',
    });
    const safeDevice = deviceId.replace(/[^A-Za-z0-9._-]+/g, '_') || 'device';
    const filename = `openstrap_coach_brief_${safeDevice}_${briefDays}d.${isMd ? 'md' : 'json'}`;
    triggerBlobDownload(blob, filename);
  }, [briefText, briefFormat, deviceId, briefDays]);

  const dateRangeValid = useMemo(() => {
    if (startDay && endDay && endDay < startDay) return false;
    return true;
  }, [startDay, endDay]);

  const handleDownloadExport = async (kind: ExportKind, format: ExportFormat) => {
    if (!dateRangeValid) {
      setDownloadError(t('export.errDateRange'));
      return;
    }

    const key = `${kind}-${format}`;
    setBusyDownloadKey(key);
    setDownloadError(null);
    setDownloadSuccess(null);

    try {
      const { blob, filename } = await api.downloadExport(kind, format, {
        deviceId,
        startDay: startDay || undefined,
        endDay: endDay || undefined,
        category: kind === 'workouts' && workoutCategory ? workoutCategory : undefined,
        tag: kind === 'workouts' && workoutTag.trim() ? workoutTag.trim() : undefined,
      });
      triggerBlobDownload(blob, filename);
      setDownloadSuccess(t('export.downloaded', { filename }));
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) return;
      setDownloadError(err instanceof ApiError ? err.detail : t('export.errDownload'));
    } finally {
      setBusyDownloadKey(null);
    }
  };

  const briefLinesCount = useMemo(
    () => (briefText ? briefText.split('\n').length : 0),
    [briefText],
  );

  const canonicalSports = getCanonicalSports(locale);

  return (
    <div className="space-y-6">
      {/* Section 1: AI Coach Brief */}
      <section className="surface-card space-y-5 p-6">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="flex items-start gap-2.5">
            <Sparkles size={17} className="mt-0.5 shrink-0" style={{ color: 'var(--color-accent-teal)' }} />
            <div>
              <h2
                className="font-semibold"
                style={{ fontSize: 'var(--font-size-subtitle)', color: 'var(--color-text-primary)' }}
              >
                {t('export.briefTitle')}
              </h2>
              <p
                style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-secondary)' }}
              >
                {t('export.briefDesc')}
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={handleCopyBrief}
              disabled={briefLoading || !briefText}
              className="btn-primary inline-flex items-center gap-2 px-4 py-2 text-sm"
            >
              {copied ? <Check size={15} /> : <Copy size={15} />}
              <span>{copied ? t('export.copiedBrief') : t('export.copyBrief')}</span>
            </button>

            <button
              type="button"
              onClick={handleDownloadBrief}
              disabled={briefLoading || !briefText}
              className="btn-secondary inline-flex items-center gap-2 px-3.5 py-2 text-sm"
            >
              <Download size={14} />
              <span>{t('export.downloadBrief')}</span>
            </button>
          </div>
        </div>

        {/* Controls row: window selector + format toggle + refresh */}
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2">
            <span className="section-label mr-1">{t('export.windowLabel')}</span>
            <div
              role="group"
              aria-label={t('export.windowAria')}
              className="inline-flex rounded-lg border p-0.5"
              style={{
                backgroundColor: 'var(--color-bg-surface-elevated)',
                borderColor: 'var(--color-border-subtle)',
              }}
            >
              {BRIEF_WINDOWS.map((d) => {
                const active = briefDays === d;
                return (
                  <button
                    key={d}
                    type="button"
                    onClick={() => setBriefDays(d)}
                    className="font-numeric cursor-pointer rounded-md px-3 py-1 font-semibold transition-colors"
                    style={{
                      fontSize: 'var(--font-size-caption)',
                      backgroundColor: active ? 'var(--color-bg-surface-subtle)' : 'transparent',
                      color: active ? 'var(--color-text-primary)' : 'var(--color-text-secondary)',
                    }}
                  >
                    {t('common.daysShort', { days: d })}
                  </button>
                );
              })}
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <div
              role="group"
              aria-label={t('export.formatAria')}
              className="inline-flex rounded-lg border p-0.5"
              style={{
                backgroundColor: 'var(--color-bg-surface-elevated)',
                borderColor: 'var(--color-border-subtle)',
              }}
            >
              {(
                [
                  { key: 'markdown', label: 'Markdown' },
                  { key: 'json', label: 'JSON' },
                ] as const
              ).map((fmt) => {
                const active = briefFormat === fmt.key;
                return (
                  <button
                    key={fmt.key}
                    type="button"
                    onClick={() => setBriefFormat(fmt.key)}
                    className="cursor-pointer rounded-md px-3 py-1 font-medium transition-colors"
                    style={{
                      fontSize: 'var(--font-size-caption)',
                      backgroundColor: active ? 'var(--color-bg-surface-subtle)' : 'transparent',
                      color: active ? 'var(--color-text-primary)' : 'var(--color-text-secondary)',
                    }}
                  >
                    {fmt.label}
                  </button>
                );
              })}
            </div>

            <button
              type="button"
              onClick={() => setBriefTick((tick) => tick + 1)}
              disabled={briefLoading}
              aria-label={t('export.regenerateAria')}
              title={t('export.regenerateAria')}
              className="btn-secondary inline-flex h-8 w-8 items-center justify-center"
            >
              <RefreshCw size={13} className={briefLoading ? 'animate-spin' : ''} />
            </button>
          </div>
        </div>

        {/* Status pills & feedback */}
        {(briefMeta || briefText) && !briefLoading && !briefError && (
          <div className="flex flex-wrap items-center gap-2">
            {briefMeta && (
              <>
                <StatusPill
                  label={`${formatDateShort(briefMeta.start_day, intlLocale)} → ${formatDateShort(briefMeta.end_day, intlLocale)}`}
                  tone="neutral"
                />
                <StatusPill
                  label={t('export.metaSummary', {
                    days: briefMeta.days_present,
                    workouts: briefMeta.workouts_count,
                  })}
                  tone="neutral"
                />
              </>
            )}
            <StatusPill
              label={t('export.linesChars', {
                lines: formatNumber(briefLinesCount, 0, intlLocale),
                chars: formatNumber(briefText.length, 0, intlLocale),
              })}
              tone="neutral"
            />
          </div>
        )}

        {copyError && (
          <div
            role="alert"
            className="flex items-center gap-2 rounded-lg px-3.5 py-2"
            style={{
              fontSize: 'var(--font-size-caption)',
              backgroundColor: 'var(--color-recovery-mid-bg)',
              color: 'var(--color-recovery-mid)',
            }}
          >
            <AlertCircle size={14} className="shrink-0" />
            <span>{copyError}</span>
          </div>
        )}

        {briefError ? (
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-3 rounded-xl border px-4 py-3"
            style={{
              backgroundColor: 'var(--color-recovery-low-bg)',
              borderColor: 'var(--color-border-strong)',
              fontSize: 'var(--font-size-caption)',
              color: 'var(--color-recovery-low)',
            }}
          >
            <span className="inline-flex items-center gap-2">
              <AlertCircle size={14} />
              <span>{briefError}</span>
            </span>
            <button
              type="button"
              onClick={() => setBriefTick((tick) => tick + 1)}
              className="btn-secondary px-3 py-1 text-xs"
            >
              {t('common.retry')}
            </button>
          </div>
        ) : (
          <div
            className="overflow-hidden rounded-xl border"
            style={{
              backgroundColor: 'var(--color-bg-canvas)',
              borderColor: 'var(--color-border-subtle)',
            }}
          >
            {briefLoading ? (
              <div className="h-[340px] animate-pulse p-5">
                <div
                  className="h-4 w-56 rounded"
                  style={{ backgroundColor: 'var(--color-bg-surface-elevated)' }}
                />
                <div
                  className="mt-3 h-3 w-full max-w-lg rounded"
                  style={{ backgroundColor: 'var(--color-bg-surface-elevated)' }}
                />
                <div
                  className="mt-2 h-3 w-full max-w-md rounded"
                  style={{ backgroundColor: 'var(--color-bg-surface-elevated)' }}
                />
              </div>
            ) : (
              <pre
                className="max-h-[420px] overflow-auto p-4 text-xs leading-relaxed"
                style={{
                  fontFamily: 'var(--font-family-mono)',
                  color: 'var(--color-text-primary)',
                  margin: 0,
                }}
              >
                {briefText}
              </pre>
            )}
          </div>
        )}
      </section>

      {/* Section 2: Structured CSV / JSON Exports */}
      <section className="surface-card space-y-5 p-6">
        <div>
          <h2
            className="font-semibold"
            style={{ fontSize: 'var(--font-size-subtitle)', color: 'var(--color-text-primary)' }}
          >
            {t('export.structuredTitle')}
          </h2>
          <p
            style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-secondary)' }}
          >
            {t('export.structuredDesc')}{' '}
            <code>observational_unvalidated</code>.
          </p>
        </div>

        {/* Optional Filters */}
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <div>
            <label htmlFor="exp-start" className="section-label mb-1.5 block">
              {t('export.fromDay')}
            </label>
            <input
              id="exp-start"
              type="date"
              value={startDay}
              onChange={(ev) => {
                setStartDay(ev.target.value);
                setDownloadError(null);
              }}
              className="input-dark tabular-nums w-full"
            />
          </div>

          <div>
            <label htmlFor="exp-end" className="section-label mb-1.5 block">
              {t('export.toDay')}
            </label>
            <input
              id="exp-end"
              type="date"
              value={endDay}
              onChange={(ev) => {
                setEndDay(ev.target.value);
                setDownloadError(null);
              }}
              className="input-dark tabular-nums w-full"
            />
          </div>

          <div>
            <label htmlFor="exp-sport" className="section-label mb-1.5 block">
              {t('export.sportFilter')}
            </label>
            <select
              id="exp-sport"
              value={workoutCategory}
              onChange={(ev) => setWorkoutCategory(ev.target.value)}
              className="input-dark w-full"
            >
              <option value="">{t('export.allSports')}</option>
              {canonicalSports.map((sp) => (
                <option key={sp.slug} value={sp.slug}>
                  {sp.label}
                </option>
              ))}
              <option value="cardio">{t('export.cardioLegacy')}</option>
            </select>
          </div>

          <div>
            <label htmlFor="exp-tag" className="section-label mb-1.5 block">
              {t('export.tagFilter')}
            </label>
            <input
              id="exp-tag"
              type="text"
              placeholder={t('export.tagPlaceholder')}
              value={workoutTag}
              onChange={(ev) => setWorkoutTag(ev.target.value)}
              className="input-dark w-full"
            />
          </div>
        </div>

        {(startDay || endDay || workoutCategory || workoutTag) && (
          <div className="flex justify-end">
            <button
              type="button"
              onClick={() => {
                setStartDay('');
                setEndDay('');
                setWorkoutCategory('');
                setWorkoutTag('');
                setDownloadError(null);
              }}
              className="btn-secondary px-3 py-1 text-xs"
            >
              {t('export.resetFilters')}
            </button>
          </div>
        )}

        {!dateRangeValid && (
          <div
            role="alert"
            className="flex items-center gap-2 rounded-lg px-3.5 py-2"
            style={{
              fontSize: 'var(--font-size-caption)',
              backgroundColor: 'var(--color-recovery-low-bg)',
              color: 'var(--color-recovery-low)',
            }}
          >
            <AlertCircle size={14} className="shrink-0" />
            <span>{t('export.errDateRange')}</span>
          </div>
        )}

        {downloadError && (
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
            <span>{downloadError}</span>
          </div>
        )}

        {downloadSuccess && !downloadError && (
          <div
            role="status"
            className="flex items-center gap-2 rounded-lg border px-3.5 py-2.5"
            style={{
              fontSize: 'var(--font-size-caption)',
              backgroundColor: 'var(--color-accent-teal-soft)',
              borderColor: 'var(--color-accent-teal-border)',
              color: 'var(--color-accent-teal)',
            }}
          >
            <Check size={14} className="shrink-0" />
            <span>{downloadSuccess}</span>
          </div>
        )}

        {/* 4 Download Actions grouped in 2 cards */}
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
          {/* Daily Metrics Export Card */}
          <div
            className="flex flex-col justify-between gap-4 rounded-xl border p-5"
            style={{
              backgroundColor: 'var(--color-bg-surface-elevated)',
              borderColor: 'var(--color-border-subtle)',
            }}
          >
            <div>
              <div className="section-label">{t('export.dailyDatasetLabel')}</div>
              <h3
                className="mt-1 font-semibold"
                style={{ fontSize: 'var(--font-size-body)', color: 'var(--color-text-primary)' }}
              >
                {t('export.dailyDatasetTitle')}
              </h3>
              <p
                className="mt-1"
                style={{
                  fontSize: 'var(--font-size-caption)',
                  color: 'var(--color-text-secondary)',
                }}
              >
                {t('export.dailyDatasetDesc')}
              </p>
            </div>

            <div className="flex flex-wrap gap-2.5">
              <button
                type="button"
                onClick={() => handleDownloadExport('daily', 'csv')}
                disabled={!dateRangeValid || busyDownloadKey !== null}
                className="btn-secondary inline-flex flex-1 items-center justify-center gap-2 px-4 py-2 text-sm"
              >
                <FileSpreadsheet size={15} />
                <span>
                  {busyDownloadKey === 'daily-csv'
                    ? t('export.preparing')
                    : t('export.dailyCsv')}
                </span>
              </button>
              <button
                type="button"
                onClick={() => handleDownloadExport('daily', 'json')}
                disabled={!dateRangeValid || busyDownloadKey !== null}
                className="btn-secondary inline-flex flex-1 items-center justify-center gap-2 px-4 py-2 text-sm"
              >
                <FileJson size={15} />
                <span>
                  {busyDownloadKey === 'daily-json'
                    ? t('export.preparing')
                    : t('export.dailyJson')}
                </span>
              </button>
            </div>
          </div>

          {/* Workouts Export Card */}
          <div
            className="flex flex-col justify-between gap-4 rounded-xl border p-5"
            style={{
              backgroundColor: 'var(--color-bg-surface-elevated)',
              borderColor: 'var(--color-border-subtle)',
            }}
          >
            <div>
              <div className="section-label">{t('export.workoutsDatasetLabel')}</div>
              <h3
                className="mt-1 font-semibold"
                style={{ fontSize: 'var(--font-size-body)', color: 'var(--color-text-primary)' }}
              >
                {t('export.workoutsDatasetTitle')}
              </h3>
              <p
                className="mt-1"
                style={{
                  fontSize: 'var(--font-size-caption)',
                  color: 'var(--color-text-secondary)',
                }}
              >
                {t('export.workoutsDatasetDesc')}
              </p>
            </div>

            <div className="flex flex-wrap gap-2.5">
              <button
                type="button"
                onClick={() => handleDownloadExport('workouts', 'csv')}
                disabled={!dateRangeValid || busyDownloadKey !== null}
                className="btn-secondary inline-flex flex-1 items-center justify-center gap-2 px-4 py-2 text-sm"
              >
                <FileSpreadsheet size={15} />
                <span>
                  {busyDownloadKey === 'workouts-csv'
                    ? t('export.preparing')
                    : t('export.workoutsCsv')}
                </span>
              </button>
              <button
                type="button"
                onClick={() => handleDownloadExport('workouts', 'json')}
                disabled={!dateRangeValid || busyDownloadKey !== null}
                className="btn-secondary inline-flex flex-1 items-center justify-center gap-2 px-4 py-2 text-sm"
              >
                <FileJson size={15} />
                <span>
                  {busyDownloadKey === 'workouts-json'
                    ? t('export.preparing')
                    : t('export.workoutsJson')}
                </span>
              </button>
            </div>
          </div>
        </div>
      </section>
    </div>
  );
}
