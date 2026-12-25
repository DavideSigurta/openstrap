type StatusTone = 'teal' | 'high' | 'mid' | 'low' | 'calibrating' | 'neutral';

interface StatusPillProps {
  label: string;
  tone?: StatusTone;
}

function resolveToneStyles(tone: StatusTone): { bg: string; fg: string; border: string } {
  switch (tone) {
    case 'teal':
      return {
        bg: 'var(--color-accent-teal-soft)',
        fg: 'var(--color-accent-teal)',
        border: 'var(--color-accent-teal-border)',
      };
    case 'high':
      return {
        bg: 'var(--color-recovery-high-bg)',
        fg: 'var(--color-recovery-high)',
        border: 'rgba(22, 236, 6, 0.24)',
      };
    case 'mid':
      return {
        bg: 'var(--color-recovery-mid-bg)',
        fg: 'var(--color-recovery-mid)',
        border: 'rgba(255, 222, 0, 0.24)',
      };
    case 'low':
      return {
        bg: 'var(--color-recovery-low-bg)',
        fg: 'var(--color-recovery-low)',
        border: 'rgba(255, 0, 38, 0.26)',
      };
    case 'calibrating':
      return {
        bg: 'var(--color-recovery-calibrating-bg)',
        fg: 'var(--color-text-secondary)',
        border: 'var(--color-border-default)',
      };
    default:
      return {
        bg: 'var(--color-bg-surface-elevated)',
        fg: 'var(--color-text-secondary)',
        border: 'var(--color-border-default)',
      };
  }
}

export function StatusPill({ label, tone = 'neutral' }: StatusPillProps) {
  const styles = resolveToneStyles(tone);
  return (
    <span
      className="tabular-nums inline-flex items-center rounded-full px-2.5 py-0.5 font-semibold"
      style={{
        fontSize: 'var(--font-size-label)',
        letterSpacing: '0.02em',
        backgroundColor: styles.bg,
        color: styles.fg,
        border: `1px solid ${styles.border}`,
      }}
    >
      {label}
    </span>
  );
}
