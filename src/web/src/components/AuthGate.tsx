import { Lock } from 'lucide-react';
import { useState, type FormEvent } from 'react';
import { ApiError, api } from '../api/client';
import type { AuthMeResponse } from '../api/types';
import { useI18n } from '../lib/i18n';

interface AuthGateProps {
  onAuthenticated: (auth: AuthMeResponse) => void;
}

export function AuthGate({ onAuthenticated }: AuthGateProps) {
  const { t } = useI18n();
  const [token, setToken] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (ev: FormEvent) => {
    ev.preventDefault();
    const trimmed = token.trim();
    if (!trimmed) {
      setError(t('auth.errEmpty'));
      return;
    }

    setSubmitting(true);
    setError(null);
    try {
      await api.createSession(trimmed);
      setToken('');
      const me = await api.authMe();
      onAuthenticated(me);
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.status === 401) {
          setError(t('auth.errInvalid'));
        } else if (err.status === 0) {
          setError(t('auth.errOffline'));
        } else {
          setError(err.detail);
        }
      } else {
        setError(t('auth.errGeneric'));
      }
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="surface-canvas flex min-h-screen items-center justify-center px-4 py-12">
      <div className="surface-card w-full max-w-sm p-8">
        <div className="mb-6 flex items-center gap-3">
          <div
            className="flex h-9 w-9 items-center justify-center rounded-lg"
            style={{
              backgroundColor: 'var(--color-bg-surface-elevated)',
              border: '1px solid var(--color-border-strong)',
              color: 'var(--color-text-primary)',
            }}
          >
            <Lock size={16} strokeWidth={1.8} />
          </div>
          <div>
            <div
              className="font-bold tracking-wider uppercase"
              style={{
                fontSize: 'var(--font-size-body)',
                letterSpacing: 'var(--letter-spacing-label)',
                color: 'var(--color-text-primary)',
              }}
            >
              OpenStrap
            </div>
            <p
              style={{
                fontSize: 'var(--font-size-caption)',
                color: 'var(--color-text-secondary)',
              }}
            >
              {t('auth.brandSubtitle')}
            </p>
          </div>
        </div>

        <h1
          className="font-semibold"
          style={{
            fontSize: 'var(--font-size-title)',
            color: 'var(--color-text-primary)',
          }}
        >
          {t('auth.title')}
        </h1>
        <p
          className="mt-1.5"
          style={{
            fontSize: 'var(--font-size-caption)',
            color: 'var(--color-text-secondary)',
          }}
        >
          {t('auth.description')}
        </p>

        <form onSubmit={handleSubmit} className="mt-6 space-y-4">
          <div>
            <label
              htmlFor="auth-token-input"
              className="section-label mb-2 block"
            >
              {t('auth.tokenLabel')}
            </label>
            <input
              id="auth-token-input"
              type="password"
              autoComplete="current-password"
              autoFocus
              value={token}
              onChange={(ev) => setToken(ev.target.value)}
              placeholder={t('auth.tokenPlaceholder')}
              disabled={submitting}
              className="input-dark w-full"
            />
          </div>

          {error && (
            <div
              role="alert"
              className="rounded-lg px-3 py-2.5"
              style={{
                fontSize: 'var(--font-size-caption)',
                backgroundColor: 'var(--color-recovery-low-bg)',
                color: 'var(--color-recovery-low)',
              }}
            >
              {error}
            </div>
          )}

          <button
            type="submit"
            disabled={submitting || !token.trim()}
            className="btn-primary w-full px-4 py-2.5"
          >
            {submitting ? t('auth.submitting') : t('auth.submit')}
          </button>
        </form>
      </div>
    </div>
  );
}
