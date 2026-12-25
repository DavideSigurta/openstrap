import type { Locale } from './i18n';

/**
 * Canonical sport catalog from `docs/DESIGN_SYSTEM.md` §4.
 * Fully backward-compatible with `cardio` stored by early iOS builds.
 */

export interface SportOption {
  slug: string;
  label: string;
}

const CANONICAL_SLUGS = [
  'padel',
  'strength',
  'cycling',
  'walking',
  'hiit',
  'mobility',
  'other',
  'running',
] as const;

const SPORT_LABELS_BY_LOCALE: Record<Locale, Record<string, string>> = {
  en: {
    padel: 'Padel',
    strength: 'Strength',
    cycling: 'Cycling',
    walking: 'Walking',
    hiit: 'HIIT',
    mobility: 'Mobility',
    other: 'Other',
    running: 'Running',
    cardio: 'Cardio',
  },
  it: {
    padel: 'Padel',
    strength: 'Pesi',
    cycling: 'Cyclette',
    walking: 'Camminata',
    hiit: 'HIIT',
    mobility: 'Mobilità',
    other: 'Altro',
    running: 'Corsa',
    cardio: 'Cardio',
  },
};

const CANONICAL_SPORTS_BY_LOCALE: Record<Locale, readonly SportOption[]> = {
  en: CANONICAL_SLUGS.map((slug) => ({ slug, label: SPORT_LABELS_BY_LOCALE.en[slug] ?? slug })),
  it: CANONICAL_SLUGS.map((slug) => ({ slug, label: SPORT_LABELS_BY_LOCALE.it[slug] ?? slug })),
};

export const CANONICAL_SPORTS: readonly SportOption[] = CANONICAL_SPORTS_BY_LOCALE.en;

export function getCanonicalSports(locale: Locale = 'en'): readonly SportOption[] {
  return CANONICAL_SPORTS_BY_LOCALE[locale];
}

export function getSportLabel(slug: string | null | undefined, locale: Locale = 'en'): string {
  const map = SPORT_LABELS_BY_LOCALE[locale];
  if (!slug) return map.other ?? 'Other';
  const normalized = slug.trim().toLowerCase();
  return map[normalized] ?? slug;
}
