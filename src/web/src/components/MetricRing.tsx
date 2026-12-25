interface MetricRingProps {
  label: string;
  valueText: string;
  sublabel?: string;
  progress: number | null; // 0..1
  colorCssVar: string;
  calibrating?: boolean;
  compact?: boolean;
  size?: number;
  strokeWidth?: number;
  infoSlot?: React.ReactNode;
}

export function MetricRing({
  label,
  valueText,
  sublabel,
  progress,
  colorCssVar,
  calibrating = false,
  compact = false,
  size,
  strokeWidth,
  infoSlot,
}: MetricRingProps) {
  const resolvedSize = size ?? (compact ? 96 : 138);
  const resolvedStroke = strokeWidth ?? (compact ? 5 : 8);
  const radius = (resolvedSize - resolvedStroke) / 2;
  const circumference = 2 * Math.PI * radius;
  const clamped =
    progress !== null && Number.isFinite(progress) ? Math.max(0, Math.min(1, progress)) : 0;
  const dashOffset = circumference * (1 - clamped);
  const center = resolvedSize / 2;

  return (
    <div className="flex flex-col items-center text-center">
      <div
        className="relative flex items-center justify-center"
        style={{ width: resolvedSize, height: resolvedSize }}
        role="img"
        aria-label={sublabel ? `${label}: ${valueText}. ${sublabel}` : `${label}: ${valueText}`}
      >
        <svg
          width={resolvedSize}
          height={resolvedSize}
          viewBox={`0 0 ${resolvedSize} ${resolvedSize}`}
          className="block"
        >
          {/* Base track */}
          <circle
            cx={center}
            cy={center}
            r={radius}
            fill="none"
            stroke={calibrating ? 'var(--color-recovery-calibrating)' : 'var(--ring-track-color)'}
            strokeWidth={resolvedStroke}
            strokeDasharray={calibrating ? '5 5' : undefined}
            strokeOpacity={calibrating ? 0.5 : 1}
          />
          {/* Progress arc */}
          {!calibrating && progress !== null && clamped > 0 && (
            <circle
              cx={center}
              cy={center}
              r={radius}
              fill="none"
              stroke={colorCssVar}
              strokeWidth={resolvedStroke}
              strokeLinecap="round"
              strokeDasharray={circumference}
              strokeDashoffset={dashOffset}
              transform={`rotate(-90 ${center} ${center})`}
            />
          )}
        </svg>

        <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center px-3">
          <span
            className="font-numeric"
            style={{
              fontSize: compact ? 'var(--font-size-metric)' : 'var(--font-size-kpi)',
              fontWeight: 'var(--font-weight-bold)',
              lineHeight: 'var(--line-height-tight)',
              letterSpacing: 'var(--letter-spacing-tight)',
              color: calibrating ? 'var(--color-text-secondary)' : 'var(--color-text-primary)',
            }}
          >
            {valueText}
          </span>
        </div>
      </div>

      {/* Uppercase +0.10em label underneath */}
      <div className="mt-3 flex items-center justify-center gap-1.5">
        <span className="section-label">{label}</span>
        {infoSlot}
      </div>

      {sublabel && (
        <p
          className="tabular-nums mt-1 max-w-[190px]"
          style={{
            fontSize: 'var(--font-size-caption)',
            color: 'var(--color-text-tertiary)',
          }}
        >
          {sublabel}
        </p>
      )}
    </div>
  );
}
