/** Input rules for the Publishing Queue form, mirrored from the server (BUGS #309). */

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

/**
 * Whether a media reference is acceptable: empty, an http(s) link with no spaces, or a
 * `media-asset://` id. Anything else (`javascript:`, a bare phrase) is refused up front.
 * @param value The media URL field.
 */
export function isValidMediaUrl(value: string): boolean {
  const v = value.trim();
  if (!v) return true;
  if (/\s/.test(v)) return false;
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
 * An empty value is "as soon as possible", not past.
 * @param local The field value, e.g. `2026-12-20T09:30`.
 * @param now Current time in ms (injectable for tests).
 */
export function isPastLocalTime(local: string, now: number = Date.now()): boolean {
  if (!local) return false;
  const t = new Date(local).getTime();
  return Number.isFinite(t) && t < now - PAST_GRACE_MS;
}

/**
 * An ISO timestamp as a `datetime-local` field value in the browser's zone.
 * @param iso The stored timestamp.
 */
export function toLocalInput(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  const p = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
}
