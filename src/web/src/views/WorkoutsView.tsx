import { Check, Dumbbell, Plus, Tag, X } from 'lucide-react';
import { useMemo, useState } from 'react';
import type {
  DailyWorkoutSummaryResponse,
  ManualWorkoutResponse,
  TimeframeDays,
} from '../api/types';
import { EmptyState } from '../components/EmptyState';
import { HowToReadAccordion } from '../components/HowToReadAccordion';
import { MetricInfoPopover } from '../components/MetricInfoPopover';
import { WorkoutDetailDrawer } from '../components/WorkoutDetailDrawer';
import { WorkoutFormDrawer } from '../components/WorkoutFormDrawer';
import {
  formatDateMedium,
  formatDurationSec,
  formatHrrDelta,
  formatNumber,
  formatPct,
  formatTime24,
  isFiniteNumber,
  toIsoDay,
} from '../lib/format';
import type { MetricGlossaryId } from '../lib/glossary';
import { useI18n } from '../lib/i18n';
import { getCanonicalSports, getSportLabel } from '../lib/sports';

interface WorkoutsViewProps {
  deviceId: string;
  workouts: DailyWorkoutSummaryResponse[];
  timeframe: TimeframeDays;
  loading: boolean;
  onDataMutated: () => void;
  onOpenGuide: (metricId: MetricGlossaryId) => void;
}

const ZONE_BAR = [
  { key: '1', label: 'Z1', color: 'var(--color-zone-z1)' },
  { key: '2', label: 'Z2', color: 'var(--color-zone-z2)' },
  { key: '3', label: 'Z3', color: 'var(--color-zone-z3)' },
  { key: '4', label: 'Z4', color: 'var(--color-zone-z4)' },
  { key: '5', label: 'Z5', color: 'var(--color-zone-z5)' },
] as const;

const WORKOUTS_GUIDE_IDS: MetricGlossaryId[] = [
  'strain',
  'trimp',
  'hybrid_load',
  'srpe',
  'hrr',
  'calories',
];

function workoutDurationSec(wk: DailyWorkoutSummaryResponse): number {
  const s = new Date(wk.start_ts).getTime();
  const e = new Date(wk.end_ts).getTime();
  if (Number.isNaN(s) || Number.isNaN(e) || e <= s) return 0;
  return Math.round((e - s) / 1000);
}

export function WorkoutsView({
  deviceId,
  workouts,
  timeframe,
  loading,
  onDataMutated,
  onOpenGuide,
}: WorkoutsViewProps) {
  const { locale, intlLocale, t } = useI18n();
  const [selectedSport, setSelectedSport] = useState<string>('all');
  const [selectedTag, setSelectedTag] = useState<string>('');
  const [detailWorkoutId, setDetailWorkoutId] = useState<string | null>(null);
  const [fallbackDetailWorkout, setFallbackDetailWorkout] =
    useState<DailyWorkoutSummaryResponse | null>(null);

  const [formOpen, setFormOpen] = useState(false);
  const [editingWorkout, setEditingWorkout] = useState<DailyWorkoutSummaryResponse | null>(null);

  const [banner, setBanner] = useState<{ text: string; workout?: DailyWorkoutSummaryResponse } | null>(
    null,
  );

  const sortedWorkouts = useMemo(
    () =>
      [...workouts].sort((a, b) => b.start_ts.localeCompare(a.start_ts)),
    [workouts],
  );

  const sportCounts = useMemo(() => {
    const counts = new Map<string, number>();
    for (const wk of sortedWorkouts) {
      const slug = (wk.category || 'other').trim().toLowerCase();
      counts.set(slug, (counts.get(slug) ?? 0) + 1);
    }
    return counts;
  }, [sortedWorkouts]);

  const sportFilterOptions = useMemo(() => {
    const canonicalSports = getCanonicalSports(locale);
    const canonicalSlugs = new Set(canonicalSports.map((s) => s.slug));
    const extras: Array<{ slug: string; label: string }> = [];
    for (const slug of sportCounts.keys()) {
      if (!canonicalSlugs.has(slug)) {
        extras.push({ slug, label: getSportLabel(slug, locale) });
      }
    }
    return [...canonicalSports, ...extras];
  }, [sportCounts, locale]);

  const availableTags = useMemo(() => {
    const counts = new Map<string, number>();
    for (const wk of sortedWorkouts) {
      for (const tagItem of wk.tags) {
        const trimmed = tagItem.trim();
        if (!trimmed) continue;
        counts.set(trimmed, (counts.get(trimmed) ?? 0) + 1);
      }
    }
    return [...counts.entries()]
      .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
      .map(([tag, count]) => ({ tag, count }));
  }, [sortedWorkouts]);

  const filteredWorkouts = useMemo(() => {
    return sortedWorkouts.filter((wk) => {
      if (selectedSport !== 'all') {
        const slug = (wk.category || 'other').trim().toLowerCase();
        if (slug !== selectedSport) return false;
      }
      if (selectedTag) {
        const needle = selectedTag.toLowerCase();
        const hasMatch = wk.tags.some((item) => item.trim().toLowerCase() === needle);
        if (!hasMatch) return false;
      }
      return true;
    });
  }, [sortedWorkouts, selectedSport, selectedTag]);

  const summary = useMemo(() => {
    let totalSec = 0;
    let totalHybrid = 0;
    let hybridCount = 0;
    let strainSum = 0;
    let strainCount = 0;

    for (const wk of filteredWorkouts) {
      totalSec += workoutDurationSec(wk);
      if (isFiniteNumber(wk.hybrid_load)) {
        totalHybrid += wk.hybrid_load;
        hybridCount += 1;
      }
      if (isFiniteNumber(wk.strain)) {
        strainSum += wk.strain;
        strainCount += 1;
      }
    }

    return {
      count: filteredWorkouts.length,
      totalSec,
      totalHybrid: hybridCount > 0 ? totalHybrid : null,
      avgStrain: strainCount > 0 ? strainSum / strainCount : null,
    };
  }, [filteredWorkouts]);

  const activeDetailWorkout = useMemo(() => {
    if (!detailWorkoutId) return null;
    const found = sortedWorkouts.find((w) => w.workout_id === detailWorkoutId);
    if (found) return found;
    if (fallbackDetailWorkout && fallbackDetailWorkout.workout_id === detailWorkoutId) {
      return fallbackDetailWorkout;
    }
    return null;
  }, [detailWorkoutId, sortedWorkouts, fallbackDetailWorkout]);

  const openCreateForm = () => {
    setEditingWorkout(null);
    setFormOpen(true);
  };

  const openEditForm = (wk: DailyWorkoutSummaryResponse) => {
    setDetailWorkoutId(null);
    setEditingWorkout(wk);
    setFormOpen(true);
  };

  const handleSaved = (res: ManualWorkoutResponse, isEdit: boolean) => {
    setFormOpen(false);
    setEditingWorkout(null);
    onDataMutated();

    const m = res.metrics;
    const summaryParts: string[] = [];
    if (m && isFiniteNumber(m.strain)) {
      summaryParts.push(`Strain ${formatNumber(m.strain, 1, intlLocale)}`);
    }
    if (m && isFiniteNumber(m.hybrid_load)) {
      summaryParts.push(`${t('workouts.hybridLoad')} ${formatNumber(m.hybrid_load, 0, intlLocale)} AU`);
    }
    const suffix = summaryParts.length > 0 ? ` · ${summaryParts.join(' · ')}` : '';
    setBanner({
      text: t('workouts.savedRecalc', {
        action: isEdit ? t('workouts.savedUpdated') : t('workouts.savedCreated'),
        suffix,
      }),
      workout: m ?? undefined,
    });
    if (m) {
      setFallbackDetailWorkout(m);
    }
  };

  const handleDeleted = () => {
    setDetailWorkoutId(null);
    setFallbackDetailWorkout(null);
    onDataMutated();
    setBanner({
      text: t('workouts.deletedBanner'),
    });
  };

  if (loading && workouts.length === 0) {
    return (
      <div className="space-y-4">
        <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
          <div className="surface-card h-24 animate-pulse" />
          <div className="surface-card h-24 animate-pulse" />
          <div className="surface-card h-24 animate-pulse" />
          <div className="surface-card h-24 animate-pulse" />
        </div>
        <div className="surface-card h-28 animate-pulse" />
        <div className="surface-card h-28 animate-pulse" />
      </div>
    );
  }

  return (
    <div className="space-y-6">
      {/* Feedback banner after create / update / delete */}
      {banner && (
        <div
          role="status"
          className="flex flex-wrap items-center justify-between gap-3 rounded-xl border px-4 py-3"
          style={{
            backgroundColor: 'var(--color-accent-teal-soft)',
            borderColor: 'var(--color-accent-teal-border)',
            fontSize: 'var(--font-size-caption)',
            color: 'var(--color-accent-teal)',
          }}
        >
          <span className="inline-flex items-center gap-2 font-medium">
            <Check size={14} />
            <span>{banner.text}</span>
          </span>
          <div className="flex items-center gap-2">
            {banner.workout && (
              <button
                type="button"
                onClick={() => {
                  setFallbackDetailWorkout(banner.workout!);
                  setDetailWorkoutId(banner.workout!.workout_id);
                }}
                className="btn-secondary px-3 py-1 text-xs"
              >
                {t('workouts.openDetail')}
              </button>
            )}
            <button
              type="button"
              onClick={() => setBanner(null)}
              aria-label={t('workouts.closeNotice')}
              style={{ color: 'var(--color-text-secondary)' }}
            >
              <X size={14} />
            </button>
          </div>
        </div>
      )}

      {/* Top KPI strip + Primary CTA */}
      <section className="flex flex-col gap-4 md:flex-row md:items-stretch">
        <div className="grid flex-1 grid-cols-2 gap-4 sm:grid-cols-4">
          <div className="surface-card p-5">
            <div className="section-label">{t('workouts.sessions', { days: timeframe })}</div>
            <div
              className="text-kpi mt-2"
              style={{ color: 'var(--color-text-primary)' }}
            >
              {formatNumber(summary.count, 0, intlLocale)}
            </div>
            <div
              className="mt-1"
              style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-tertiary)' }}
            >
              {selectedSport !== 'all' || selectedTag ? t('workouts.filtered') : t('workouts.inPeriod')}
            </div>
          </div>

          <div className="surface-card p-5">
            <div className="section-label">{t('workouts.totalDuration')}</div>
            <div
              className="text-kpi mt-2"
              style={{ color: 'var(--color-text-primary)' }}
            >
              {summary.count > 0 ? formatDurationSec(summary.totalSec) : '--'}
            </div>
            <div
              className="mt-1"
              style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-tertiary)' }}
            >
              {t('workouts.cumulativeTime')}
            </div>
          </div>

          <div className="surface-card p-5">
            <div className="flex items-center justify-between gap-1">
              <span className="section-label">{t('workouts.avgStrain')}</span>
              <MetricInfoPopover metricId="strain" onOpenGuide={onOpenGuide} />
            </div>
            <div
              className="text-kpi mt-2"
              style={{ color: 'var(--color-pillar-strain)' }}
            >
              {formatNumber(summary.avgStrain, 1, intlLocale)}
            </div>
            <div
              className="mt-1"
              style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-tertiary)' }}
            >
              {t('workouts.scale021')}
            </div>
          </div>

          <div className="surface-card p-5">
            <div className="flex items-center justify-between gap-1">
              <span className="section-label">{t('workouts.hybridLoad')}</span>
              <MetricInfoPopover metricId="hybrid_load" onOpenGuide={onOpenGuide} align="right" />
            </div>
            <div
              className="text-kpi mt-2"
              style={{ color: 'var(--color-text-primary)' }}
            >
              {formatNumber(summary.totalHybrid, 0, intlLocale)}
            </div>
            <div
              className="mt-1"
              style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-tertiary)' }}
            >
              {t('workouts.auInPeriod')}
            </div>
          </div>
        </div>

        <div className="flex items-center md:w-auto">
          <button
            type="button"
            onClick={openCreateForm}
            className="btn-primary inline-flex h-full min-h-[48px] w-full cursor-pointer items-center justify-center gap-2 px-5 py-3 text-sm md:w-auto md:flex-col md:px-6"
          >
            <Plus size={16} strokeWidth={2.2} />
            <span>{t('workouts.logWorkout')}</span>
          </button>
        </div>
      </section>

      {/* Filter bar */}
      <section className="surface-card space-y-3 p-4">
        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            onClick={() => setSelectedSport('all')}
            className="font-numeric cursor-pointer rounded-full border px-3 py-1 font-semibold transition-colors"
            style={{
              fontSize: 'var(--font-size-caption)',
              backgroundColor:
                selectedSport === 'all'
                  ? 'var(--color-bg-surface-subtle)'
                  : 'var(--color-bg-surface-elevated)',
              borderColor:
                selectedSport === 'all'
                  ? 'var(--color-border-strong)'
                  : 'var(--color-border-subtle)',
              color:
                selectedSport === 'all'
                  ? 'var(--color-text-primary)'
                  : 'var(--color-text-secondary)',
            }}
          >
            {t('heart.filterAll')} ({sortedWorkouts.length})
          </button>

          {sportFilterOptions.map((sp) => {
            const count = sportCounts.get(sp.slug) ?? 0;
            const active = selectedSport === sp.slug;
            return (
              <button
                key={sp.slug}
                type="button"
                onClick={() => setSelectedSport(active ? 'all' : sp.slug)}
                className="font-numeric cursor-pointer rounded-full border px-3 py-1 font-semibold transition-colors"
                style={{
                  fontSize: 'var(--font-size-caption)',
                  backgroundColor: active
                    ? 'var(--color-bg-surface-subtle)'
                    : 'var(--color-bg-surface-elevated)',
                  borderColor: active
                    ? 'var(--color-border-strong)'
                    : 'var(--color-border-subtle)',
                  color: active
                    ? 'var(--color-text-primary)'
                    : count > 0
                      ? 'var(--color-text-secondary)'
                      : 'var(--color-text-tertiary)',
                }}
              >
                {sp.label}
                {count > 0 ? ` (${count})` : ''}
              </button>
            );
          })}
        </div>

        {availableTags.length > 0 && (
          <div
            className="flex flex-wrap items-center gap-1.5 border-t pt-3"
            style={{ borderColor: 'var(--color-border-subtle)' }}
          >
            <span
              className="section-label mr-1 inline-flex items-center gap-1"
              style={{ color: 'var(--color-text-tertiary)' }}
            >
              <Tag size={12} />
              {t('workouts.tagsLabel')}
            </span>
            {availableTags.map(({ tag, count }) => {
              const active = selectedTag.toLowerCase() === tag.toLowerCase();
              return (
                <button
                  key={tag}
                  type="button"
                  onClick={() => setSelectedTag(active ? '' : tag)}
                  className="font-numeric cursor-pointer rounded-full border px-2.5 py-0.5 transition-colors"
                  style={{
                    fontSize: 'var(--font-size-label)',
                    backgroundColor: active
                      ? 'var(--color-bg-surface-subtle)'
                      : 'var(--color-bg-surface)',
                    borderColor: active
                      ? 'var(--color-border-strong)'
                      : 'var(--color-border-subtle)',
                    color: active ? 'var(--color-text-primary)' : 'var(--color-text-secondary)',
                  }}
                >
                  #{tag} ({count})
                </button>
              );
            })}
            {selectedTag && (
              <button
                type="button"
                onClick={() => setSelectedTag('')}
                className="ml-1 inline-flex cursor-pointer items-center gap-1"
                style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
              >
                <X size={11} />
                {t('common.clear')}
              </button>
            )}
          </div>
        )}
      </section>

      {/* Timeline list */}
      {sortedWorkouts.length === 0 ? (
        <EmptyState
          icon={<Dumbbell size={20} strokeWidth={1.6} />}
          title={t('workouts.emptyTitle', { days: timeframe })}
          description={t('workouts.emptyDesc')}
          action={
            <button
              type="button"
              onClick={openCreateForm}
              className="btn-primary inline-flex items-center gap-2 px-4 py-2 text-sm"
            >
              <Plus size={15} />
              {t('workouts.logWorkout')}
            </button>
          }
        />
      ) : filteredWorkouts.length === 0 ? (
        <div className="surface-card flex flex-col items-center justify-center px-6 py-10 text-center">
          <p
            className="font-medium"
            style={{ fontSize: 'var(--font-size-body)', color: 'var(--color-text-primary)' }}
          >
            {t('workouts.noMatchFilters')}
          </p>
          <button
            type="button"
            onClick={() => {
              setSelectedSport('all');
              setSelectedTag('');
            }}
            className="btn-secondary mt-3 px-4 py-1.5 text-xs"
          >
            {t('workouts.showAllWorkouts')}
          </button>
        </div>
      ) : (
        <section className="space-y-2.5" aria-label={t('workouts.listAria')}>
          {filteredWorkouts.map((wk) => {
            const durSec = workoutDurationSec(wk);
            const startDt = new Date(wk.start_ts);
            const dayIso = Number.isNaN(startDt.getTime()) ? null : toIsoDay(startDt);
            const totalZonePct = ZONE_BAR.reduce(
              (acc, z) => acc + (wk.zone_time_pct[z.key] ?? 0),
              0,
            );
            const summaryParts: string[] = [formatDurationSec(durSec)];
            if (isFiniteNumber(wk.calories_kcal)) {
              summaryParts.push(`${formatNumber(wk.calories_kcal, 0, intlLocale)} kcal`);
            }
            if (isFiniteNumber(wk.avg_hr)) {
              summaryParts.push(
                `HR ${formatNumber(wk.avg_hr, 0, intlLocale)}${isFiniteNumber(wk.peak_hr) ? `/${formatNumber(wk.peak_hr, 0, intlLocale)}` : ''} bpm`,
              );
            }
            if (isFiniteNumber(wk.srpe)) {
              summaryParts.push(`sRPE ${wk.srpe}/10`);
            }

            return (
              <button
                key={wk.workout_id}
                type="button"
                onClick={() => setDetailWorkoutId(wk.workout_id)}
                className="wh-activity-row cursor-pointer flex-col !items-stretch gap-3 !p-4 !pr-5"
              >
                <div className="flex items-center gap-3.5">
                  <span className="wh-activity-pill wh-activity-pill-strain">
                    {isFiniteNumber(wk.strain) ? formatNumber(wk.strain, 1, intlLocale) : '--'}
                  </span>

                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span
                        className="truncate font-bold uppercase"
                        style={{
                          fontSize: 'var(--font-size-caption)',
                          letterSpacing: '0.08em',
                          color: 'var(--color-text-primary)',
                        }}
                      >
                        {getSportLabel(wk.category, locale)}
                      </span>
                      {dayIso && (
                        <span
                          className="font-numeric"
                          style={{
                            fontSize: 'var(--font-size-label)',
                            color: 'var(--color-text-tertiary)',
                          }}
                        >
                          {formatDateMedium(dayIso, intlLocale)}
                        </span>
                      )}
                      {isFiniteNumber(wk.hrr_1min) && (
                        <span className="wh-pill-in-range font-numeric !py-0">
                          HRR 1′ {formatHrrDelta(wk.hrr_1min, 'bpm', intlLocale)}
                        </span>
                      )}
                    </div>
                    <div
                      className="font-numeric mt-0.5 truncate"
                      style={{
                        fontSize: 'var(--font-size-caption)',
                        color: 'var(--color-text-secondary)',
                      }}
                    >
                      {summaryParts.join(' · ')}
                    </div>
                  </div>

                  <div className="hidden shrink-0 items-center gap-5 text-right sm:flex">
                    <div>
                      <div
                        className="section-label"
                        style={{ fontSize: '10px', color: 'var(--color-text-tertiary)' }}
                      >
                        TRIMP
                      </div>
                      <div
                        className="font-numeric font-bold"
                        style={{
                          fontSize: 'var(--font-size-body)',
                          color: 'var(--color-text-primary)',
                        }}
                      >
                        {formatNumber(wk.trimp, 0, intlLocale)}
                      </div>
                    </div>
                    <div>
                      <div
                        className="section-label"
                        style={{ fontSize: '10px', color: 'var(--color-text-tertiary)' }}
                      >
                        {t('workouts.hybridShort')}
                      </div>
                      <div
                        className="font-numeric font-bold"
                        style={{
                          fontSize: 'var(--font-size-body)',
                          color: 'var(--color-text-primary)',
                        }}
                      >
                        {formatNumber(wk.hybrid_load, 0, intlLocale)}
                      </div>
                    </div>
                  </div>

                  <div
                    className="font-numeric shrink-0 text-right"
                    style={{
                      fontSize: 'var(--font-size-caption)',
                      color: 'var(--color-text-secondary)',
                    }}
                  >
                    {formatTime24(wk.start_ts, intlLocale)} – {formatTime24(wk.end_ts, intlLocale)}
                  </div>
                </div>

                {/* Compact Z1-Z5 mini bar + Tags */}
                {(totalZonePct > 0 || wk.tags.length > 0) && (
                  <div
                    className="flex flex-wrap items-center justify-between gap-3 border-t pt-2.5"
                    style={{ borderColor: 'var(--color-border-subtle)' }}
                  >
                    {totalZonePct > 0 ? (
                      <div className="min-w-[180px] flex-1 max-w-sm space-y-1">
                        <div
                          className="flex h-1.5 w-full overflow-hidden rounded-full"
                          style={{ backgroundColor: 'var(--ring-track-color)' }}
                        >
                          {ZONE_BAR.map((z) => {
                            const pct = wk.zone_time_pct[z.key] ?? 0;
                            if (pct <= 0) return null;
                            return (
                              <div
                                key={z.key}
                                title={`${z.label}: ${formatPct(pct, 0, intlLocale)}`}
                                style={{ width: `${pct}%`, backgroundColor: z.color }}
                              />
                            );
                          })}
                        </div>
                        <div className="flex justify-between">
                          {ZONE_BAR.map((z) => (
                            <span
                              key={z.key}
                              className="font-numeric"
                              style={{ fontSize: '10px', color: 'var(--color-text-tertiary)' }}
                            >
                              {z.label} {formatPct(wk.zone_time_pct[z.key] ?? 0, 0, intlLocale)}
                            </span>
                          ))}
                        </div>
                      </div>
                    ) : (
                      <div />
                    )}

                    {wk.tags.length > 0 && (
                      <div className="flex flex-wrap gap-1.5">
                        {wk.tags.map((tag) => (
                          <span
                            key={tag}
                            className="rounded-full border px-2 py-0.5"
                            style={{
                              fontSize: 'var(--font-size-label)',
                              backgroundColor: 'var(--color-bg-surface)',
                              borderColor: 'var(--color-border-subtle)',
                              color: 'var(--color-text-secondary)',
                            }}
                          >
                            #{tag}
                          </span>
                        ))}
                      </div>
                    )}
                  </div>
                )}

                <span
                  aria-hidden="true"
                  className="wh-activity-edge"
                  style={{ backgroundColor: 'var(--color-pillar-strain)' }}
                />
              </button>
            );
          })}
        </section>
      )}

      <HowToReadAccordion metricIds={WORKOUTS_GUIDE_IDS} title={t('workouts.howToReadLoad')} />

      <WorkoutFormDrawer
        open={formOpen}
        deviceId={deviceId}
        initialWorkout={editingWorkout}
        onClose={() => {
          setFormOpen(false);
          setEditingWorkout(null);
        }}
        onSaved={handleSaved}
      />

      <WorkoutDetailDrawer
        workout={activeDetailWorkout}
        deviceId={deviceId}
        onClose={() => setDetailWorkoutId(null)}
        onEdit={openEditForm}
        onDeleted={handleDeleted}
        onOpenGuide={onOpenGuide}
      />
    </div>
  );
}
