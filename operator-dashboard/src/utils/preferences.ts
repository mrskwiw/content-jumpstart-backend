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

/** The user's saved IANA timezone, or the browser's zone when none is saved (falls back to UTC). */
export function getPreferredTimeZone(): string {
  const saved = getPreferences().timezone;
  return saved || Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
}

/**
 * Intl formatter wrapper: uses the saved timezone, falling back to the browser zone if
 * unset/invalid. An invalid date renders as an em dash instead of throwing a RangeError
 * that would crash the row rendering it.
 */
function formatWithPreferredZone(value: string | number | Date, options: Intl.DateTimeFormatOptions): string {
  const date = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(date.getTime())) return '—';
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

/** Formats only the time of day (e.g. "9:30 PM") in the user's saved timezone. */
export function formatTime(value: string | number | Date): string {
  return formatWithPreferredZone(value, { timeStyle: 'short' });
}

/** A `datetime-local` value: `YYYY-MM-DDTHH:mm`, optionally with seconds. */
const LOCAL_INPUT_RE = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?$/;

/**
 * The wall-clock time `date` shows in `timeZone`, encoded as if it were UTC (epoch ms).
 * Throws a RangeError for an invalid zone.
 */
function wallClockMs(date: Date, timeZone: string): number {
  const parts = new Intl.DateTimeFormat('en-US', {
    timeZone,
    hourCycle: 'h23',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  }).formatToParts(date);
  const get = (type: Intl.DateTimeFormatPartTypes) => Number(parts.find(p => p.type === type)?.value);
  return Date.UTC(get('year'), get('month') - 1, get('day'), get('hour') % 24, get('minute'), get('second'));
}

/** Whether `timeZone` is a zone Intl accepts. */
function isValidZone(timeZone: string): boolean {
  try {
    new Intl.DateTimeFormat('en-US', { timeZone });
    return true;
  } catch {
    return false;
  }
}

/**
 * A stored instant as a `datetime-local` value showing wall-clock time in `timeZone`
 * (default: the saved preferred zone), so an edit field matches the times displayed by
 * {@link formatDateTime}. An invalid zone falls back to the browser zone.
 *
 * @param iso The stored timestamp.
 * @param timeZone IANA zone; defaults to {@link getPreferredTimeZone}.
 * @returns e.g. `2026-12-20T09:30`, or '' for an invalid timestamp.
 */
export function toZonedInput(iso: string, timeZone: string = getPreferredTimeZone()): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '';
  const ms = isValidZone(timeZone)
    ? wallClockMs(date, timeZone)
    : date.getTime() - date.getTimezoneOffset() * 60_000;
  return new Date(ms).toISOString().slice(0, 16);
}

/**
 * A `datetime-local` value read as wall-clock time in `timeZone` (default: the saved
 * preferred zone), as a UTC ISO timestamp. The inverse of {@link toZonedInput}; an
 * invalid zone falls back to the browser zone.
 *
 * @param local The field value, e.g. `2026-12-20T09:30`.
 * @param timeZone IANA zone; defaults to {@link getPreferredTimeZone}.
 * @returns The ISO instant, or null for an empty/malformed value.
 */
export function fromZonedInput(local: string, timeZone: string = getPreferredTimeZone()): string | null {
  const m = LOCAL_INPUT_RE.exec(local);
  if (!m) return null;
  const [, y, mo, d, h, mi, sec] = m;
  if (!isValidZone(timeZone)) {
    const browser = new Date(Number(y), Number(mo) - 1, Number(d), Number(h), Number(mi), Number(sec ?? 0));
    return Number.isNaN(browser.getTime()) ? null : browser.toISOString();
  }
  const guess = Date.UTC(Number(y), Number(mo) - 1, Number(d), Number(h), Number(mi), Number(sec ?? 0));
  if (Number.isNaN(guess)) return null;
  // The zone's offset at the guess, then re-checked at the result: the two differ only
  // when the guess and the answer sit on opposite sides of a DST change.
  const offset = wallClockMs(new Date(guess), timeZone) - guess;
  let instant = guess - offset;
  const offsetAtInstant = wallClockMs(new Date(instant), timeZone) - instant;
  if (offsetAtInstant !== offset) instant = guess - offsetAtInstant;
  return new Date(instant).toISOString();
}
