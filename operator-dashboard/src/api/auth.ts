import apiClient, {
  beginSigningOut,
  refreshCookieSession,
  resetSessionState,
  waitForRefreshToSettle,
} from './client';
// Circular like client.ts: only called inside functions, never at module evaluation.
import { clearLegacyTokens } from './sessionUpgrade';
import { CSRF_HEADER_NAME, readCsrfToken } from './csrf';
import { getApiBaseUrl } from '@/utils/env';
import type { User, LoginRequest, LoginResponse, RegisterRequest } from '@/types/api';

/**
 * Longest the UI waits for the logout POST before the local sign-out goes ahead.
 * The request itself is never aborted (bug #347): it keeps going in the background.
 */
export const LOGOUT_TIMEOUT_MS = 5000;

/**
 * `localStorage` key set while a server logout has not been confirmed. Boot sees it
 * and logs out again before trusting the cookies (bug #347).
 */
export const LOGOUT_PENDING_KEY = 'cj_logout_pending';

const LOGOUT_PATH = '/api/auth/logout';

/** The logout request still on the wire, if any (it may outlive the UI wait). */
let logoutInFlight: Promise<void> | null = null;

/**
 * Whether a server logout was started and never confirmed with a 2xx.
 *
 * @returns true while the `cj_logout_pending` flag is set
 */
export function isLogoutPending(): boolean {
  return localStorage.getItem(LOGOUT_PENDING_KEY) === '1';
}

/** Record that a server logout is owed (set before the request goes out). */
export function markLogoutPending(): void {
  localStorage.setItem(LOGOUT_PENDING_KEY, '1');
}

/**
 * Forget the owed logout. Called on a 2xx logout answer, and after a full login,
 * whose new cookies replace the old session's.
 */
export function clearLogoutPending(): void {
  localStorage.removeItem(LOGOUT_PENDING_KEY);
}

/**
 * Send the body-less logout POST with `fetch(keepalive)` so it survives a page
 * navigation (`endSession` goes to `/login` right after). Same-origin cookies like
 * the axios client; the CSRF echo is sent when present (logout is exempt, so it is
 * harmless). Clears the pending flag on a 2xx.
 *
 * @throws Error on a non-2xx answer; the fetch's own rejection on a network failure
 */
async function sendLogoutRequest(): Promise<void> {
  const headers: Record<string, string> = {};
  const csrfToken = readCsrfToken();
  if (csrfToken !== null) headers[CSRF_HEADER_NAME] = csrfToken;
  const response = await fetch(`${getApiBaseUrl()}${LOGOUT_PATH}`, {
    method: 'POST',
    credentials: 'same-origin',
    keepalive: true,
    headers,
  });
  if (!response.ok) {
    throw new Error(`Logout failed with status ${response.status}`);
  }
  clearLogoutPending();
}

/**
 * Wait, at most {@link LOGOUT_TIMEOUT_MS}, for a logout still on the wire. A login
 * that lands before a late logout answer would have its new cookies cleared by it.
 *
 * @returns a promise that resolves once the logout settled or the wait ran out
 */
async function waitForLogoutToSettle(): Promise<void> {
  const inFlight = logoutInFlight;
  if (inFlight === null) return;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const timeout = new Promise<void>((resolve) => {
    timer = setTimeout(resolve, LOGOUT_TIMEOUT_MS);
  });
  try {
    await Promise.race([inFlight, timeout]);
  } finally {
    clearTimeout(timer);
  }
}

/** Backend `UserResponse` (alias_generator → camelCase). */
interface BackendUser {
  id: string;
  email: string;
  fullName: string;
  isActive: boolean;
  isSuperuser: boolean;
  createdAt: string;
  updatedAt?: string;
}

// Backend response type for login and register.
// Tokens are not in the body: the session is set as httpOnly cookies (AUTH-COOKIES).
interface BackendLoginResponse {
  mfa_setup_required?: boolean;
  user: BackendUser;
}

/**
 * Map the backend user record onto the frontend `User`.
 *
 * @param backendUser - `UserResponse` as serialised by the API
 * @returns the frontend user model
 */
function toUser(backendUser: BackendUser): User {
  return {
    id: backendUser.id,
    email: backendUser.email,
    fullName: backendUser.fullName,
    isSuperuser: backendUser.isSuperuser,
    isActive: backendUser.isActive,
    createdAt: backendUser.createdAt,
    updatedAt: backendUser.updatedAt,
  };
}

/**
 * Validate a login/register body and map it to `LoginResponse`. A new session has
 * begun, so the client's session-ending guard is re-armed.
 *
 * @param action - `Login` or `Registration`, for the error message
 * @param response - the axios response pieces
 * @returns `{ user, mfa_setup_required }`
 * @throws Error when the body carries no user (e.g. an HTML error page)
 */
function toLoginResponse(
  action: 'Login' | 'Registration',
  response: { data: BackendLoginResponse; status: number; headers: Record<string, unknown> }
): LoginResponse {
  const { data, status, headers } = response;
  const contentType = String(headers['content-type'] ?? headers['Content-Type'] ?? '');
  const hasUser = typeof data?.user === 'object' && data.user !== null;

  if (!hasUser) {
    const snippet = JSON.stringify(data ?? {}, null, 0).slice(0, 120);
    throw new Error(
      `${action} failed: unexpected response (status ${status}, content-type ${contentType}). Payload preview: ${snippet}`
    );
  }

  resetSessionState();
  return {
    mfa_setup_required: data.mfa_setup_required,
    user: toUser(data.user),
  };
}

export const authApi = {
  /**
   * Sign in. The server sets the session cookies; the body holds only the user.
   *
   * @param credentials - email, password and an optional TOTP code
   * @returns `{ user, mfa_setup_required }`
   */
  login: async (credentials: LoginRequest): Promise<LoginResponse> => {
    await waitForLogoutToSettle();
    await waitForRefreshToSettle();
    const response = await apiClient.post<BackendLoginResponse>('/api/auth/login', credentials);
    return toLoginResponse('Login', response);
  },

  /**
   * Create an account. An active account also gets the session cookies.
   *
   * @param registration - email, password and full name
   * @returns `{ user, mfa_setup_required }`
   */
  register: async (registration: RegisterRequest): Promise<LoginResponse> => {
    await waitForLogoutToSettle();
    await waitForRefreshToSettle();
    const response = await apiClient.post<BackendLoginResponse>('/api/auth/register', registration);
    return toLoginResponse('Registration', response);
  },

  /**
   * Ask the server who is signed in (cookie session).
   *
   * @returns the signed-in user
   * @throws AxiosError with status 401 when there is no session
   */
  me: async (): Promise<User> => {
    const { data } = await apiClient.get<BackendUser>('/api/auth/me');
    return toUser(data);
  },

  /**
   * Rotate the session. The server answers 204 and sets the new tokens as cookies.
   *
   * @param refreshToken - a legacy stored refresh token, sent in the body (one-time
   *   upgrade, spec §8.4). Omit it to refresh from the `cj_rt` cookie with no body;
   *   that goes through the client's single-flight refresh (bug #348), so login and
   *   logout see it, and it is refused once a logout has begun.
   */
  refresh: async (refreshToken?: string): Promise<void> => {
    if (refreshToken === undefined) {
      await refreshCookieSession();
      return;
    }
    await apiClient.post('/api/auth/refresh', {
      refresh_token: refreshToken,
    });
  },
  changePassword: async (
    currentPassword: string,
    newPassword: string
  ): Promise<{ status: string; message: string }> => {
    const { data } = await apiClient.post('/api/auth/change-password', {
      current_password: currentPassword,
      new_password: newPassword,
    });
    return data;
  },

  forgotPassword: async (email: string): Promise<{ status: string; message: string }> => {
    // Always resolves with a generic message — the backend never reveals whether
    // the email maps to an account (no user enumeration).
    const { data } = await apiClient.post('/api/auth/forgot-password', { email });
    return data;
  },

  resetPassword: async (
    token: string,
    newPassword: string
  ): Promise<{ status: string; message: string }> => {
    const { data } = await apiClient.post('/api/auth/reset-password', {
      token,
      new_password: newPassword,
    });
    return data;
  },

  verifyEmail: async (token: string): Promise<{ status: string; message: string }> => {
    // Confirms an account's email from the emailed link token (GAP-AUTH-02).
    // Idempotent on the backend — verifying an already-verified account succeeds.
    const { data } = await apiClient.post('/api/auth/verify-email', { token });
    return data;
  },

  resendVerification: async (email: string): Promise<{ status: string; message: string }> => {
    // Always resolves with a generic message — the backend never reveals whether the
    // email maps to an unverified account (no user enumeration).
    const { data } = await apiClient.post('/api/auth/resend-verification', { email });
    return data;
  },

  /**
   * Sign out: the server revokes the session and clears every cookie, then local
   * state is cleared.
   *
   * Sends no body (cookie callers always get 200). Order: mark the logout pending,
   * stop new refreshes, wait for an in-flight one (its Set-Cookie must not land
   * after the logout's), then send. Only the UI wait is bounded at
   * {@link LOGOUT_TIMEOUT_MS}; the request is never aborted and survives navigation
   * (bug #347). The pending flag stays set until the server answers 2xx, so the
   * next page load logs out again if this one never got through. Never rejects.
   */
  logout: async (): Promise<void> => {
    markLogoutPending();
    beginSigningOut();
    const send = (async (): Promise<void> => {
      await waitForRefreshToSettle();
      await sendLogoutRequest();
    })().catch((error: unknown) => {
      console.warn('Server-side logout failed; it is retried on the next page load', error);
    });
    const tracked = send.finally(() => {
      if (logoutInFlight === tracked) logoutInFlight = null;
    });
    logoutInFlight = tracked;

    let timer: ReturnType<typeof setTimeout> | undefined;
    const uiWait = new Promise<void>((resolve) => {
      timer = setTimeout(() => {
        console.warn(
          `Logout not confirmed after ${LOGOUT_TIMEOUT_MS} ms; signing out locally while it continues`
        );
        resolve();
      }, LOGOUT_TIMEOUT_MS);
    });
    try {
      await Promise.race([tracked, uiWait]);
    } finally {
      clearTimeout(timer);
      clearLegacyTokens();
      localStorage.removeItem('user');
    }
  },
};
