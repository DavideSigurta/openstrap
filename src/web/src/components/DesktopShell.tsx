import {
  Activity,
  BookOpen,
  Download,
  Dumbbell,
  FlaskConical,
  Footprints,
  HeartPulse,
  Moon,
  Settings,
  Sun,
} from 'lucide-react';
import type { ReactNode } from 'react';
import type { DeviceSummaryResponse, TimeframeDays } from '../api/types';
import { useI18n, type TranslationKey } from '../lib/i18n';
import type { AppRoute } from '../lib/router';

interface DesktopShellProps {
  route: AppRoute;
  onNavigate: (route: AppRoute) => void;
  devices: DeviceSummaryResponse[];
  selectedDeviceId: string | null;
  onSelectDevice: (deviceId: string) => void;
  timeframe: TimeframeDays;
  onSelectTimeframe: (days: TimeframeDays) => void;
  pageTitle: string;
  pageSubtitle?: string;
  showTimeframe?: boolean;
  headerRightExtra?: ReactNode;
  children: ReactNode;
}

interface NavItem {
  route: AppRoute;
  labelKey: TranslationKey;
  icon: ReactNode;
}

const DAILY_NAV: NavItem[] = [
  { route: '/', labelKey: 'nav.today', icon: <Sun size={16} strokeWidth={1.75} /> },
  { route: '/sleep', labelKey: 'nav.sleep', icon: <Moon size={16} strokeWidth={1.75} /> },
  { route: '/steps', labelKey: 'nav.steps', icon: <Footprints size={16} strokeWidth={1.75} /> },
  { route: '/workouts', labelKey: 'nav.workouts', icon: <Dumbbell size={16} strokeWidth={1.75} /> },
  { route: '/heart', labelKey: 'nav.heart', icon: <HeartPulse size={16} strokeWidth={1.75} /> },
];

const TOOLS_NAV: NavItem[] = [
  { route: '/lab', labelKey: 'nav.lab', icon: <FlaskConical size={16} strokeWidth={1.75} /> },
  { route: '/export', labelKey: 'nav.export', icon: <Download size={16} strokeWidth={1.75} /> },
];

const TIMEFRAMES: readonly TimeframeDays[] = [7, 30, 90];

function deviceDisplayLabel(device: DeviceSummaryResponse): string {
  if (device.name && device.name.trim()) return device.name.trim();
  return `OpenStrap · ${device.device_id}`;
}

export function DesktopShell({
  route,
  onNavigate,
  devices,
  selectedDeviceId,
  onSelectDevice,
  timeframe,
  onSelectTimeframe,
  pageTitle,
  pageSubtitle,
  showTimeframe = false,
  headerRightExtra,
  children,
}: DesktopShellProps) {
  const { t } = useI18n();
  const selectedDevice = devices.find((d) => d.device_id === selectedDeviceId) ?? devices[0] ?? null;

  return (
    <div className="flex min-h-screen bg-transparent">
      {/* Fixed 220px left sidebar */}
      <aside
        className="fixed inset-y-0 left-0 z-20 flex flex-col border-r"
        style={{
          width: 'var(--layout-sidebar-width)',
          backgroundColor: '#141A1F',
          borderColor: 'var(--color-border-subtle)',
        }}
      >
        {/* Brand */}
        <div className="flex items-center gap-2.5 px-5 pt-6 pb-5">
          <span
            className="flex h-7 w-7 items-center justify-center rounded-md"
            style={{
              backgroundColor: 'var(--color-bg-surface-elevated)',
              border: '1px solid var(--color-border-default)',
              color: 'var(--color-text-primary)',
            }}
          >
            <Activity size={14} strokeWidth={1.75} />
          </span>
          <span
            className="font-bold uppercase"
            style={{
              fontSize: 'var(--font-size-body)',
              letterSpacing: '0.14em',
              color: 'var(--color-text-primary)',
            }}
          >
            OpenStrap
          </span>
        </div>

        {/* Navigation */}
        <nav className="flex-1 overflow-y-auto px-3 py-1" aria-label={t('nav.mainAria')}>
          <div className="section-label px-2.5 pb-2 pt-1">{t('nav.sectionDaily')}</div>
          <ul className="space-y-0.5">
            {DAILY_NAV.map((item) => {
              const active = route === item.route;
              return (
                <li key={item.route}>
                  <button
                    type="button"
                    onClick={() => onNavigate(item.route)}
                    aria-current={active ? 'page' : undefined}
                    className="relative flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-left transition-colors hover:bg-[#1B2329]"
                    style={{
                      fontSize: 'var(--font-size-body)',
                      fontWeight: active ? 'var(--font-weight-semibold)' : 'var(--font-weight-medium)',
                      backgroundColor: active ? 'var(--color-bg-surface-elevated)' : undefined,
                      color: active ? 'var(--color-text-primary)' : 'var(--color-text-secondary)',
                    }}
                  >
                    {active && (
                      <span
                        aria-hidden="true"
                        className="absolute top-1.5 bottom-1.5 left-0 w-[2px] rounded-r-full"
                        style={{ backgroundColor: 'var(--color-text-primary)' }}
                      />
                    )}
                    <span className="shrink-0">{item.icon}</span>
                    <span className="truncate">{t(item.labelKey)}</span>
                  </button>
                </li>
              );
            })}
          </ul>

          <div
            className="my-4 border-t"
            style={{ borderColor: 'var(--color-border-subtle)' }}
          />

          <div className="section-label px-2.5 pb-2">{t('nav.sectionTools')}</div>
          <ul className="space-y-0.5">
            {TOOLS_NAV.map((item) => {
              const active = route === item.route;
              return (
                <li key={item.route}>
                  <button
                    type="button"
                    onClick={() => onNavigate(item.route)}
                    aria-current={active ? 'page' : undefined}
                    className="relative flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-left transition-colors hover:bg-[#1B2329]"
                    style={{
                      fontSize: 'var(--font-size-body)',
                      fontWeight: active ? 'var(--font-weight-semibold)' : 'var(--font-weight-medium)',
                      backgroundColor: active ? 'var(--color-bg-surface-elevated)' : undefined,
                      color: active ? 'var(--color-text-primary)' : 'var(--color-text-secondary)',
                    }}
                  >
                    {active && (
                      <span
                        aria-hidden="true"
                        className="absolute top-1.5 bottom-1.5 left-0 w-[2px] rounded-r-full"
                        style={{ backgroundColor: 'var(--color-text-primary)' }}
                      />
                    )}
                    <span className="shrink-0">{item.icon}</span>
                    <span className="truncate">{t(item.labelKey)}</span>
                  </button>
                </li>
              );
            })}
          </ul>
        </nav>

        {/* Discreet footer */}
        <div
          className="space-y-0.5 border-t px-3 py-3"
          style={{ borderColor: 'var(--color-border-subtle)' }}
        >
          <button
            type="button"
            onClick={() => onNavigate('/settings')}
            aria-current={route === '/settings' ? 'page' : undefined}
            className="relative flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-left transition-colors hover:bg-[#1B2329]"
            style={{
              fontSize: 'var(--font-size-caption)',
              fontWeight: route === '/settings' ? 'var(--font-weight-semibold)' : 'var(--font-weight-medium)',
              backgroundColor: route === '/settings' ? 'var(--color-bg-surface-elevated)' : undefined,
              color: route === '/settings' ? 'var(--color-text-primary)' : 'var(--color-text-secondary)',
            }}
          >
            {route === '/settings' && (
              <span
                aria-hidden="true"
                className="absolute top-1.5 bottom-1.5 left-0 w-[2px] rounded-r-full"
                style={{ backgroundColor: 'var(--color-text-primary)' }}
              />
            )}
            <Settings size={15} strokeWidth={1.75} />
            <span className="truncate">{t('nav.settings')}</span>
          </button>

          <button
            type="button"
            onClick={() => onNavigate('/guide')}
            aria-current={route === '/guide' ? 'page' : undefined}
            className="relative flex w-full items-center justify-between rounded-lg px-2.5 py-2 text-left transition-colors hover:bg-[#1B2329]"
            style={{
              fontSize: 'var(--font-size-caption)',
              fontWeight: route === '/guide' ? 'var(--font-weight-semibold)' : 'var(--font-weight-medium)',
              backgroundColor: route === '/guide' ? 'var(--color-bg-surface-elevated)' : undefined,
              color: route === '/guide' ? 'var(--color-text-primary)' : 'var(--color-text-secondary)',
            }}
          >
            {route === '/guide' && (
              <span
                aria-hidden="true"
                className="absolute top-1.5 bottom-1.5 left-0 w-[2px] rounded-r-full"
                style={{ backgroundColor: 'var(--color-text-primary)' }}
              />
            )}
            <span className="flex items-center gap-2.5 truncate">
              <BookOpen size={15} strokeWidth={1.75} />
              <span className="truncate">{t('nav.guide')}</span>
            </span>
            <span
              className="flex h-4 w-4 items-center justify-center rounded-full border text-[10px] font-semibold"
              style={{
                borderColor: 'var(--color-border-strong)',
                color: 'var(--color-text-tertiary)',
              }}
            >
              ?
            </span>
          </button>
        </div>
      </aside>

      {/* Main area */}
      <div
        className="flex min-w-0 flex-1 flex-col bg-transparent"
        style={{ marginLeft: 'var(--layout-sidebar-width)' }}
      >
        {/* Top contextual bar */}
        <header
          className="sticky top-0 z-10 border-b"
          style={{
            backgroundColor: 'rgba(20, 26, 31, 0.86)',
            backdropFilter: 'blur(12px)',
            WebkitBackdropFilter: 'blur(12px)',
            borderColor: 'var(--color-border-subtle)',
          }}
        >
          <div
            className="mx-auto flex w-full flex-wrap items-center justify-between gap-4 px-8 py-4"
            style={{ maxWidth: 'var(--layout-max-content-width)' }}
          >
            <div className="min-w-0">
              <h1
                className="truncate font-bold uppercase"
                style={{
                  fontSize: 'var(--font-size-subtitle)',
                  letterSpacing: 'var(--letter-spacing-label)',
                  lineHeight: 'var(--line-height-snug)',
                  color: 'var(--color-text-primary)',
                }}
              >
                {pageTitle}
              </h1>
              {pageSubtitle && (
                <p
                  className="tabular-nums mt-0.5 truncate"
                  style={{
                    fontSize: 'var(--font-size-caption)',
                    color: 'var(--color-text-secondary)',
                  }}
                >
                  {pageSubtitle}
                </p>
              )}
            </div>

            <div className="flex items-center gap-3">
              {headerRightExtra}

              {showTimeframe && (
                <div
                  role="group"
                  aria-label={t('nav.timeframeAria')}
                  className="inline-flex rounded-lg border p-0.5"
                  style={{
                    backgroundColor: 'var(--color-bg-surface)',
                    borderColor: 'var(--color-border-subtle)',
                  }}
                >
                  {TIMEFRAMES.map((days) => {
                    const active = timeframe === days;
                    return (
                      <button
                        key={days}
                        type="button"
                        onClick={() => onSelectTimeframe(days)}
                        className="font-numeric rounded-md px-3 py-1 font-bold transition-colors"
                        style={{
                          fontSize: 'var(--font-size-caption)',
                          backgroundColor: active ? 'var(--color-bg-surface-elevated)' : 'transparent',
                          color: active ? 'var(--color-text-primary)' : 'var(--color-text-secondary)',
                        }}
                      >
                        {t('common.daysShort', { days })}
                      </button>
                    );
                  })}
                </div>
              )}

              {devices.length === 1 && selectedDevice && (
                <div
                  className="inline-flex items-center gap-2 rounded-full border px-3 py-1"
                  style={{
                    backgroundColor: 'var(--color-bg-surface)',
                    borderColor: 'var(--color-border-subtle)',
                    fontSize: 'var(--font-size-caption)',
                    color: 'var(--color-text-secondary)',
                  }}
                >
                  <span
                    className="h-1.5 w-1.5 rounded-full"
                    style={{ backgroundColor: 'var(--color-accent-teal)' }}
                  />
                  <span className="font-medium">{deviceDisplayLabel(selectedDevice)}</span>
                </div>
              )}

              {devices.length > 1 && selectedDevice && (
                <select
                  aria-label={t('nav.selectDeviceAria')}
                  value={selectedDevice.device_id}
                  onChange={(ev) => onSelectDevice(ev.target.value)}
                  className="input-dark py-1 text-xs"
                >
                  {devices.map((dev) => (
                    <option key={dev.device_id} value={dev.device_id}>
                      {deviceDisplayLabel(dev)}
                    </option>
                  ))}
                </select>
              )}
            </div>
          </div>
        </header>

        {/* Scrollable content */}
        <main className="flex-1 bg-transparent">
          <div
            className="mx-auto w-full px-8 py-6"
            style={{ maxWidth: 'var(--layout-max-content-width)' }}
          >
            {children}
          </div>
        </main>
      </div>
    </div>
  );
}
