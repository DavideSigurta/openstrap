import type { ReactNode } from 'react';

interface EmptyStateProps {
  icon?: ReactNode;
  title: string;
  description: string;
  dashed?: boolean;
  action?: ReactNode;
}

export function EmptyState({
  icon,
  title,
  description,
  dashed = false,
  action,
}: EmptyStateProps) {
  return (
    <div
      className={`flex flex-col items-center justify-center px-6 py-12 text-center ${
        dashed ? 'surface-dashed' : 'surface-card'
      }`}
    >
      {icon && (
        <div
          className="mb-3 flex h-11 w-11 items-center justify-center rounded-full"
          style={{
            backgroundColor: 'var(--color-bg-surface-elevated)',
            color: 'var(--color-text-secondary)',
            border: '1px solid var(--color-border-subtle)',
          }}
        >
          {icon}
        </div>
      )}
      <h3
        className="font-semibold"
        style={{
          fontSize: 'var(--font-size-subtitle)',
          color: 'var(--color-text-primary)',
        }}
      >
        {title}
      </h3>
      <p
        className="mt-2 max-w-md"
        style={{
          fontSize: 'var(--font-size-body)',
          color: 'var(--color-text-secondary)',
        }}
      >
        {description}
      </p>
      {action && <div className="mt-5">{action}</div>}
    </div>
  );
}
