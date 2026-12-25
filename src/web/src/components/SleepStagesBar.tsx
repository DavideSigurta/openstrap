import { formatDurationMin, formatPct, isFiniteNumber } from '../lib/format';
import { useI18n } from '../lib/i18n';

interface SleepStagesBarProps {
  deepMin: number | null | undefined;
  remMin: number | null | undefined;
  lightMin: number | null | undefined;
  wakeMin: number | null | undefined;
  unknownMin?: number | null | undefined;
  compact?: boolean;
}

export function SleepStagesBar({
  deepMin,
  remMin,
  lightMin,
  wakeMin,
  unknownMin,
  compact = false,
}: SleepStagesBarProps) {
  const { intlLocale, t } = useI18n();
  const deep = isFiniteNumber(deepMin) ? Math.max(0, deepMin) : 0;
  const rem = isFiniteNumber(remMin) ? Math.max(0, remMin) : 0;
  const light = isFiniteNumber(lightMin) ? Math.max(0, lightMin) : 0;
  const wake = isFiniteNumber(wakeMin) ? Math.max(0, wakeMin) : 0;
  const unknown = isFiniteNumber(unknownMin) ? Math.max(0, unknownMin) : 0;

  const total = deep + rem + light + wake + unknown;

  if (total <= 0) {
    return (
      <div
        className="h-2 w-full rounded-full"
        style={{ backgroundColor: 'var(--ring-track-color)' }}
      />
    );
  }

  // Stage order: Awake, Light, REM, Deep (plus Missing signal if present)
  const segments = [
    { key: 'wake', label: t('sleep.stageWake'), min: wake, color: 'var(--color-sleep-wake)' },
    { key: 'light', label: t('sleep.stageLight'), min: light, color: 'var(--color-sleep-light)' },
    { key: 'rem', label: t('sleep.stageRem'), min: rem, color: 'var(--color-sleep-rem)' },
    { key: 'deep', label: t('sleep.stageDeep'), min: deep, color: 'var(--color-sleep-deep)' },
    ...(unknown > 0
      ? [{ key: 'unknown', label: t('sleep.stageUnknown'), min: unknown, color: 'var(--color-sleep-unknown)' }]
      : []),
  ];

  if (compact) {
    return (
      <div
        className="flex w-full overflow-hidden rounded-full"
        style={{
          height: '6px',
          backgroundColor: 'var(--ring-track-color)',
        }}
      >
        {segments.map((seg) => {
          const pct = (seg.min / total) * 100;
          if (pct <= 0) return null;
          return (
            <div
              key={seg.key}
              title={`${seg.label}: ${formatDurationMin(seg.min)} (${formatPct(pct, 0, intlLocale)})`}
              style={{
                width: `${pct}%`,
                backgroundColor: seg.color,
              }}
            />
          );
        })}
      </div>
    );
  }

  // Horizontal rounded stage breakdown bars
  return (
    <div className="space-y-3.5">
      {segments.map((seg) => {
        const pct = (seg.min / total) * 100;
        return (
          <div key={seg.key} className="space-y-1.5">
            <div className="flex items-baseline justify-between gap-3">
              <div className="flex items-center gap-2 min-w-0">
                <span
                  className="h-2 w-2 shrink-0 rounded-full"
                  style={{ backgroundColor: seg.color }}
                />
                <span className="section-label truncate">{seg.label}</span>
              </div>
              <div className="font-numeric flex items-baseline gap-2 shrink-0">
                <span
                  className="font-bold"
                  style={{
                    fontSize: 'var(--font-size-body)',
                    color: 'var(--color-text-primary)',
                  }}
                >
                  {formatDurationMin(seg.min)}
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
                  backgroundColor: seg.color,
                }}
              />
            </div>
          </div>
        );
      })}
    </div>
  );
}
