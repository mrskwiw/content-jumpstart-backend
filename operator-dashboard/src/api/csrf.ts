/**
 * Double-submit CSRF token (AUTH-COOKIES spec §7.4, §8.1).
 *
 * The server sets `cj_csrf` as the one session cookie scripts can read; every
 * cookie-authenticated write must echo it in the `X-CSRF-Token` header.
 */

/** Name of the readable CSRF cookie the backend sets at login, register and refresh. */
export const CSRF_COOKIE_NAME = 'cj_csrf';

/** Request header the backend compares against the `cj_csrf` cookie. */
export const CSRF_HEADER_NAME = 'X-CSRF-Token';

/**
 * Read the CSRF token from `document.cookie`.
 *
 * @returns the `cj_csrf` value, or `null` when the cookie is absent or empty
 *   (signed out, or outside a browser).
 */
export function readCsrfToken(): string | null {
  if (typeof document === 'undefined') return null;
  for (const part of document.cookie.split(';')) {
    const separator = part.indexOf('=');
    if (separator === -1) continue;
    if (part.slice(0, separator).trim() !== CSRF_COOKIE_NAME) continue;
    // The token is url-safe base64, so it needs no decoding.
    const value = part.slice(separator + 1).trim();
    return value === '' ? null : value;
  }
  return null;
}
