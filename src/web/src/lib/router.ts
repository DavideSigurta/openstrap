import { useCallback, useEffect, useState } from 'react';

export type AppRoute =
  | '/'
  | '/sleep'
  | '/steps'
  | '/workouts'
  | '/heart'
  | '/lab'
  | '/export'
  | '/settings'
  | '/guide';

const VALID_ROUTES = new Set<AppRoute>([
  '/',
  '/sleep',
  '/steps',
  '/workouts',
  '/heart',
  '/lab',
  '/export',
  '/settings',
  '/guide',
]);

export function normalizeRoute(pathname: string): AppRoute {
  const clean = pathname.length > 1 && pathname.endsWith('/') ? pathname.slice(0, -1) : pathname;
  if (VALID_ROUTES.has(clean as AppRoute)) {
    return clean as AppRoute;
  }
  return '/';
}

export function useRouter(): {
  route: AppRoute;
  navigate: (next: AppRoute) => void;
} {
  const [route, setRoute] = useState<AppRoute>(() =>
    typeof window !== 'undefined' ? normalizeRoute(window.location.pathname) : '/',
  );

  useEffect(() => {
    const onPopState = () => {
      setRoute(normalizeRoute(window.location.pathname));
    };
    window.addEventListener('popstate', onPopState);
    return () => window.removeEventListener('popstate', onPopState);
  }, []);

  const navigate = useCallback((next: AppRoute) => {
    const target = normalizeRoute(next);
    if (window.location.pathname !== target) {
      window.history.pushState({}, '', target);
    }
    setRoute(target);
  }, []);

  return { route, navigate };
}
