import { loadSettings } from '@/hooks/usePersistedSettings';

/** Settings section name for UI preferences (`cj:settings:preferences`). */
export const PREFERENCES_SECTION = 'preferences';

/** Saved UI preferences. `timezone` is an IANA zone, or '' for the browser's zone. */
export interface Preferences {
  timezone: string;
  compactView: boolean;
  autoRefresh: boolean;
  [key: string]: string | boolean;
}

/** Defaults used until the user saves Preferences. */
export const PREFERENCE_DEFAULTS: Preferences = { timezone: '', compactView: false, autoRefresh: true };

/** Reads the saved preferences (validated, merged over defaults) from localStorage. */
export function getPreferences(): Preferences {
  return loadSettings(PREFERENCES_SECTION, PREFERENCE_DEFAULTS);
}

/**
 * Returns a React Query `refetchInterval` that polls every `ms` while the
 * saved Auto-refresh preference is on and stops (false) when it is off.
 * The preference is read on every evaluation, so saving takes effect without
 * remounting the query.
 *
 * @param ms Polling interval in milliseconds.
 */
export function autoRefreshInterval(ms: number): () => number | false {
  return () => (getPreferences().autoRefresh ? ms : false);
}

/** Intl formatter wrapper: uses the saved timezone, falling back to the browser zone if unset/invalid. */
function formatWithPreferredZone(value: string | number | Date, options: Intl.DateTimeFormatOptions): string {
  const date = value instanceof Date ? value : new Date(value);
  const { timezone } = getPreferences();
  try {
    return new Intl.DateTimeFormat('en-US', timezone ? { ...options, timeZone: timezone } : options).format(date);
  } catch {
    return new Intl.DateTimeFormat('en-US', options).format(date);
  }
}

/**
 * Formats a date (e.g. "Dec 19, 2026") in the user's saved timezone.
 *
 * @param value ISO string, epoch ms or Date.
 * @param withYear Include the year (default true).
 */
export function formatDate(value: string | number | Date, withYear = true): string {
  return formatWithPreferredZone(value, { month: 'short', day: 'numeric', ...(withYear ? { year: 'numeric' } : {}) });
}

/** Formats a date and time (e.g. "Dec 19, 2026, 9:30 PM") in the user's saved timezone. */
export function formatDateTime(value: string | number | Date): string {
  return formatWithPreferredZone(value, { dateStyle: 'medium', timeStyle: 'short' });
}
