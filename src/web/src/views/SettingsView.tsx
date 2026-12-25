import { Battery, Check, Cpu, Globe, LogOut, Shield, User } from 'lucide-react';
import { useEffect, useState, type FormEvent } from 'react';
import { ApiError, api } from '../api/client';
import type {
  AuthMeResponse,
  DeviceSummaryResponse,
  UserProfileRequest,
  UserProfileResponse,
} from '../api/types';
import { StatusPill } from '../components/StatusPill';
import {
  formatDateMedium,
  formatDateTime24,
  formatDurationMin,
  formatNumber,
  formatPct,
  isFiniteNumber,
  toIsoDay,
} from '../lib/format';
import { useI18n, type Locale, type TranslationKey } from '../lib/i18n';

interface SettingsViewProps {
  device: DeviceSummaryResponse | null;
  auth: AuthMeResponse;
  onProfileSaved: () => void;
  onLoggedOut: () => void;
}

interface ProfileFormState {
  effective_from: string;
  hrmax_override: string;
  sleep_target_min: string;
  height_cm: string;
  weight_kg: string;
  birth_date: string;
  sex: string;
  notes: string;
}

const LANGUAGES: ReadonlyArray<{ code: Locale; label: string }> = [
  { code: 'en', label: 'EN' },
  { code: 'it', label: 'IT' },
];

function defaultForm(): ProfileFormState {
  return {
    effective_from: toIsoDay(new Date()),
    hrmax_override: '',
    sleep_target_min: '450',
    height_cm: '',
    weight_kg: '',
    birth_date: '',
    sex: '',
    notes: '',
  };
}

function profileToForm(p: UserProfileResponse): ProfileFormState {
  return {
    effective_from: toIsoDay(new Date()),
    hrmax_override: isFiniteNumber(p.hrmax_override) ? String(p.hrmax_override) : '',
    sleep_target_min: String(p.sleep_target_min),
    height_cm: isFiniteNumber(p.height_cm) ? String(p.height_cm) : '',
    weight_kg: isFiniteNumber(p.weight_kg) ? String(p.weight_kg) : '',
    birth_date: p.birth_date ?? '',
    sex: p.sex ?? '',
    notes: p.notes ?? '',
  };
}

function authMethodLabel(
  method: AuthMeResponse['auth_method'],
  t: (key: TranslationKey) => string,
): string {
  switch (method) {
    case 'tailscale':
      return t('settings.authTailscale');
    case 'cookie':
      return t('settings.authCookie');
    case 'bearer':
      return t('settings.authBearer');
  }
}

export function SettingsView({
  device,
  auth,
  onProfileSaved,
  onLoggedOut,
}: SettingsViewProps) {
  const { locale, setLocale, intlLocale, t } = useI18n();
  const [form, setForm] = useState<ProfileFormState>(defaultForm);
  const [history, setHistory] = useState<UserProfileResponse[]>([]);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [loggingOut, setLoggingOut] = useState(false);
  const [feedback, setFeedback] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null);

  const deviceId = device?.device_id ?? null;
  const rawWristDataLabel = device?.latest_hr_ts
    ? formatDateTime24(device.latest_hr_ts, intlLocale)
    : null;
  const wristDataLabel =
    rawWristDataLabel && rawWristDataLabel !== '--' ? rawWristDataLabel : '—';
  const rawAppSendLabel = device?.latest_batch_received_at
    ? formatDateTime24(device.latest_batch_received_at, intlLocale)
    : null;
  const appSendLabel =
    rawAppSendLabel && rawAppSendLabel !== '--' ? rawAppSendLabel : null;

  useEffect(() => {
    if (!deviceId) {
      setHistory([]);
      return;
    }
    const controller = new AbortController();
    setLoading(true);
    setFeedback(null);
    Promise.all([
      api.getProfile(deviceId, controller.signal),
      api.getProfileHistory(deviceId, 50, controller.signal),
    ])
      .then(([profile, hist]) => {
        if (profile) {
          setForm(profileToForm(profile));
        } else {
          setForm(defaultForm());
        }
        setHistory(hist.items);
      })
      .catch((err) => {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        setFeedback({ kind: 'err', text: t('settings.errLoadProfile') });
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });

    return () => controller.abort();
  }, [deviceId, t]);

  const parseOptionalFloat = (raw: string): number | null => {
    const cleaned = raw.trim().replace(',', '.');
    if (!cleaned) return null;
    const n = Number(cleaned);
    return Number.isFinite(n) ? n : null;
  };

  const handleSubmit = async (ev: FormEvent) => {
    ev.preventDefault();
    if (!deviceId) return;

    const sleepTarget = Math.round(Number(form.sleep_target_min));
    if (!Number.isFinite(sleepTarget) || sleepTarget < 240 || sleepTarget > 720) {
      setFeedback({
        kind: 'err',
        text: t('settings.errSleepTarget'),
      });
      return;
    }

    const hrmax = parseOptionalFloat(form.hrmax_override);
    if (hrmax !== null && (hrmax <= 0 || hrmax > 260)) {
      setFeedback({
        kind: 'err',
        text: t('settings.errHrmax'),
      });
      return;
    }

    const height = parseOptionalFloat(form.height_cm);
    if (height !== null && (height <= 0 || height >= 300)) {
      setFeedback({ kind: 'err', text: t('settings.errHeight') });
      return;
    }

    const weight = parseOptionalFloat(form.weight_kg);
    if (weight !== null && (weight <= 0 || weight >= 500)) {
      setFeedback({ kind: 'err', text: t('settings.errWeight') });
      return;
    }

    const payload: UserProfileRequest = {
      device_id: deviceId,
      effective_from: form.effective_from || toIsoDay(new Date()),
      sleep_target_min: sleepTarget,
      hrmax_override: hrmax,
      height_cm: height,
      weight_kg: weight,
      birth_date: form.birth_date.trim() || null,
      sex: form.sex.trim() || null,
      notes: form.notes.trim() || null,
    };

    setSaving(true);
    setFeedback(null);
    try {
      await api.upsertProfile(payload);
      const hist = await api.getProfileHistory(deviceId, 50);
      setHistory(hist.items);
      setFeedback({ kind: 'ok', text: t('settings.profileSaved') });
      onProfileSaved();
    } catch (err) {
      const msg = err instanceof ApiError ? err.detail : t('settings.errSave');
      setFeedback({ kind: 'err', text: msg });
    } finally {
      setSaving(false);
    }
  };

  const handleLogout = async () => {
    setLoggingOut(true);
    try {
      await api.logout();
    } finally {
      setLoggingOut(false);
      onLoggedOut();
    }
  };

  const previewSleepTarget = Number(form.sleep_target_min);

  return (
    <div className="space-y-6">
      {/* Section 0: Interface Language */}
      <section className="surface-card p-6">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div className="flex items-center gap-2.5">
            <Globe size={16} style={{ color: 'var(--color-text-secondary)' }} />
            <div>
              <h2
                className="font-semibold"
                style={{
                  fontSize: 'var(--font-size-subtitle)',
                  color: 'var(--color-text-primary)',
                }}
              >
                {t('settings.langTitle')}
              </h2>
              <p
                style={{
                  fontSize: 'var(--font-size-caption)',
                  color: 'var(--color-text-secondary)',
                }}
              >
                {t('settings.langDesc')}
              </p>
            </div>
          </div>

          <div
            role="group"
            aria-label={t('settings.langAria')}
            className="inline-flex rounded-lg border p-0.5"
            style={{
              backgroundColor: 'var(--color-bg-surface-elevated)',
              borderColor: 'var(--color-border-subtle)',
            }}
          >
            {LANGUAGES.map((lang) => {
              const active = locale === lang.code;
              return (
                <button
                  key={lang.code}
                  type="button"
                  aria-pressed={active}
                  onClick={() => setLocale(lang.code)}
                  className="font-numeric cursor-pointer rounded-md px-3.5 py-1.5 font-bold transition-colors"
                  style={{
                    fontSize: 'var(--font-size-caption)',
                    backgroundColor: active ? 'var(--color-bg-surface-subtle)' : 'transparent',
                    color: active ? 'var(--color-text-primary)' : 'var(--color-text-secondary)',
                  }}
                >
                  {lang.label}
                </button>
              );
            })}
          </div>
        </div>
      </section>

      {/* Section 1: User Profile */}
      <section className="surface-card p-6">
        <div className="mb-5 flex items-center gap-2.5">
          <User size={16} style={{ color: 'var(--color-text-secondary)' }} />
          <div>
            <h2
              className="font-semibold"
              style={{
                fontSize: 'var(--font-size-subtitle)',
                color: 'var(--color-text-primary)',
              }}
            >
              {t('settings.profileTitle')}
            </h2>
            <p
              style={{
                fontSize: 'var(--font-size-caption)',
                color: 'var(--color-text-secondary)',
              }}
            >
              {t('settings.profileDesc')}
            </p>
          </div>
        </div>

        {!deviceId ? (
          <p style={{ fontSize: 'var(--font-size-body)', color: 'var(--color-text-secondary)' }}>
            {t('settings.noDeviceForProfile')}
          </p>
        ) : (
          <form onSubmit={handleSubmit} className="space-y-5">
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
              <div>
                <label htmlFor="prof-effective" className="section-label mb-1.5 block">
                  {t('settings.effectiveFrom')}
                </label>
                <input
                  id="prof-effective"
                  type="date"
                  value={form.effective_from}
                  onChange={(ev) => setForm((f) => ({ ...f, effective_from: ev.target.value }))}
                  disabled={loading || saving}
                  className="input-dark tabular-nums w-full"
                  required
                />
              </div>

              <div>
                <label htmlFor="prof-sleep-target" className="section-label mb-1.5 block">
                  {t('settings.sleepTargetMin')}
                </label>
                <input
                  id="prof-sleep-target"
                  type="number"
                  min={240}
                  max={720}
                  step={5}
                  value={form.sleep_target_min}
                  onChange={(ev) => setForm((f) => ({ ...f, sleep_target_min: ev.target.value }))}
                  disabled={loading || saving}
                  className="input-dark tabular-nums w-full"
                  required
                />
                <div
                  className="font-numeric mt-1"
                  style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
                >
                  {t('settings.equivalent', {
                    value:
                      Number.isFinite(previewSleepTarget) && previewSleepTarget >= 240
                        ? formatDurationMin(previewSleepTarget)
                        : '--',
                  })}
                </div>
              </div>

              <div>
                <label htmlFor="prof-hrmax" className="section-label mb-1.5 block">
                  {t('settings.hrmaxOverride')}
                </label>
                <input
                  id="prof-hrmax"
                  type="number"
                  min={100}
                  max={240}
                  step={1}
                  placeholder={t('settings.hrmaxPlaceholder')}
                  value={form.hrmax_override}
                  onChange={(ev) => setForm((f) => ({ ...f, hrmax_override: ev.target.value }))}
                  disabled={loading || saving}
                  className="input-dark tabular-nums w-full"
                />
              </div>

              <div>
                <label htmlFor="prof-height" className="section-label mb-1.5 block">
                  {t('settings.heightCm')}
                </label>
                <input
                  id="prof-height"
                  type="number"
                  min={80}
                  max={250}
                  step={0.5}
                  placeholder={t('settings.heightPlaceholder')}
                  value={form.height_cm}
                  onChange={(ev) => setForm((f) => ({ ...f, height_cm: ev.target.value }))}
                  disabled={loading || saving}
                  className="input-dark tabular-nums w-full"
                />
              </div>

              <div>
                <label htmlFor="prof-weight" className="section-label mb-1.5 block">
                  {t('settings.weightKg')}
                </label>
                <input
                  id="prof-weight"
                  type="number"
                  min={25}
                  max={300}
                  step={0.1}
                  placeholder={t('settings.weightPlaceholder')}
                  value={form.weight_kg}
                  onChange={(ev) => setForm((f) => ({ ...f, weight_kg: ev.target.value }))}
                  disabled={loading || saving}
                  className="input-dark tabular-nums w-full"
                />
              </div>

              <div>
                <label htmlFor="prof-birth" className="section-label mb-1.5 block">
                  {t('settings.birthDate')}
                </label>
                <input
                  id="prof-birth"
                  type="date"
                  value={form.birth_date}
                  onChange={(ev) => setForm((f) => ({ ...f, birth_date: ev.target.value }))}
                  disabled={loading || saving}
                  className="input-dark tabular-nums w-full"
                />
              </div>

              <div>
                <label htmlFor="prof-sex" className="section-label mb-1.5 block">
                  {t('settings.sex')}
                </label>
                <select
                  id="prof-sex"
                  value={form.sex}
                  onChange={(ev) => setForm((f) => ({ ...f, sex: ev.target.value }))}
                  disabled={loading || saving}
                  className="input-dark w-full"
                >
                  <option value="">{t('settings.sexUnspecified')}</option>
                  <option value="M">{t('settings.sexMale')}</option>
                  <option value="F">{t('settings.sexFemale')}</option>
                </select>
              </div>

              <div className="sm:col-span-2">
                <label htmlFor="prof-notes" className="section-label mb-1.5 block">
                  {t('settings.notes')}
                </label>
                <input
                  id="prof-notes"
                  type="text"
                  maxLength={2000}
                  placeholder={t('settings.notesPlaceholder')}
                  value={form.notes}
                  onChange={(ev) => setForm((f) => ({ ...f, notes: ev.target.value }))}
                  disabled={loading || saving}
                  className="input-dark w-full"
                />
              </div>
            </div>

            {feedback && (
              <div
                role="status"
                className="flex items-center gap-2 rounded-lg border px-3.5 py-2.5"
                style={{
                  fontSize: 'var(--font-size-caption)',
                  backgroundColor:
                    feedback.kind === 'ok'
                      ? 'var(--color-accent-teal-soft)'
                      : 'var(--color-recovery-low-bg)',
                  borderColor:
                    feedback.kind === 'ok'
                      ? 'var(--color-accent-teal-border)'
                      : 'rgba(255, 0, 38, 0.26)',
                  color:
                    feedback.kind === 'ok'
                      ? 'var(--color-accent-teal)'
                      : 'var(--color-recovery-low)',
                }}
              >
                {feedback.kind === 'ok' && <Check size={14} />}
                <span>{feedback.text}</span>
              </div>
            )}

            <div className="flex justify-end">
              <button
                type="submit"
                disabled={loading || saving}
                className="btn-primary px-5 py-2 text-sm"
              >
                {saving ? t('settings.saving') : t('settings.saveProfile')}
              </button>
            </div>
          </form>
        )}
      </section>

      {/* Section 2: Profile history */}
      <section className="surface-card p-6">
        <div className="mb-4 flex items-center justify-between gap-2">
          <h2
            className="font-semibold"
            style={{
              fontSize: 'var(--font-size-subtitle)',
              color: 'var(--color-text-primary)',
            }}
          >
            {t('settings.historyTitle')}
          </h2>
          <span
            className="font-numeric"
            style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-tertiary)' }}
          >
            {history.length}{' '}
            {history.length === 1 ? t('common.versionSingular') : t('common.versionPlural')}
          </span>
        </div>

        {history.length === 0 ? (
          <p style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-secondary)' }}>
            {t('settings.historyEmpty')}
          </p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left">
              <thead>
                <tr
                  className="border-b"
                  style={{ borderColor: 'var(--color-border-subtle)' }}
                >
                  <th className="section-label py-2 pr-4">{t('settings.colEffective')}</th>
                  <th className="section-label py-2 pr-4">{t('settings.colSleepTarget')}</th>
                  <th className="section-label py-2 pr-4">{t('settings.colHrmax')}</th>
                  <th className="section-label py-2 pr-4">{t('settings.colWeight')}</th>
                  <th className="section-label py-2 pr-4">{t('settings.colHeight')}</th>
                  <th className="section-label py-2">{t('settings.colNotes')}</th>
                </tr>
              </thead>
              <tbody className="divide-y" style={{ borderColor: 'var(--color-border-subtle)' }}>
                {history.map((item) => (
                  <tr
                    key={`${item.device_id}-${item.effective_from}`}
                    style={{ fontSize: 'var(--font-size-caption)' }}
                  >
                    <td
                      className="font-numeric py-2.5 pr-4 font-semibold"
                      style={{ color: 'var(--color-text-primary)' }}
                    >
                      {formatDateMedium(item.effective_from, intlLocale)}
                    </td>
                    <td className="font-numeric py-2.5 pr-4" style={{ color: 'var(--color-text-primary)' }}>
                      {formatDurationMin(item.sleep_target_min)}
                    </td>
                    <td className="font-numeric py-2.5 pr-4" style={{ color: 'var(--color-text-secondary)' }}>
                      {isFiniteNumber(item.hrmax_override)
                        ? `${formatNumber(item.hrmax_override, 0, intlLocale)} bpm`
                        : t('common.auto')}
                    </td>
                    <td className="font-numeric py-2.5 pr-4" style={{ color: 'var(--color-text-secondary)' }}>
                      {isFiniteNumber(item.weight_kg)
                        ? `${formatNumber(item.weight_kg, 1, intlLocale)} kg`
                        : '--'}
                    </td>
                    <td className="font-numeric py-2.5 pr-4" style={{ color: 'var(--color-text-secondary)' }}>
                      {isFiniteNumber(item.height_cm)
                        ? `${formatNumber(item.height_cm, 0, intlLocale)} cm`
                        : '--'}
                    </td>
                    <td className="py-2.5" style={{ color: 'var(--color-text-tertiary)' }}>
                      {item.notes || '--'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {/* Section 3: Device status & technical diagnostics */}
      <section className="surface-card p-6">
        <div className="mb-5 flex items-center gap-2.5">
          <Cpu size={16} style={{ color: 'var(--color-text-secondary)' }} />
          <div>
            <h2
              className="font-semibold"
              style={{
                fontSize: 'var(--font-size-subtitle)',
                color: 'var(--color-text-primary)',
              }}
            >
              {t('settings.deviceTitle')}
            </h2>
            <p
              style={{
                fontSize: 'var(--font-size-caption)',
                color: 'var(--color-text-secondary)',
              }}
            >
              {t('settings.deviceDesc')}
            </p>
          </div>
        </div>

        {device ? (
          <div className="grid grid-cols-2 gap-4 md:grid-cols-4">
            <div
              className="rounded-xl border p-3.5"
              style={{
                backgroundColor: 'var(--color-bg-surface-elevated)',
                borderColor: 'var(--color-border-subtle)',
              }}
            >
              <div className="flex items-center gap-1.5">
                <Battery size={13} style={{ color: 'var(--color-text-tertiary)' }} />
                <span className="section-label">{t('settings.battery')}</span>
              </div>
              <div className="text-metric mt-1.5">
                {device.latest_battery ? formatPct(device.latest_battery.soc, 0, intlLocale) : '--'}
              </div>
              <div
                className="font-numeric mt-0.5"
                style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
              >
                {device.latest_battery && isFiniteNumber(device.latest_battery.mv)
                  ? `${device.latest_battery.mv} mV${device.latest_battery.charging ? ` · ${t('settings.charging')}` : ''}`
                  : t('settings.noReading')}
              </div>
            </div>

            <div
              className="rounded-xl border p-3.5"
              style={{
                backgroundColor: 'var(--color-bg-surface-elevated)',
                borderColor: 'var(--color-border-subtle)',
              }}
            >
              <div className="section-label">{t('settings.firmware')}</div>
              <div
                className="font-numeric mt-2 font-bold"
                style={{
                  fontSize: 'var(--font-size-body)',
                  color: 'var(--color-text-primary)',
                }}
              >
                {device.firmware_version || '--'}
              </div>
              <div
                className="font-numeric mt-1 truncate"
                style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
              >
                ID: {device.device_id}
              </div>
            </div>

            <div
              className="rounded-xl border p-3.5"
              style={{
                backgroundColor: 'var(--color-bg-surface-elevated)',
                borderColor: 'var(--color-border-subtle)',
              }}
            >
              <div className="section-label">{t('settings.wristData')}</div>
              <div
                className="font-numeric mt-2 font-bold"
                style={{ fontSize: 'var(--font-size-body)', color: 'var(--color-text-primary)' }}
              >
                {wristDataLabel}
              </div>
              {appSendLabel && (
                <div
                  className="font-numeric mt-1"
                  style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
                >
                  {t('settings.lastAppSend', { value: appSendLabel })}
                </div>
              )}
            </div>

            <div
              className="rounded-xl border p-3.5"
              style={{
                backgroundColor: 'var(--color-bg-surface-elevated)',
                borderColor: 'var(--color-border-subtle)',
              }}
            >
              <div className="section-label">{t('settings.archive')}</div>
              <div className="text-metric mt-1.5">
                {formatNumber(device.raw_batches_count, 0, intlLocale)}
              </div>
              <div
                className="font-numeric mt-0.5"
                style={{ fontSize: 'var(--font-size-label)', color: 'var(--color-text-tertiary)' }}
              >
                {t('settings.batchesWorkouts', {
                  count: formatNumber(device.manual_workouts_count, 0, intlLocale),
                })}
              </div>
            </div>
          </div>
        ) : (
          <p style={{ fontSize: 'var(--font-size-caption)', color: 'var(--color-text-secondary)' }}>
            {t('settings.noDeviceRegistered')}
          </p>
        )}
      </section>

      {/* Section 4: Session & Auth */}
      <section className="surface-card p-6">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <Shield size={16} style={{ color: 'var(--color-text-secondary)' }} />
            <div>
              <div className="flex items-center gap-2">
                <h2
                  className="font-semibold"
                  style={{
                    fontSize: 'var(--font-size-subtitle)',
                    color: 'var(--color-text-primary)',
                  }}
                >
                  {t('settings.sessionTitle')}
                </h2>
                <StatusPill label={authMethodLabel(auth.auth_method, t)} tone="neutral" />
              </div>
              {auth.user && (
                <p
                  className="mt-0.5"
                  style={{
                    fontSize: 'var(--font-size-caption)',
                    color: 'var(--color-text-secondary)',
                  }}
                >
                  {t('settings.userLabel', { user: auth.user })}
                </p>
              )}
            </div>
          </div>

          {auth.auth_method === 'cookie' && (
            <button
              type="button"
              onClick={handleLogout}
              disabled={loggingOut}
              className="btn-secondary inline-flex items-center gap-2 px-4 py-2 text-sm"
            >
              <LogOut size={14} />
              <span>{loggingOut ? t('settings.loggingOut') : t('settings.logout')}</span>
            </button>
          )}
        </div>
      </section>
    </div>
  );
}
