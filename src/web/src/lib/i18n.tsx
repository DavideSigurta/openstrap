import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react';
import { EN_MESSAGES, IT_MESSAGES, type TranslationKey } from './translations';

export type Locale = 'en' | 'it';
export type IntlLocale = 'en-US' | 'it-IT';
export type { TranslationKey };

const STORAGE_KEY = 'openstrap.lang';

const DICTIONARIES: Record<Locale, Record<TranslationKey, string>> = {
  en: EN_MESSAGES,
  it: IT_MESSAGES,
};

function readStoredLocale(): Locale {
  if (typeof window === 'undefined') return 'en';
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (raw === 'it' || raw === 'en') {
      return raw;
    }
  } catch {
    // Ignore storage access errors (e.g. private browsing restrictions)
  }
  return 'en';
}

export function localeToIntl(locale: Locale): IntlLocale {
  return locale === 'it' ? 'it-IT' : 'en-US';
}

export interface I18nContextValue {
  locale: Locale;
  intlLocale: IntlLocale;
  setLocale: (next: Locale) => void;
  t: (key: TranslationKey, vars?: Record<string, string | number>) => string;
}

const I18nContext = createContext<I18nContextValue | null>(null);

export function I18nProvider({ children }: { children: ReactNode }) {
  const [locale, setLocaleState] = useState<Locale>(() => readStoredLocale());

  const setLocale = useCallback((next: Locale) => {
    setLocaleState(next);
    if (typeof window !== 'undefined') {
      try {
        window.localStorage.setItem(STORAGE_KEY, next);
      } catch {
        // Ignore storage write errors
      }
    }
  }, []);

  useEffect(() => {
    if (typeof document !== 'undefined') {
      document.documentElement.lang = locale;
    }
  }, [locale]);

  const t = useCallback(
    (key: TranslationKey, vars?: Record<string, string | number>): string => {
      const template = DICTIONARIES[locale][key] ?? EN_MESSAGES[key] ?? key;
      if (!vars) return template;
      return template.replace(/\{(\w+)\}/g, (match, varName: string) => {
        const replacement = vars[varName];
        return replacement !== undefined ? String(replacement) : match;
      });
    },
    [locale],
  );

  const intlLocale = localeToIntl(locale);

  const value = useMemo<I18nContextValue>(
    () => ({ locale, intlLocale, setLocale, t }),
    [locale, intlLocale, setLocale, t],
  );

  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}

export function useI18n(): I18nContextValue {
  const ctx = useContext(I18nContext);
  if (!ctx) {
    throw new Error('useI18n must be used within an I18nProvider');
  }
  return ctx;
}
