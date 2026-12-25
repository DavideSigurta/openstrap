import { Info } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { getGlossaryEntry, type MetricGlossaryId } from '../lib/glossary';
import { useI18n } from '../lib/i18n';

interface MetricInfoPopoverProps {
  metricId: MetricGlossaryId;
  onOpenGuide?: (metricId: MetricGlossaryId) => void;
  align?: 'left' | 'right';
}

export function MetricInfoPopover({
  metricId,
  onOpenGuide,
  align = 'left',
}: MetricInfoPopoverProps) {
  const { locale, t } = useI18n();
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLSpanElement | null>(null);
  const entry = getGlossaryEntry(metricId, locale);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (ev: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(ev.target as Node)) {
        setOpen(false);
      }
    };
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === 'Escape') setOpen(false);
    };
    document.addEventListener('mousedown', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [open]);

  return (
    <span
      ref={rootRef}
      className="relative inline-flex items-center"
      onClick={(ev) => ev.stopPropagation()}
    >
      <button
        type="button"
        aria-label={t('common.infoAbout', { title: entry.title })}
        aria-expanded={open}
        onClick={(ev) => {
          ev.stopPropagation();
          setOpen((v) => !v);
        }}
        className="inline-flex h-5 w-5 cursor-pointer items-center justify-center rounded-full transition-colors"
        style={{
          color: open ? 'var(--color-text-primary)' : 'var(--color-text-tertiary)',
        }}
      >
        <Info size={13} strokeWidth={1.8} />
      </button>

      {open && (
        <div
          role="dialog"
          aria-label={entry.title}
          className={`surface-elevated absolute top-full z-40 mt-2 w-72 p-3.5 text-left ${
            align === 'right' ? 'right-0' : 'left-0'
          }`}
        >
          <div className="flex items-baseline justify-between gap-2">
            <span
              className="font-semibold"
              style={{
                fontSize: 'var(--font-size-caption)',
                color: 'var(--color-text-primary)',
              }}
            >
              {entry.title}
            </span>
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
          <p
            className="mt-1.5"
            style={{
              fontSize: 'var(--font-size-caption)',
              lineHeight: 'var(--line-height-snug)',
              color: 'var(--color-text-secondary)',
            }}
          >
            {entry.tooltip}
          </p>
          {onOpenGuide && (
            <button
              type="button"
              onClick={() => {
                setOpen(false);
                onOpenGuide(metricId);
              }}
              className="mt-2.5 inline-flex items-center gap-1 font-medium transition-opacity hover:opacity-80"
              style={{
                fontSize: 'var(--font-size-caption)',
                color: 'var(--color-text-primary)',
              }}
            >
              {t('common.openInGuide')}
            </button>
          )}
        </div>
      )}
    </span>
  );
}
