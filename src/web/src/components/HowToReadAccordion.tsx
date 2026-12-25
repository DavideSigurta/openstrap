import { ChevronDown, ChevronUp } from 'lucide-react';
import { useState } from 'react';
import { getGlossaryEntry, type MetricGlossaryId } from '../lib/glossary';
import { useI18n } from '../lib/i18n';

interface HowToReadAccordionProps {
  metricIds: MetricGlossaryId[];
  title?: string;
  defaultOpen?: boolean;
}

export function HowToReadAccordion({
  metricIds,
  title,
  defaultOpen = false,
}: HowToReadAccordionProps) {
  const { locale, t } = useI18n();
  const [open, setOpen] = useState(defaultOpen);

  if (metricIds.length === 0) return null;

  const resolvedTitle = title ?? t('common.howToRead');

  return (
    <div className="surface-card">
      <button
        type="button"
        onClick={() => setOpen((prev) => !prev)}
        aria-expanded={open}
        className="flex w-full cursor-pointer items-center justify-between px-4 py-3 text-left transition-colors"
      >
        <span
          className="font-medium"
          style={{
            fontSize: 'var(--font-size-body)',
            color: 'var(--color-text-primary)',
          }}
        >
          {resolvedTitle}
        </span>
        <span style={{ color: 'var(--color-text-secondary)' }}>
          {open ? <ChevronUp size={16} /> : <ChevronDown size={16} />}
        </span>
      </button>

      {open && (
        <div
          className="space-y-4 border-t px-4 py-4"
          style={{ borderColor: 'var(--color-border-subtle)' }}
        >
          {metricIds.map((id) => {
            const entry = getGlossaryEntry(id, locale);
            return (
              <div key={id} className="space-y-2">
                <div className="flex items-baseline justify-between gap-2">
                  <h4
                    className="font-semibold"
                    style={{
                      fontSize: 'var(--font-size-body)',
                      color: 'var(--color-text-primary)',
                    }}
                  >
                    {entry.title}
                  </h4>
                  {entry.unit && (
                    <span
                      className="font-numeric"
                      style={{
                        fontSize: 'var(--font-size-label)',
                        color: 'var(--color-text-tertiary)',
                      }}
                    >
                      {entry.unit}
                    </span>
                  )}
                </div>

                <dl className="space-y-1.5" style={{ fontSize: 'var(--font-size-caption)' }}>
                  <div>
                    <dt
                      className="inline font-semibold"
                      style={{ color: 'var(--color-text-primary)' }}
                    >
                      {t('common.whatIs')}:{' '}
                    </dt>
                    <dd className="inline" style={{ color: 'var(--color-text-secondary)' }}>
                      {entry.whatIs}
                    </dd>
                  </div>
                  <div>
                    <dt
                      className="inline font-semibold"
                      style={{ color: 'var(--color-text-primary)' }}
                    >
                      {t('common.howToInterpret')}:{' '}
                    </dt>
                    <dd className="inline" style={{ color: 'var(--color-text-secondary)' }}>
                      {entry.howToRead}
                    </dd>
                  </div>
                  <div>
                    <dt
                      className="inline font-semibold"
                      style={{ color: 'var(--color-text-primary)' }}
                    >
                      {t('common.whenToCare')}:{' '}
                    </dt>
                    <dd className="inline" style={{ color: 'var(--color-text-secondary)' }}>
                      {entry.whenToCare}
                    </dd>
                  </div>
                </dl>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
