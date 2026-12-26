import apiClient, { resetSessionState, waitForRefreshToSettle } from './client';
// Circular like client.ts: only called inside functions, never at module evaluation.
import { clearLegacyTokens } from './sessionUpgrade';
import type { User, LoginRequest, LoginResponse, RegisterRequest } from '@/types/api';

/** Longest the logout POST may take before the local sign-out proceeds without it. */
export const LOGOUT_TIMEOUT_MS = 5000;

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
   *   upgrade, spec §8.4). Omit it to refresh from the `cj_rt` cookie with no body.
   */
  refresh: async (refreshToken?: string): Promise<void> => {
    if (refreshToken === undefined) {
      await apiClient.post('/api/auth/refresh');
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
   * Sends no body (cookie callers always get 200). The server call is best-effort:
   * a failure is logged and swallowed so the local sign-out always completes.
   */
  logout: async (): Promise<void> => {
    // Bounded (finding: logout must not hang the UI): after LOGOUT_TIMEOUT_MS the
    // request is aborted and the local sign-out goes ahead regardless.
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const timedOut = new Promise<never>((_resolve, reject) => {
      timer = setTimeout(() => {
        controller.abort();
        reject(new Error(`Logout timed out after ${LOGOUT_TIMEOUT_MS} ms`));
      }, LOGOUT_TIMEOUT_MS);
    });
    try {
      const send = async (): Promise<void> => {
        // A refresh landing after the logout would set the cookies again.
        await waitForRefreshToSettle();
        await apiClient.post('/api/auth/logout', undefined, {
          timeout: LOGOUT_TIMEOUT_MS,
          signal: controller.signal,
        });
      };
      await Promise.race([send(), timedOut]);
    } catch (error: unknown) {
      console.warn('Server-side logout failed; clearing local session anyway', error);
    } finally {
      clearTimeout(timer);
      clearLegacyTokens();
      localStorage.removeItem('user');
    }
  },
};
