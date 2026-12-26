/**
 * Comprehensive tests for AuthContext
 */
import { describe, it, expect, jest, beforeEach, afterEach } from '@jest/globals';
import { renderHook, act, waitFor } from '@testing-library/react';
import { AuthProvider, useAuth } from '../AuthContext';
import { AxiosError } from 'axios';
import { authApi } from '@/api/auth';
import { upgradeLegacySession } from '@/api/sessionUpgrade';
import { queryClient } from '@/providers/queryClient';
import type { LoginRequest, User, LoginResponse } from '@/types/api';

jest.mock('@/api/auth');
jest.mock('@/api/sessionUpgrade');
const mockedAuthApi = authApi as jest.Mocked<typeof authApi>;
const mockedUpgrade = upgradeLegacySession as jest.MockedFunction<typeof upgradeLegacySession>;

/** The `/me` answer when there is no session. */
const notSignedIn = (): AxiosError =>
  new AxiosError('401', '401', undefined, null, {
    data: { detail: 'Not authenticated' },
    status: 401,
    statusText: '401',
    headers: {},
    config: {} as never,
  });

describe('AuthContext', () => {
  const mockUser: User = {
    id: 'user-1',
    email: 'test@example.com',
    full_name: 'Test User',
    is_active: true,
    is_superuser: false,
    created_at: '2024-01-01T00:00:00Z',
  };

  const mockLoginResponse: LoginResponse = {
    user: mockUser,
  };

  beforeEach(() => {
    localStorage.clear();
    jest.clearAllMocks();
    jest.spyOn(console, 'error').mockImplementation(() => {});
    // AUTH-COOKIES: boot = legacy upgrade, then /me. Default: no session.
    mockedUpgrade.mockResolvedValue('none');
    mockedAuthApi.me.mockRejectedValue(notSignedIn());
  });

  afterEach(() => {
    (console.error as jest.Mock).mockRestore();
  });

  describe('Provider initialization', () => {
    it('should start with null user and loading true', async () => {
      const { result } = renderHook(() => useAuth(), {
        wrapper: AuthProvider,
      });

      await waitFor(() => {
        expect(result.current.isLoading).toBe(false);
      });

      expect(result.current.user).toBeNull();
      expect(result.current.isAuthenticated).toBe(false);
    });

    it('should load the user from /me on mount', async () => {
      mockedAuthApi.me.mockResolvedValue(mockUser);

      const { result } = renderHook(() => useAuth(), {
        wrapper: AuthProvider,
      });

      await waitFor(() => {
        expect(result.current.isLoading).toBe(false);
      });

      expect(result.current.user).toEqual(mockUser);
      expect(result.current.isAuthenticated).toBe(true);
    });

    it('should handle invalid JSON in localStorage gracefully', async () => {
      localStorage.setItem('user', 'invalid json');

      const { result } = renderHook(() => useAuth(), {
        wrapper: AuthProvider,
      });

      await waitFor(() => {
        expect(result.current.isLoading).toBe(false);
      });

      expect(result.current.user).toBeNull();
      expect(console.error).toHaveBeenCalled();
    });

    it('should not set user when /me says there is no session, even with a cached user', async () => {
      localStorage.setItem('user', JSON.stringify(mockUser));

      const { result } = renderHook(() => useAuth(), {
        wrapper: AuthProvider,
      });

      await waitFor(() => {
        expect(result.current.isLoading).toBe(false);
      });

      expect(result.current.user).toBeNull();
    });
  });

  describe('login', () => {
    it('should login successfully and store only the user (tokens are cookies)', async () => {
      mockedAuthApi.login.mockResolvedValue(mockLoginResponse);

      const { result } = renderHook(() => useAuth(), {
        wrapper: AuthProvider,
      });

      await waitFor(() => {
        expect(result.current.isLoading).toBe(false);
      });

      const credentials: LoginRequest = {
        email: 'test@example.com',
        password: 'password123',
      };

      await act(async () => {
        await result.current.login(credentials);
      });

      expect(mockedAuthApi.login).toHaveBeenCalledWith(credentials);
      expect(result.current.user).toEqual(mockUser);
      expect(result.current.isAuthenticated).toBe(true);
      expect(localStorage.getItem('access_token')).toBeNull();
      expect(localStorage.getItem('refresh_token')).toBeNull();
      expect(localStorage.getItem('user')).toBe(JSON.stringify(mockUser));
    });

    it('should clear stale query cache on login (fresh start for the new user)', async () => {
      mockedAuthApi.login.mockResolvedValue(mockLoginResponse);
      // A leftover cache entry from a previous session on the same tab.
      queryClient.setQueryData(['projects'], { items: [{ id: 'p-prev' }] });

      const { result } = renderHook(() => useAuth(), { wrapper: AuthProvider });
      await waitFor(() => expect(result.current.isLoading).toBe(false));

      await act(async () => {
        await result.current.login({ email: 'test@example.com', password: 'password123' });
      });

      expect(queryClient.getQueryData(['projects'])).toBeUndefined();
    });

    it('should throw error if login response is missing the user', async () => {
      mockedAuthApi.login.mockResolvedValue({
        ...mockLoginResponse,
        user: undefined as unknown as User,
      });

      const { result } = renderHook(() => useAuth(), {
        wrapper: AuthProvider,
      });

      await waitFor(() => {
        expect(result.current.isLoading).toBe(false);
      });

      await expect(
        act(async () => {
          await result.current.login({ email: 'test@example.com', password: 'pass' });
        })
      ).rejects.toThrow('Login failed');
    });

    it('should throw error if login API call fails', async () => {
      const error = new Error('Network error');
      mockedAuthApi.login.mockRejectedValue(error);

      const { result } = renderHook(() => useAuth(), {
        wrapper: AuthProvider,
      });

      await waitFor(() => {
        expect(result.current.isLoading).toBe(false);
      });

      await expect(
        act(async () => {
          await result.current.login({ email: 'test@example.com', password: 'pass' });
        })
      ).rejects.toThrow('Network error');

      expect(console.error).toHaveBeenCalledWith('Login failed:', error);
    });
  });

  describe('logout', () => {
    it('should logout successfully and clear user', async () => {
      mockedAuthApi.logout.mockResolvedValue(undefined);
      mockedAuthApi.me.mockResolvedValue(mockUser);

      const { result } = renderHook(() => useAuth(), {
        wrapper: AuthProvider,
      });

      await waitFor(() => {
        expect(result.current.user).toEqual(mockUser);
      });

      await act(async () => {
        await result.current.logout();
      });

      expect(mockedAuthApi.logout).toHaveBeenCalled();
      expect(result.current.user).toBeNull();
      expect(result.current.isAuthenticated).toBe(false);
    });

    it('should clear the query cache on logout (no cross-user data leak)', async () => {
      mockedAuthApi.logout.mockResolvedValue(undefined);
      mockedAuthApi.me.mockResolvedValue(mockUser);
      // Seed the singleton cache as if the prior operator had loaded data.
      queryClient.setQueryData(['clients'], [{ id: 'c-prev' }]);

      const { result } = renderHook(() => useAuth(), { wrapper: AuthProvider });
      await waitFor(() => expect(result.current.user).toEqual(mockUser));

      await act(async () => {
        await result.current.logout();
      });

      expect(queryClient.getQueryData(['clients'])).toBeUndefined();
    });

    it('should clear user even if logout API call fails', async () => {
      mockedAuthApi.logout.mockRejectedValue(new Error('API error'));
      mockedAuthApi.me.mockResolvedValue(mockUser);

      const { result } = renderHook(() => useAuth(), {
        wrapper: AuthProvider,
      });

      await waitFor(() => {
        expect(result.current.user).toEqual(mockUser);
      });

      // Error will propagate from logout, but user should still be cleared
      await act(async () => {
        try {
          await result.current.logout();
        } catch {
          // Expected error from API call
        }
      });

      expect(result.current.user).toBeNull();
    });
  });

  describe('useAuth hook', () => {
    it('should throw error when used outside AuthProvider', () => {
      expect(() => {
        renderHook(() => useAuth());
      }).toThrow('useAuth must be used within an AuthProvider');
    });
  });
});
