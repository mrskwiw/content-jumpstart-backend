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

/**
 * Headers every raw `fetch` write needs on cookie auth: the JSON content type and,
 * when signed in, the CSRF echo. Never an `Authorization` header (the session rides
 * the httpOnly cookies the browser sends itself).
 *
 * @returns a fresh header record; `X-CSRF-Token` is present only when the cookie is
 */
export function cookieFetchHeaders(): Record<string, string> {
  const token = readCsrfToken();
  return {
    'Content-Type': 'application/json',
    ...(token !== null ? { [CSRF_HEADER_NAME]: token } : {}),
  };
}

/**
 * Whether a `fetch` response is the backend's CSRF rejection (403 `code: "csrf_failed"`).
 * Reads a clone, so the caller can still consume the body.
 *
 * @param response - the response to inspect
 * @returns true only for the CSRF 403
 */
export async function isCsrfFailureResponse(response: Response): Promise<boolean> {
  if (response.status !== 403) return false;
  try {
    const body: unknown = await response.clone().json();
    return typeof body === 'object' && body !== null && (body as { code?: unknown }).code === 'csrf_failed';
  } catch {
    return false;
  }
}
