/**
 * Tests for auth API module
 */
import { describe, it, expect, beforeEach, jest } from '@jest/globals';
import type { AxiosResponse } from 'axios';
import { authApi } from '../auth';
import apiClient from '../client';

// Mock the API client
jest.mock('../client');

/** Dummy credential for the mocked client; never sent anywhere. */
const TEST_PASSWORD = 'Passw0rd!'; // pragma: allowlist secret

const mockedApiClient = apiClient as jest.Mocked<typeof apiClient>;

describe('Auth API', () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  describe('login', () => {
    it('should login successfully', async () => {
      const mockResponse = {
        data: {
          // AUTH-COOKIES: the tokens are httpOnly cookies, never in the body.
          mfa_setup_required: false,
          user: {
            id: 'user-1',
            email: 'test@example.com',
            full_name: 'Test User',
            is_active: true,
            is_superuser: false,
            createdAt: '2024-01-01T00:00:00Z',
          },
        },
        status: 200,
        headers: { 'content-type': 'application/json' },
      };

      mockedApiClient.post.mockResolvedValue(mockResponse as unknown as AxiosResponse);

      const result = await authApi.login({
        email: 'test@example.com',
        password: 'password123',
      });

      expect(apiClient.post).toHaveBeenCalledWith('/api/auth/login', {
        email: 'test@example.com',
        password: 'password123',
      });

      expect(result).not.toHaveProperty('access_token');
      expect(result).not.toHaveProperty('refresh_token');
      expect(result.user.email).toBe('test@example.com');
    });
  });

  describe('logout', () => {
    it('should clear local storage', async () => {
      // Setup localStorage with tokens
      localStorage.setItem('access_token', 'test-token');
      localStorage.setItem('refresh_token', 'test-refresh');
      localStorage.setItem('user', JSON.stringify({ id: 'user-1' }));

      await authApi.logout();

      // Verify localStorage is cleared
      expect(localStorage.getItem('access_token')).toBeNull();
      expect(localStorage.getItem('refresh_token')).toBeNull();
      expect(localStorage.getItem('user')).toBeNull();
    });

    const seedStorage = (refresh: string | null): void => {
      localStorage.setItem('access_token', 'a1');
      if (refresh !== null) localStorage.setItem('refresh_token', refresh);
      localStorage.setItem('user', JSON.stringify({ id: 'user-1' }));
    };
    const expectStorageCleared = (): void => {
      expect(localStorage.getItem('access_token')).toBeNull();
      expect(localStorage.getItem('refresh_token')).toBeNull();
      expect(localStorage.getItem('user')).toBeNull();
    };

    it('logout posts to /api/auth/logout with no body (cookie session)', async () => {
      seedStorage('r1');
      mockedApiClient.post.mockResolvedValue({ data: {} } as unknown as AxiosResponse);

      await authApi.logout();

      expect(apiClient.post).toHaveBeenCalledTimes(1);
      expect(apiClient.post).toHaveBeenCalledWith(
        '/api/auth/logout',
        undefined,
        expect.objectContaining({ timeout: 5000 })
      );
      expectStorageCleared();
    });

    it('logout clears storage when the server call fails', async () => {
      const warn = jest.spyOn(console, 'warn').mockImplementation(() => undefined);
      seedStorage('r1');
      mockedApiClient.post.mockRejectedValue(new Error('Request failed with status code 401'));
      await expect(authApi.logout()).resolves.toBeUndefined();
      expectStorageCleared();

      seedStorage('r1');
      mockedApiClient.post.mockRejectedValue(new Error('Network Error'));
      await expect(authApi.logout()).resolves.toBeUndefined();
      expectStorageCleared();
      warn.mockRestore();
    });

    it('a never-answering logout gives up after 5 s and still clears local state', async () => {
      jest.useFakeTimers();
      const warn = jest.spyOn(console, 'warn').mockImplementation(() => undefined);
      try {
        seedStorage('r1');
        mockedApiClient.post.mockImplementation(() => new Promise<never>(() => undefined));
        let settled = false;
        const done = authApi.logout().then(() => {
          settled = true;
        });

        await jest.advanceTimersByTimeAsync(4_999);
        expect(settled).toBe(false);
        await jest.advanceTimersByTimeAsync(1);
        await done;

        expect(settled).toBe(true);
        expectStorageCleared();
        const config = mockedApiClient.post.mock.calls[0][2] as { signal?: AbortSignal };
        expect(config.signal?.aborted).toBe(true);
      } finally {
        warn.mockRestore();
        jest.useRealTimers();
      }
    });

    it('logout without a stored token still calls the server (the cookies are the session)', async () => {
      seedStorage(null);
      mockedApiClient.post.mockResolvedValue({ data: {} } as unknown as AxiosResponse);

      await authApi.logout();

      expect(apiClient.post).toHaveBeenCalledWith(
        '/api/auth/logout',
        undefined,
        expect.objectContaining({ timeout: 5000 })
      );
      expectStorageCleared();
    });
  });

  describe('refresh', () => {
    it('should refresh access token', async () => {
      // AUTH-COOKIES: 204 with an empty body; the new tokens are cookies.
      const mockResponse = { data: '', status: 204 };

      mockedApiClient.post.mockResolvedValue(mockResponse as unknown as AxiosResponse);

      const result = await authApi.refresh('old-refresh-token');

      expect(apiClient.post).toHaveBeenCalledWith('/api/auth/refresh', {
        refresh_token: 'old-refresh-token',
      });

      expect(result).toBeUndefined();
    });
  });
  describe('refresh from the cookie', () => {
    it('sends no body when no legacy token is given', async () => {
      mockedApiClient.post.mockResolvedValue({ data: '', status: 204 } as unknown as AxiosResponse);

      await authApi.refresh();

      expect(apiClient.post).toHaveBeenCalledWith('/api/auth/refresh');
    });
  });

  describe('me', () => {
    it('GETs /api/auth/me and maps the user', async () => {
      mockedApiClient.get.mockResolvedValue({
        data: {
          id: 'u1',
          email: 'a@b.co',
          fullName: 'A',
          isActive: true,
          isSuperuser: false,
          createdAt: '2026-01-01T00:00:00Z',
        },
      } as unknown as AxiosResponse);

      const user = await authApi.me();

      expect(apiClient.get).toHaveBeenCalledWith('/api/auth/me');
      expect(user).toEqual({
        id: 'u1',
        email: 'a@b.co',
        fullName: 'A',
        isActive: true,
        isSuperuser: false,
        createdAt: '2026-01-01T00:00:00Z',
        updatedAt: undefined,
      });
    });
  });

  describe('register', () => {
    it('POSTs /api/auth/register and returns { user, mfa_setup_required }', async () => {
      mockedApiClient.post.mockResolvedValue({
        data: {
          mfa_setup_required: false,
          user: { id: 'u2', email: 'n@b.co', fullName: 'N', isActive: false, isSuperuser: false, createdAt: 'x' },
        },
        status: 201,
        headers: { 'content-type': 'application/json' },
      } as unknown as AxiosResponse);

      const result = await authApi.register({ email: 'n@b.co', password: TEST_PASSWORD, full_name: 'N' });

      expect(apiClient.post).toHaveBeenCalledWith('/api/auth/register', {
        email: 'n@b.co',
        password: TEST_PASSWORD,
        full_name: 'N',
      });
      expect(result.user.id).toBe('u2');
      expect(result.mfa_setup_required).toBe(false);
    });

    it('throws a descriptive error when the body has no user', async () => {
      mockedApiClient.post.mockResolvedValue({
        data: '<html>',
        status: 200,
        headers: { 'content-type': 'text/html' },
      } as unknown as AxiosResponse);

      await expect(
        authApi.register({ email: 'n@b.co', password: TEST_PASSWORD, full_name: 'N' })
      ).rejects.toThrow('Registration failed: unexpected response (status 200, content-type text/html)');
    });
  });
});
