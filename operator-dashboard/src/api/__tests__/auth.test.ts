/**
 * Tests for auth API module
 */
import { describe, it, expect, beforeEach, jest } from '@jest/globals';
import type { AxiosResponse } from 'axios';
import { authApi } from '../auth';
import apiClient from '../client';

// Mock the API client
jest.mock('../client');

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

    it('logout posts the refresh token to /api/auth/logout', async () => {
      seedStorage('r1');
      mockedApiClient.post.mockResolvedValue({ data: {} } as unknown as AxiosResponse);

      await authApi.logout();

      expect(apiClient.post).toHaveBeenCalledTimes(1);
      expect(apiClient.post).toHaveBeenCalledWith('/api/auth/logout', { refresh_token: 'r1' });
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

    it('logout without a refresh token skips the call', async () => {
      seedStorage(null);

      await authApi.logout();

      expect(apiClient.post).not.toHaveBeenCalled();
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
});
