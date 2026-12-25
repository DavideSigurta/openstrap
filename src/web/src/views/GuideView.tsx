import { Search } from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';
import {
  getGlossaryCategoryLabels,
  getMetricGlossary,
  type MetricGlossaryCategory,
  type MetricGlossaryId,
} from '../lib/glossary';
import { useI18n } from '../lib/i18n';

interface GuideViewProps {
  focusedMetricId?: MetricGlossaryId | null;
  onClearFocus?: () => void;
}

export function GuideView({ focusedMetricId, onClearFocus }: GuideViewProps) {
  const { locale, t } = useI18n();
  const [category, setCategory] = useState<'all' | MetricGlossaryCategory>('all');
  const [query, setQuery] = useState('');

  const categoryLabels = getGlossaryCategoryLabels(locale);
  const glossary = getMetricGlossary(locale);

  const categories: Array<{ key: 'all' | MetricGlossaryCategory; label: string }> = [
    { key: 'all', label: t('common.all') },
    { key: 'readiness', label: categoryLabels.readiness },
    { key: 'load', label: categoryLabels.load },
    { key: 'sleep', label: categoryLabels.sleep },
    { key: 'baseline', label: categoryLabels.baseline },
  ];

  useEffect(() => {
    if (!focusedMetricId) return;
    setCategory('all');
    setQuery('');
    const timer = window.setTimeout(() => {
      const el = document.getElementById(`guide-${focusedMetricId}`);
      if (el) {
        el.scrollIntoView({ behavior: 'smooth', block: 'center' });
      }
    }, 60);
    return () => window.clearTimeout(timer);
  }, [focusedMetricId]);

  const entries = useMemo(() => {
    const q = query.trim().toLowerCase();
    return glossary.filter((entry) => {
      if (category !== 'all' && entry.category !== category) return false;
      if (!q) return true;
      return (
        entry.title.toLowerCase().includes(q) ||
        entry.tooltip.toLowerCase().includes(q) ||
        entry.whatIs.toLowerCase().includes(q) ||
        entry.howToRead.toLowerCase().includes(q) ||
        entry.whenToCare.toLowerCase().includes(q)
      );
    });
  }, [category, query, glossary]);

  return (
    <div className="space-y-6">
      {/* Filter & search bar */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap gap-1.5">
          {categories.map((cat) => {
            const active = category === cat.key;
            return (
              <button
                key={cat.key}
                type="button"
                onClick={() => {
                  setCategory(cat.key);
                  onClearFocus?.();
                }}
                className="cursor-pointer rounded-full border px-3 py-1 font-medium transition-colors"
                style={{
                  fontSize: 'var(--font-size-caption)',
                  backgroundColor: active
                    ? 'var(--color-bg-surface-subtle)'
                    : 'var(--color-bg-surface)',
                  borderColor: active
                    ? 'var(--color-border-strong)'
                    : 'var(--color-border-subtle)',
                  color: active ? 'var(--color-text-primary)' : 'var(--color-text-secondary)',
                }}
              >
                {cat.label}
              </button>
            );
          })}
        </div>

        <div className="relative w-full sm:w-64">
          <Search
            size={14}
            className="pointer-events-none absolute top-1/2 left-3 -translate-y-1/2"
            style={{ color: 'var(--color-text-tertiary)' }}
          />
          <input
            type="search"
            value={query}
            onChange={(ev) => setQuery(ev.target.value)}
            placeholder={t('guide.searchPlaceholder')}
            aria-label={t('guide.searchAria')}
            className="input-dark w-full pl-8 text-xs"
          />
        </div>
      </div>

      {/* Glossary cards */}
      {entries.length === 0 ? (
        <div
          className="surface-card p-8 text-center"
          style={{ color: 'var(--color-text-secondary)' }}
        >
          {t('guide.noMatches')}
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          {entries.map((entry) => {
            const isFocused = focusedMetricId === entry.id;
            return (
              <article
                key={entry.id}
                id={`guide-${entry.id}`}
                className="surface-card p-5 transition-colors"
                style={{
                  borderColor: isFocused
                    ? 'var(--color-accent-teal-border)'
                    : 'var(--color-border-subtle)',
                  backgroundColor: isFocused
                    ? 'var(--color-bg-surface-elevated)'
                    : 'var(--color-bg-surface)',
                }}
              >
                <div className="flex items-start justify-between gap-3">
                  <div>
                    <div
                      className="section-label"
                      style={{ color: 'var(--color-text-tertiary)' }}
                    >
                      {categoryLabels[entry.category]}
                    </div>
                    <h2
                      className="mt-1 font-semibold"
                      style={{
                        fontSize: 'var(--font-size-subtitle)',
                        color: 'var(--color-text-primary)',
                      }}
                    >
                      {entry.title}
                    </h2>
                  </div>
                  {entry.unit && (
                    <span
                      className="font-numeric shrink-0 rounded-full border px-2.5 py-0.5"
                      style={{
                        fontSize: 'var(--font-size-label)',
                        backgroundColor: 'var(--color-bg-surface-elevated)',
                        borderColor: 'var(--color-border-subtle)',
                        color: 'var(--color-text-secondary)',
                      }}
                    >
                      {entry.unit}
                    </span>
                  )}
                </div>

                <p
                  className="mt-2"
                  style={{
                    fontSize: 'var(--font-size-body)',
                    color: 'var(--color-text-secondary)',
                  }}
                >
                  {entry.tooltip}
                </p>

                <dl
                  className="mt-4 space-y-2.5 border-t pt-4"
                  style={{
                    borderColor: 'var(--color-border-subtle)',
                    fontSize: 'var(--font-size-caption)',
                  }}
                >
                  <div>
                    <dt className="font-semibold" style={{ color: 'var(--color-text-primary)' }}>
                      {t('common.whatIs')}
                    </dt>
                    <dd className="mt-0.5" style={{ color: 'var(--color-text-secondary)' }}>
                      {entry.whatIs}
                    </dd>
                  </div>
                  <div>
                    <dt className="font-semibold" style={{ color: 'var(--color-text-primary)' }}>
                      {t('common.howToInterpret')}
                    </dt>
                    <dd className="mt-0.5" style={{ color: 'var(--color-text-secondary)' }}>
                      {entry.howToRead}
                    </dd>
                  </div>
                  <div>
                    <dt className="font-semibold" style={{ color: 'var(--color-text-primary)' }}>
                      {t('common.whenToCare')}
                    </dt>
                    <dd className="mt-0.5" style={{ color: 'var(--color-text-secondary)' }}>
                      {entry.whenToCare}
                    </dd>
                  </div>
                </dl>
              </article>
            );
          })}
        </div>
      )}
    </div>
  );
}
