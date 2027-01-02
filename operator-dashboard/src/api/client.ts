import axios, {
  AxiosError,
  AxiosHeaders,
  type AxiosInstance,
  type AxiosResponse,
  type InternalAxiosRequestConfig,
} from 'axios';
import { setupMockInterceptor } from '@/mocks/handlers';
import { getApiBaseUrl, getUseMocksEnabled } from '@/utils/env';
import { CSRF_HEADER_NAME, readCsrfToken } from './csrf';
// Circular on purpose: auth.ts uses this client, and the session-ending path below
// calls authApi.logout(). Both sides only touch the other inside functions, never at
// module evaluation, so the cycle is safe under ESM live bindings and CJS (jest).
import { authApi } from './auth';
import { readTopupReturn } from '@/utils/topupReturn';
import { clearLegacyTokens } from './sessionUpgrade';

const API_URL = getApiBaseUrl();
const USE_MOCKS = getUseMocksEnabled();

/**
 * Session model (AUTH-COOKIES spec §8.1): the browser holds the session in httpOnly
 * cookies that it sends on its own (same origin, so no `withCredentials`). This
 * client never reads a token and never sends `Authorization`; it only echoes the
 * readable `cj_csrf` cookie in `X-CSRF-Token` on writes.
 */

const WRITE_METHODS: ReadonlySet<string> = new Set(['post', 'put', 'patch', 'delete']);

const REFRESH_PATH = '/api/auth/refresh';
const LOGIN_PATH = '/api/auth/login';
const LOGOUT_PATH = '/api/auth/logout';
const REGISTER_PATH = '/api/auth/register';
const ME_PATH = '/api/auth/me';
const LOGIN_PAGE = '/login';

/** Requests that never trigger a refresh on 401: the session calls themselves. */
const NO_REFRESH_PATHS: ReadonlySet<string> = new Set([REFRESH_PATH, LOGIN_PATH, LOGOUT_PATH]);

/** CSRF-exempt session calls: a `csrf_failed` there is not a stale-cookie problem. */
const CSRF_EXEMPT_PATHS: ReadonlySet<string> = new Set([LOGIN_PATH, REGISTER_PATH, LOGOUT_PATH]);

/**
 * Signed-out auth routes (ruling R8). A stale session cookie makes the CSRF check
 * apply to them; once logout clears the cookies, a single retry goes through.
 */
const SIGNED_OUT_AUTH_PATHS: ReadonlySet<string> = new Set([
  '/api/auth/forgot-password',
  '/api/auth/reset-password',
  '/api/auth/verify-email',
  '/api/auth/resend-verification',
]);

/** Request config with the client's own retry markers. */
interface RetryableConfig extends InternalAxiosRequestConfig {
  _retry?: boolean;
  _csrfRetry?: boolean;
}

/** Shape of the CSRF failure body (backend `csrf_protection.py`). */
interface CsrfFailureBody {
  code?: unknown;
}

/** The one in-flight cookie refresh, shared by every request that got a 401. */
let refreshInFlight: Promise<void> | null = null;

/**
 * The session-ending sequence, once started. Sticky until {@link resetSessionState}:
 * the navigation reloads the page anyway, and staying set is what keeps late or
 * parallel failures from logging out or navigating a second time.
 */
let sessionEnding: Promise<void> | null = null;

/**
 * Set once a logout has begun (bug #348): no new cookie refresh may start, since a
 * refresh answered after the logout would mint a fresh, unrevoked session. Sticky
 * until {@link resetSessionState} (the next login or register).
 */
let signingOut = false;

/** Rejection of a refresh asked for after a logout began; no request was sent. */
export class SigningOutError extends Error {
  constructor() {
    super('Signing out: the session refresh was not started');
    this.name = 'SigningOutError';
  }
}

/**
 * Re-arm the session-ending path for a new session. Called after a successful
 * login or register (and by tests between cases).
 */
export function resetSessionState(): void {
  refreshInFlight = null;
  sessionEnding = null;
  signingOut = false;
}

/**
 * Mark that a logout has begun, so no new cookie refresh starts from here on. An
 * in-flight refresh is left alone; logout waits for it with
 * {@link waitForRefreshToSettle}.
 */
export function beginSigningOut(): void {
  signingOut = true;
}

/**
 * Wait until no cookie refresh is in flight. Login, register and logout call this
 * first so their Set-Cookie lands last: a refresh response that arrives after them
 * would otherwise overwrite (204) or clear (401) the new session's cookies.
 *
 * @returns a promise that resolves once the current refresh, if any, has settled
 *   (its outcome is ignored here; its own callers handle it)
 */
export async function waitForRefreshToSettle(): Promise<void> {
  const inFlight = refreshInFlight;
  if (inFlight === null) return;
  try {
    await inFlight;
  } catch {
    // The refresh's failure belongs to the requests that started it.
  }
}

/**
 * Path part of a request URL, whether relative (`/api/x?y=1`) or absolute.
 *
 * @param url - the axios request URL
 * @returns the pathname, e.g. `/api/x`
 */
function pathOf(url: string | undefined): string {
  return new URL(url ?? '', 'http://placeholder.invalid').pathname;
}

/**
 * Whether an error is the backend's CSRF rejection (403 `code: "csrf_failed"`).
 *
 * @param error - any rejection value
 * @returns true for the CSRF 403, keyed on `code` rather than the prose
 */
export function isCsrfFailure(error: unknown): boolean {
  if (!(error instanceof AxiosError) || error.response?.status !== 403) return false;
  const body: unknown = error.response.data;
  return typeof body === 'object' && body !== null && (body as CsrfFailureBody).code === 'csrf_failed';
}

/**
 * Whether a failed refresh means the session is really over: HTTP 401 (no valid
 * refresh token) or the 403 `csrf_failed` (stale cookies). A network error, 5xx or
 * 429 is not: the refresh token may still be valid, so the session is kept.
 *
 * @param error - the refresh call's rejection
 * @returns true only for the two auth failures that should end the session
 */
export function isSessionAuthFailure(error: unknown): boolean {
  if (isCsrfFailure(error)) return true;
  return error instanceof AxiosError && error.response?.status === 401;
}

/**
 * Remove every locally cached piece of the old session. The tokens are legacy
 * (pre-cookie) leftovers; `user` is the first-paint cache.
 */
function clearLocalSession(): void {
  clearLegacyTokens();
  localStorage.removeItem('user');
}

/**
 * End an unrecoverable session exactly once: server logout (clears the cookies),
 * drop the local state, and go to `/login`. Concurrent and later callers share the
 * first call's promise, so parallel failures produce one logout and one navigation
 * (Review Focus 1/3).
 *
 * @returns a promise that settles once the logout call has finished
 */
export function endSession(): Promise<void> {
  if (sessionEnding === null) {
    sessionEnding = (async () => {
      await authApi.logout();
      clearLocalSession();
      if (window.location.pathname !== LOGIN_PAGE) {
        window.location.href = LOGIN_PAGE;
      }
    })();
  }
  return sessionEnding;
}

class ApiClient {
  private client: AxiosInstance;

  constructor() {
    this.client = axios.create({
      baseURL: API_URL,
      headers: {
        'Content-Type': 'application/json',
      },
    });

    // Setup mock interceptor if mocks are enabled
    if (USE_MOCKS) {
      setupMockInterceptor(this.client);
    }

    // Request interceptor - CSRF header on writes; no Authorization header ever.
    this.client.interceptors.request.use(
      (config: InternalAxiosRequestConfig) => {
        const method = (config.method ?? 'get').toLowerCase();
        const token = WRITE_METHODS.has(method) ? readCsrfToken() : null;
        config.headers = AxiosHeaders.from(config.headers);
        // Re-read on every send: a retried request must carry the CURRENT cookie
        // (rotated by a refresh, or gone after logout), never its first attempt's.
        if (token !== null) {
          config.headers.set(CSRF_HEADER_NAME, token);
        } else {
          config.headers.delete(CSRF_HEADER_NAME);
        }
        return config;
      },
      (error: unknown) => Promise.reject(error)
    );

    this.client.interceptors.response.use(
      (response) => response,
      (error: unknown) => this.handleError(error)
    );
  }

  /**
   * One body-less `POST /api/auth/refresh`, shared by every caller while it runs.
   * Refused (no request) once a logout has begun.
   *
   * @returns a promise that resolves when the cookies are rotated, rejects otherwise
   *   (with {@link SigningOutError} when a logout has begun)
   */
  refreshSession(): Promise<void> {
    if (refreshInFlight === null) {
      if (signingOut) return Promise.reject(new SigningOutError());
      refreshInFlight = this.client
        .post(REFRESH_PATH)
        .then(() => undefined)
        .finally(() => {
          refreshInFlight = null;
        });
    }
    return refreshInFlight;
  }

  /**
   * Response-error policy: entitlement redirect (402), CSRF recovery (403, R8), and
   * refresh-then-retry (401).
   *
   * @param error - the rejected request's error
   * @returns the retried response, or a rejection carrying the original error
   */
  private async handleError(error: unknown): Promise<AxiosResponse> {
    if (!(error instanceof AxiosError) || error.config === undefined) {
      throw error;
    }
    const originalRequest: RetryableConfig = error.config;
    const path = pathOf(originalRequest.url);
    const status = error.response?.status;

    // Entitlement gate: the backend answers 402 `account_expired` on EVERY
    // endpoint an expired account is not allowed to reach, so catching it here
    // — rather than per-page — is what makes the redirect hold no matter which
    // request happens to fire first. Keyed on `code`, not the prose, and not on
    // 402 alone (a future billing error could reuse the status).
    if (status === 402) {
      const detail: unknown = (error.response?.data as { detail?: unknown } | undefined)?.detail;
      if (typeof detail === 'object' && detail !== null) {
        const { code, subscribe_path: subscribePath } = detail as { code?: unknown; subscribe_path?: unknown };
        if (code === 'account_expired') {
          const target = typeof subscribePath === 'string' && subscribePath !== '' ? subscribePath : '/subscribe';
          // Guard against a redirect loop if /subscribe itself ever 402s.
          if (window.location.pathname !== target) {
            // Just back from paying, with the credits still on their way: note it while
            // the URL says so, and /subscribe confirms the payment instead of selling.
            readTopupReturn();
            window.location.href = target;
          }
          throw error;
        }
      }
    }

    // The refresh call's own failures belong to whoever asked for it (the 401 path
    // below, the legacy upgrade, the activity refresh).
    if (path === REFRESH_PATH) {
      throw error;
    }

    // Stale cookies without a matching CSRF token (spec §7.5, ruling R8).
    if (isCsrfFailure(error) && !CSRF_EXEMPT_PATHS.has(path)) {
      if (SIGNED_OUT_AUTH_PATHS.has(path)) {
        if (originalRequest._csrfRetry === true) throw error;
        originalRequest._csrfRetry = true;
        await authApi.logout();
        return this.client(originalRequest);
      }
      await endSession();
      throw error;
    }

    if (status === 401 && originalRequest._retry !== true && !NO_REFRESH_PATHS.has(path)) {
      // No readable cj_csrf means no live cookie session (it lives as long as cj_rt),
      // so the boot probe's 401 is already the answer: skip a refresh that can only
      // fail, and whose failure response would clear cookies a concurrent login just
      // set. The legacy upgrade refreshes with a body token on its own, not here.
      if (path === ME_PATH && readCsrfToken() === null) {
        throw error;
      }
      // A logout has begun: the 401 is the answer; a refresh now could re-mint the
      // session the logout is revoking (bug #348).
      if (signingOut) {
        throw error;
      }
      originalRequest._retry = true;
      try {
        await this.refreshSession();
      } catch (refreshError: unknown) {
        if (path === ME_PATH) {
          // Boot probe: signed out is an answer, not a failure — AuthContext shows
          // the login page itself. Stale cookies still get cleared (spec §7.5).
          if (isCsrfFailure(refreshError)) await authApi.logout();
          // A refresh that could not be answered (network, 5xx, 429) is not "signed
          // out": surface it so boot keeps the cached user instead of signing out.
          throw isSessionAuthFailure(refreshError) ? error : refreshError;
        }
        if (isSessionAuthFailure(refreshError)) {
          await endSession();
          throw refreshError;
        }
        // Transient refresh failure (network, 5xx, 429): keep the session, and report
        // the refresh's own error rather than the 401, which would read as a
        // permission refusal and not be retried (bug #349).
        throw refreshError;
      }
      return this.client(originalRequest);
    }

    throw error;
  }

  getInstance(): AxiosInstance {
    return this.client;
  }
}

const apiClient = new ApiClient();

/**
 * Refresh the cookie session (body-less) through the client's single-flight: one
 * request however many callers, visible to {@link waitForRefreshToSettle}, and
 * refused once a logout has begun (bug #348). The legacy body-token upgrade does
 * not use this.
 *
 * @returns a promise that resolves when the cookies are rotated
 */
export function refreshCookieSession(): Promise<void> {
  return apiClient.refreshSession();
}

export default apiClient.getInstance();
