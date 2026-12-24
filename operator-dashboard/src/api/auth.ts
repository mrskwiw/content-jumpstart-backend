import apiClient from './client';
import type { User, LoginRequest, LoginResponse, RefreshTokenResponse } from '@/types/api';

// Backend response type — backend UserResponse uses alias_generator (camelCase)
interface BackendLoginResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;
  mfa_setup_required?: boolean;
  mfa_setup_token?: string;
  user: {
    id: string;
    email: string;
    fullName: string;
    isActive: boolean;
    isSuperuser: boolean;
    createdAt: string;
    updatedAt?: string;
  };
}

export const authApi = {
  login: async (credentials: LoginRequest): Promise<LoginResponse> => {
    const { data, status, headers } = await apiClient.post<BackendLoginResponse>('/api/auth/login', credentials);

    const contentType = headers['content-type'] || headers['Content-Type'] || '';
    const hasTokens =
      typeof data?.access_token === 'string' &&
      typeof data?.refresh_token === 'string' &&
      typeof data?.user === 'object';

    if (!hasTokens) {
      const snippet = JSON.stringify(data ?? {}, null, 0).slice(0, 120);
      throw new Error(
        `Login failed: unexpected response (status ${status}, content-type ${contentType}). Payload preview: ${snippet}`
      );
    }

    const backendUser = data.user;
    const user: User = {
      id: backendUser.id,
      email: backendUser.email,
      fullName: backendUser.fullName,
      isSuperuser: backendUser.isSuperuser,
      isActive: backendUser.isActive,
      createdAt: backendUser.createdAt,
      updatedAt: backendUser.updatedAt,
    };

    return {
      access_token: data.access_token,
      refresh_token: data.refresh_token,
      token_type: data.token_type,
      mfa_setup_required: data.mfa_setup_required,
      mfa_setup_token: data.mfa_setup_token,
      user,
    };
  },

  refresh: async (refreshToken: string): Promise<RefreshTokenResponse> => {
    const { data } = await apiClient.post<RefreshTokenResponse>('/api/auth/refresh', {
      refresh_token: refreshToken,
    });
    return data;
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
   * Sign out: revoke the session server-side, then clear local credentials.
   *
   * The server call is best-effort. Any failure (400 missing token, 401, 409 legacy
   * token without jti, network error) is logged and swallowed so the local sign-out
   * always completes. Without a stored refresh token no request is made.
   */
  logout: async (): Promise<void> => {
    try {
      const refreshToken = localStorage.getItem('refresh_token');
      if (refreshToken) {
        await apiClient.post('/api/auth/logout', { refresh_token: refreshToken });
      }
    } catch (error: unknown) {
      console.warn('Server-side logout failed; clearing local session anyway', error);
    } finally {
      localStorage.removeItem('access_token');
      localStorage.removeItem('refresh_token');
      localStorage.removeItem('user');
    }
  },
};
