import { RefreshCw, Watch } from 'lucide-react';
import { Suspense, lazy, useCallback, useEffect, useMemo, useState } from 'react';
import { ApiError, api, setUnauthorizedHandler } from './api/client';
import type {
  AuthMeResponse,
  BaselineItemResponse,
  DailyMetricsItemResponse,
  DailyWorkoutSummaryResponse,
  DeviceSummaryResponse,
  TimeframeDays,
} from './api/types';
import { AuthGate } from './components/AuthGate';
import { DayDetailDrawer } from './components/DayDetailDrawer';
import { DesktopShell } from './components/DesktopShell';
import { EmptyState } from './components/EmptyState';
import { daysBetweenIsoInclusive, shiftIsoDay, toIsoDay } from './lib/format';
import type { MetricGlossaryId } from './lib/glossary';
import { useI18n, type TranslationKey } from './lib/i18n';
import { useRouter, type AppRoute } from './lib/router';
import { GuideView } from './views/GuideView';
import { SettingsView } from './views/SettingsView';
import { StepsView } from './views/StepsView';
import { TodayView } from './views/TodayView';

const SleepView = lazy(() =>
  import('./views/SleepView').then((mod) => ({ default: mod.SleepView })),
);
const WorkoutsView = lazy(() =>
  import('./views/WorkoutsView').then((mod) => ({ default: mod.WorkoutsView })),
);
const HeartView = lazy(() =>
  import('./views/HeartView').then((mod) => ({ default: mod.HeartView })),
);
const LabView = lazy(() =>
  import('./views/LabView').then((mod) => ({ default: mod.LabView })),
);
const ExportView = lazy(() =>
  import('./views/ExportView').then((mod) => ({ default: mod.ExportView })),
);

type AuthState = 'checking' | 'authenticated' | 'unauthenticated' | 'offline';

function pageMeta(
  route: AppRoute,
  timeframe: TimeframeDays,
  t: (key: TranslationKey, vars?: Record<string, string | number>) => string,
): {
  title: string;
  subtitle?: string;
  showTimeframe: boolean;
} {
  switch (route) {
    case '/':
      return {
        title: t('nav.today'),
        subtitle: t('nav.todaySubtitle'),
        showTimeframe: false,
      };
    case '/sleep':
      return {
        title: t('nav.sleep'),
        subtitle: t('nav.sleepSubtitle', { days: timeframe }),
        showTimeframe: true,
      };
    case '/steps':
      return {
        title: t('nav.steps'),
        subtitle: t('nav.stepsSubtitle', { days: timeframe }),
        showTimeframe: true,
      };
    case '/workouts':
      return {
        title: t('nav.workouts'),
        subtitle: t('nav.workoutsSubtitle', { days: timeframe }),
        showTimeframe: true,
      };
    case '/heart':
      return {
        title: t('nav.heart'),
        subtitle: t('nav.heartSubtitle', { days: timeframe }),
        showTimeframe: true,
      };
    case '/lab':
      return {
        title: t('nav.lab'),
        subtitle: t('nav.labSubtitle'),
        showTimeframe: false,
      };
    case '/export':
      return {
        title: t('nav.export'),
        subtitle: t('nav.exportSubtitle'),
        showTimeframe: false,
      };
    case '/settings':
      return {
        title: t('nav.settings'),
        subtitle: t('nav.settingsSubtitle'),
        showTimeframe: false,
      };
    case '/guide':
      return {
        title: t('nav.guide'),
        subtitle: t('nav.guideSubtitle'),
        showTimeframe: false,
      };
  }
}

export function App() {
  const { route, navigate } = useRouter();
  const { t } = useI18n();

  const [authStatus, setAuthStatus] = useState<AuthState>('checking');
  const [auth, setAuth] = useState<AuthMeResponse | null>(null);
  const [bootError, setBootError] = useState<string | null>(null);

  const [devices, setDevices] = useState<DeviceSummaryResponse[]>([]);
  const [devicesLoading, setDevicesLoading] = useState(false);
  const [selectedDeviceId, setSelectedDeviceId] = useState<string | null>(null);

  const [timeframe, setTimeframe] = useState<TimeframeDays>(30);
  const [refreshTick, setRefreshTick] = useState(0);

  const [dailyItems, setDailyItems] = useState<DailyMetricsItemResponse[]>([]);
  const [baselineItems, setBaselineItems] = useState<BaselineItemResponse[]>([]);
  const [workouts, setWorkouts] = useState<DailyWorkoutSummaryResponse[]>([]);
  const [dataLoading, setDataLoading] = useState(false);
  const [dataError, setDataError] = useState<string | null>(null);

  const [drawerDay, setDrawerDay] = useState<DailyMetricsItemResponse | null>(null);
  const [sleepInitialDay, setSleepInitialDay] = useState<string | null>(null);
  const [focusedGuideMetric, setFocusedGuideMetric] = useState<MetricGlossaryId | null>(null);

  const resetToAuthGate = useCallback(() => {
    setAuth(null);
    setAuthStatus('unauthenticated');
    setDevices([]);
    setSelectedDeviceId(null);
    setDailyItems([]);
    setBaselineItems([]);
    setWorkouts([]);
    setDrawerDay(null);
  }, []);

  useEffect(() => {
    setUnauthorizedHandler(resetToAuthGate);
    return () => setUnauthorizedHandler(null);
  }, [resetToAuthGate]);

  // Initial auth probe (`GET /v1/auth/me`)
  const checkAuth = useCallback(() => {
    const controller = new AbortController();
    setAuthStatus('checking');
    setBootError(null);
    api
      .authMe(controller.signal)
      .then((me) => {
        setAuth(me);
        setAuthStatus('authenticated');
      })
      .catch((err) => {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        if (err instanceof ApiError && err.status === 401) {
          setAuth(null);
          setAuthStatus('unauthenticated');
        } else {
          setBootError(
            err instanceof ApiError
              ? err.detail
              : t('app.bootErrorFallback'),
          );
          setAuthStatus('offline');
        }
      });
    return () => controller.abort();
  }, [t]);

  useEffect(() => checkAuth(), [checkAuth]);

  // Load devices once authenticated
  useEffect(() => {
    if (authStatus !== 'authenticated') return;
    const controller = new AbortController();
    setDevicesLoading(true);
    api
      .listDevices(controller.signal)
      .then((res) => {
        setDevices(res.items);
        setSelectedDeviceId((prev) => {
          if (prev && res.items.some((d) => d.device_id === prev)) return prev;
          return res.items[0]?.device_id ?? null;
        });
      })
      .catch((err) => {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        if (err instanceof ApiError && err.status === 401) return;
        setDataError(t('app.devicesLoadError'));
      })
      .finally(() => {
        if (!controller.signal.aborted) setDevicesLoading(false);
      });
    return () => controller.abort();
  }, [authStatus, refreshTick, t]);

  // Load daily metrics, baselines, and workouts for selected device + timeframe
  useEffect(() => {
    if (authStatus !== 'authenticated' || !selectedDeviceId) {
      setDailyItems([]);
      setBaselineItems([]);
      setWorkouts([]);
      return;
    }

    const controller = new AbortController();
    setDataLoading(true);
    setDataError(null);

    Promise.all([
      api.getDailyMetrics(selectedDeviceId, { limit: timeframe }, controller.signal),
      api.getBaselines(selectedDeviceId, { limit: timeframe }, controller.signal),
    ])
      .then(async ([dailyRes, baseRes]) => {
        if (controller.signal.aborted) return;
        setDailyItems(dailyRes.items);
        setBaselineItems(baseRes.items);

        // Align workouts window with latest available daily record (handles cold-start & historical snapshots cleanly)
        const todayIso = toIsoDay(new Date());
        const latestDay = dailyRes.items[0]?.day;
        let endDay = latestDay ?? todayIso;
        if (latestDay && latestDay < todayIso && daysBetweenIsoInclusive(latestDay, todayIso) <= 3) {
          endDay = todayIso;
        }
        const startDay = shiftIsoDay(endDay, -(timeframe - 1));

        const wkRes = await api.listWorkouts(
          selectedDeviceId,
          { startDay, endDay, limit: 200 },
          controller.signal,
        );
        if (!controller.signal.aborted) {
          setWorkouts(wkRes.items);
        }
      })
      .catch((err) => {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        if (err instanceof ApiError && err.status === 401) return;
        setDataError(
          err instanceof ApiError ? err.detail : t('app.metricsLoadError'),
        );
      })
      .finally(() => {
        if (!controller.signal.aborted) setDataLoading(false);
      });

    return () => controller.abort();
  }, [authStatus, selectedDeviceId, timeframe, refreshTick, t]);

  const baselinesByDay = useMemo(() => {
    const map = new Map<string, { hrv?: BaselineItemResponse; rhr?: BaselineItemResponse }>();
    for (const item of baselineItems) {
      const bucket = map.get(item.day) ?? {};
      if (item.metric_id === 'ln_rmssd') bucket.hrv = item;
      else if (item.metric_id === 'rhr') bucket.rhr = item;
      map.set(item.day, bucket);
    }
    return map;
  }, [baselineItems]);

  const selectedDevice = useMemo(
    () => devices.find((d) => d.device_id === selectedDeviceId) ?? devices[0] ?? null,
    [devices, selectedDeviceId],
  );

  const handleOpenGuide = useCallback(
    (metricId: MetricGlossaryId) => {
      setFocusedGuideMetric(metricId);
      navigate('/guide');
    },
    [navigate],
  );

  const handleOpenSleepNight = useCallback(
    (isoDay: string) => {
      setSleepInitialDay(isoDay);
      navigate('/sleep');
    },
    [navigate],
  );

  const handleConsumeSleepInitialDay = useCallback(() => {
    setSleepInitialDay(null);
  }, []);

  const handleClearGuideFocus = useCallback(() => {
    setFocusedGuideMetric(null);
  }, []);

  const handleDataMutated = useCallback(() => {
    setRefreshTick((tTick) => tTick + 1);
  }, []);

  if (authStatus === 'checking') {
    return (
      <div
        className="flex min-h-screen items-center justify-center"
        style={{ backgroundColor: 'var(--color-bg-canvas)' }}
      >
        <div
          className="text-sm"
          style={{ color: 'var(--color-text-secondary)' }}
        >
          {t('common.loading')}
        </div>
      </div>
    );
  }

  if (authStatus === 'offline') {
    return (
      <div
        className="flex min-h-screen items-center justify-center px-4"
        style={{ backgroundColor: 'var(--color-bg-canvas)' }}
      >
        <div className="max-w-md w-full">
          <EmptyState
            title={t('app.serverUnreachableTitle')}
            description={bootError ?? t('app.serverUnreachableDesc')}
            action={
              <button
                type="button"
                onClick={checkAuth}
                className="btn-primary inline-flex items-center gap-2 px-4 py-2 text-sm"
              >
                <RefreshCw size={14} />
                {t('common.retry')}
              </button>
            }
          />
        </div>
      </div>
    );
  }

  if (authStatus === 'unauthenticated' || !auth) {
    return (
      <AuthGate
        onAuthenticated={(me) => {
          setAuth(me);
          setAuthStatus('authenticated');
        }}
      />
    );
  }

  const meta = pageMeta(route, timeframe, t);
  const needsDevice =
    route === '/' ||
    route === '/sleep' ||
    route === '/workouts' ||
    route === '/heart' ||
    route === '/lab' ||
    route === '/export';
  const noDeviceReady = !devicesLoading && devices.length === 0;

  const drawerBaselines = drawerDay ? baselinesByDay.get(drawerDay.day) : undefined;

  return (
    <>
      <DesktopShell
        route={route}
        onNavigate={navigate}
        devices={devices}
        selectedDeviceId={selectedDeviceId}
        onSelectDevice={setSelectedDeviceId}
        timeframe={timeframe}
        onSelectTimeframe={setTimeframe}
        pageTitle={meta.title}
        pageSubtitle={meta.subtitle}
        showTimeframe={meta.showTimeframe}
      >
        {dataError && (
          <div
            role="alert"
            className="mb-5 flex flex-wrap items-center justify-between gap-3 rounded-xl border px-4 py-3"
            style={{
              backgroundColor: 'var(--color-recovery-low-bg)',
              borderColor: 'var(--color-border-strong)',
              color: 'var(--color-recovery-low)',
              fontSize: 'var(--font-size-caption)',
            }}
          >
            <span>{dataError}</span>
            <button
              type="button"
              onClick={() => setRefreshTick((tTick) => tTick + 1)}
              className="btn-secondary inline-flex items-center gap-1.5 px-3 py-1 text-xs"
            >
              <RefreshCw size={12} />
              {t('common.retry')}
            </button>
          </div>
        )}

        {needsDevice && noDeviceReady ? (
          <EmptyState
            icon={<Watch size={20} strokeWidth={1.6} />}
            title={t('app.noDeviceTitle')}
            description={t('app.noDeviceDesc')}
            action={
              <button
                type="button"
                onClick={() => setRefreshTick((tTick) => tTick + 1)}
                className="btn-secondary inline-flex items-center gap-2 px-4 py-2 text-sm"
              >
                <RefreshCw size={14} />
                {t('common.refresh')}
              </button>
            }
          />
        ) : (
          <>
            {route === '/' && (
              <TodayView
                dailyItems={dailyItems}
                baselinesByDay={baselinesByDay}
                loading={devicesLoading || dataLoading}
                onNavigate={navigate}
                onOpenDayDrawer={setDrawerDay}
                onOpenGuide={handleOpenGuide}
              />
            )}

            {route === '/sleep' && selectedDeviceId && (
              <Suspense fallback={<div className="surface-card h-80 animate-pulse" />}>
                <SleepView
                  deviceId={selectedDeviceId}
                  dailyItems={dailyItems}
                  timeframe={timeframe}
                  loading={devicesLoading || dataLoading}
                  initialDay={sleepInitialDay}
                  onConsumeInitialDay={handleConsumeSleepInitialDay}
                  onOpenDayDrawer={setDrawerDay}
                  onOpenGuide={handleOpenGuide}
                />
              </Suspense>
            )}

            {route === '/steps' && (
              <StepsView
                dailyItems={dailyItems}
                timeframe={timeframe}
                loading={devicesLoading || dataLoading}
                onOpenDayDrawer={setDrawerDay}
                onOpenGuide={handleOpenGuide}
              />
            )}

            {route === '/workouts' && selectedDeviceId && (
              <Suspense fallback={<div className="surface-card h-80 animate-pulse" />}>
                <WorkoutsView
                  deviceId={selectedDeviceId}
                  workouts={workouts}
                  timeframe={timeframe}
                  loading={devicesLoading || dataLoading}
                  onDataMutated={handleDataMutated}
                  onOpenGuide={handleOpenGuide}
                />
              </Suspense>
            )}

            {route === '/heart' && (
              <Suspense fallback={<div className="surface-card h-80 animate-pulse" />}>
                <HeartView
                  deviceId={selectedDeviceId}
                  dailyItems={dailyItems}
                  baselinesByDay={baselinesByDay}
                  workouts={workouts}
                  timeframe={timeframe}
                  loading={devicesLoading || dataLoading}
                  onOpenDayDrawer={setDrawerDay}
                  onOpenGuide={handleOpenGuide}
                />
              </Suspense>
            )}

            {route === '/lab' && selectedDeviceId && (
              <Suspense fallback={<div className="surface-card h-80 animate-pulse" />}>
                <LabView deviceId={selectedDeviceId} dailyItems={dailyItems} />
              </Suspense>
            )}

            {route === '/export' && selectedDeviceId && (
              <Suspense fallback={<div className="surface-card h-80 animate-pulse" />}>
                <ExportView deviceId={selectedDeviceId} />
              </Suspense>
            )}

            {route === '/settings' && (
              <SettingsView
                device={selectedDevice}
                auth={auth}
                onProfileSaved={() => setRefreshTick((tTick) => tTick + 1)}
                onLoggedOut={resetToAuthGate}
              />
            )}

            {route === '/guide' && (
              <GuideView
                focusedMetricId={focusedGuideMetric}
                onClearFocus={handleClearGuideFocus}
              />
            )}
          </>
        )}
      </DesktopShell>

      <DayDetailDrawer
        day={drawerDay}
        nextDaySleepSessions={
          drawerDay
            ? (dailyItems.find((d) => d.day === shiftIsoDay(drawerDay.day, 1))?.sleep_sessions ?? [])
            : []
        }
        hrvBaseline={drawerBaselines?.hrv}
        rhrBaseline={drawerBaselines?.rhr}
        onClose={() => setDrawerDay(null)}
        onOpenSleepNight={handleOpenSleepNight}
      />
    </>
  );
}
