/** Input rules for the Publishing Queue form, mirrored from the server (BUGS #309). */
import { fromZonedInput, toZonedInput } from '@/utils/preferences';

/** The server's clock-skew allowance: a time this close to now is not "in the past". */
export const PAST_GRACE_MS = 60_000;

/** The ceiling when a platform has no limit of its own (the server's `GENERIC_MAX_CHARS`). */
export const DEFAULT_MAX_CHARS = 5000;

/**
 * Length as the server counts it (Unicode code points, not UTF-16 units), so an emoji is one.
 * @param text The post text.
 */
export function charCount(text: string): number {
  return Array.from(text).length;
}

/** The longest media link the server accepts (mirrors `ScheduleCreate.media_url`). */
export const MAX_MEDIA_URL_CHARS = 1500;

/**
 * Whether a media link is longer than the server accepts.
 * @param value The media URL field.
 */
export function isMediaUrlTooLong(value: string): boolean {
  return value.trim().length > MAX_MEDIA_URL_CHARS;
}

/**
 * Whether a media reference is acceptable: empty, an http(s) link with no spaces, or a
 * `media-asset://` id. Anything else (`javascript:`, a bare phrase) is refused up front.
 * @param value The media URL field.
 */
export function isValidMediaUrl(value: string): boolean {
  const v = value.trim();
  if (!v) return true;
  if (/\s/.test(v) || v.length > MAX_MEDIA_URL_CHARS) return false;
  if (v.startsWith('media-asset://')) return v.length > 'media-asset://'.length;
  try {
    const u = new URL(v);
    return (u.protocol === 'http:' || u.protocol === 'https:') && u.hostname.length > 0;
  } catch {
    return false;
  }
}

/**
 * Whether a `datetime-local` value is already past (beyond the clock-skew allowance).
 * The value is wall-clock time in the preferred zone (the zone the queue displays).
 * An empty value is "as soon as possible", not past.
 * @param local The field value, e.g. `2026-12-20T09:30`.
 * @param now Current time in ms (injectable for tests).
 * @param timeZone IANA zone the value is in; defaults to the saved preferred zone.
 */
export function isPastLocalTime(local: string, now: number = Date.now(), timeZone?: string): boolean {
  if (!local) return false;
  const iso = localInputToIso(local, timeZone);
  const t = iso ? Date.parse(iso) : Number.NaN;
  return Number.isFinite(t) && t < now - PAST_GRACE_MS;
}

/**
 * An ISO timestamp as a `datetime-local` field value in the preferred zone, matching the
 * times the queue displays (final review F4: the field used the browser zone).
 * @param iso The stored timestamp.
 * @param timeZone IANA zone; defaults to the saved preferred zone.
 */
export function toLocalInput(iso: string, timeZone?: string): string {
  return timeZone === undefined ? toZonedInput(iso) : toZonedInput(iso, timeZone);
}

/**
 * A `datetime-local` field value (wall-clock time in the preferred zone) as a UTC ISO
 * timestamp for the API.
 * @param local The field value.
 * @param timeZone IANA zone; defaults to the saved preferred zone.
 * @returns The ISO instant, or null for an empty/malformed value.
 */
export function localInputToIso(local: string, timeZone?: string): string | null {
  return timeZone === undefined ? fromZonedInput(local) : fromZonedInput(local, timeZone);
}
