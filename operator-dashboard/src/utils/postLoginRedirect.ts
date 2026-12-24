const DASHBOARD_ROOT = '/dashboard';

function isSafeDashboardPath(path: string): boolean {
  // eslint-disable-next-line no-control-regex
  if (/[\\\u0000-\u001f\u007f]/.test(path)) return false;
  if (!path.startsWith(DASHBOARD_ROOT)) return false;
  const next = path.charAt(DASHBOARD_ROOT.length);
  if (next !== '' && next !== '/' && next !== '?' && next !== '#') return false;
  const pathname = path.split(/[?#]/, 1)[0] ?? '';
  return !pathname.split('/').some((seg) => seg === '..' || seg === '.');
}

/**
 * Validate a `next` redirect target taken from the URL.
 *
 * Only same-origin relative paths under `/dashboard` are honored. Absolute URLs,
 * protocol-relative (`//host`), backslash tricks, control characters, dot-segments
 * and percent-encoded variants of those (checked after decoding) all fall back.
 *
 * @param raw - The raw `next` query value (already URL-decoded once by URLSearchParams).
 * @returns The safe path, or `/dashboard` when `raw` is missing or unsafe.
 */
export function safePostLoginPath(raw: string | null | undefined): string {
  if (!raw || !isSafeDashboardPath(raw)) return DASHBOARD_ROOT;
  let decoded: string;
  try {
    decoded = decodeURIComponent(raw);
  } catch {
    return DASHBOARD_ROOT;
  }
  return isSafeDashboardPath(decoded) ? raw : DASHBOARD_ROOT;
}

/**
 * Build the login URL for a signed-out visitor, preserving a dashboard deep link.
 *
 * @param pathname - The location pathname the visitor tried to open.
 * @param search - The location search string (including leading `?`, or empty).
 * @returns `/login?next=<encoded path>` for dashboard locations, otherwise `/login`.
 */
export function loginPathFor(pathname: string, search: string): string {
  const target = `${pathname}${search}`;
  if (!isSafeDashboardPath(target)) return '/login';
  return `/login?next=${encodeURIComponent(target)}`;
}
