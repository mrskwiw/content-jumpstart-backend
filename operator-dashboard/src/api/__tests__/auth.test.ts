/**
 * Tests for auth API module
 */
import { describe, it, expect, beforeEach, afterEach, jest } from '@jest/globals';
import type { AxiosResponse } from 'axios';
import { authApi, isLogoutPending, LOGOUT_PENDING_KEY } from '../auth';
import apiClient, * as clientModule from '../client';

// Mock the API client
jest.mock('../client');

/** Dummy credential for the mocked client; never sent anywhere. */
const TEST_PASSWORD = 'Passw0rd!'; // pragma: allowlist secret

const mockedApiClient = apiClient as jest.Mocked<typeof apiClient>;
const mockedClient = clientModule as jest.Mocked<typeof clientModule>;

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
    const realFetch = global.fetch;
    let fetchMock: jest.MockedFunction<typeof fetch>;

    /** A Response-like answer with just what logout reads. */
    const answer = (status: number): Response =>
      ({ ok: status >= 200 && status < 300, status } as unknown as Response);

    beforeEach(() => {
      localStorage.clear();
      document.cookie = 'cj_csrf=; path=/; expires=Thu, 01 Jan 1970 00:00:00 GMT';
      fetchMock = jest.fn<typeof fetch>();
      global.fetch = fetchMock;
    });

    afterEach(() => {
      global.fetch = realFetch;
      document.cookie = 'cj_csrf=; path=/; expires=Thu, 01 Jan 1970 00:00:00 GMT';
      localStorage.clear();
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
    /** The init the logout fetch was sent with. */
    const sentInit = (): RequestInit => fetchMock.mock.calls[0][1] as RequestInit;

    it('should clear local storage', async () => {
      fetchMock.mockResolvedValue(answer(200));
      seedStorage('test-refresh');

      await authApi.logout();

      expectStorageCleared();
    });

    it('sends one keepalive POST to /api/auth/logout with no body, no abort signal, and the CSRF echo', async () => {
      document.cookie = 'cj_csrf=tok123; path=/';
      seedStorage('r1');
      fetchMock.mockResolvedValue(answer(200));

      await authApi.logout();

      expect(fetchMock).toHaveBeenCalledTimes(1);
      expect(String(fetchMock.mock.calls[0][0])).toMatch(/\/api\/auth\/logout$/);
      const init = sentInit();
      expect(init.method).toBe('POST');
      expect(init.keepalive).toBe(true);
      expect(init.credentials).toBe('same-origin');
      expect(init.body).toBeUndefined();
      expect(init.signal).toBeUndefined();
      expect((init.headers as Record<string, string>)['X-CSRF-Token']).toBe('tok123');
      expect(apiClient.post).not.toHaveBeenCalled();
      expectStorageCleared();
    });

    it('omits X-CSRF-Token when there is no cj_csrf cookie (the cookies are still the session)', async () => {
      seedStorage(null);
      fetchMock.mockResolvedValue(answer(200));

      await authApi.logout();

      expect(fetchMock).toHaveBeenCalledTimes(1);
      expect((sentInit().headers as Record<string, string>)['X-CSRF-Token']).toBeUndefined();
      expectStorageCleared();
    });

    it('sets the logout-pending flag before sending and clears it on a 200', async () => {
      let flagAtSend: string | null = null;
      fetchMock.mockImplementation(async () => {
        flagAtSend = localStorage.getItem(LOGOUT_PENDING_KEY);
        return answer(200);
      });

      await authApi.logout();

      expect(flagAtSend).toBe('1');
      expect(localStorage.getItem(LOGOUT_PENDING_KEY)).toBeNull();
      expect(isLogoutPending()).toBe(false);
    });

    it('keeps the flag when the server answers non-2xx or the request fails; local state is cleared anyway', async () => {
      const warn = jest.spyOn(console, 'warn').mockImplementation(() => undefined);
      seedStorage('r1');
      fetchMock.mockResolvedValue(answer(503));
      await expect(authApi.logout()).resolves.toBeUndefined();
      expectStorageCleared();
      expect(isLogoutPending()).toBe(true);

      localStorage.clear();
      seedStorage('r1');
      fetchMock.mockRejectedValue(new TypeError('Failed to fetch'));
      await expect(authApi.logout()).resolves.toBeUndefined();
      expectStorageCleared();
      expect(isLogoutPending()).toBe(true);
      warn.mockRestore();
    });

    it('a never-answering logout finishes the local sign-out at 5 s without aborting the request', async () => {
      jest.useFakeTimers();
      const warn = jest.spyOn(console, 'warn').mockImplementation(() => undefined);
      try {
        seedStorage('r1');
        let answerLater: (r: Response) => void = () => undefined;
        fetchMock.mockImplementation(
          () =>
            new Promise<Response>((resolve) => {
              answerLater = resolve;
            })
        );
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
        // The request was not aborted: no signal, and it is still pending.
        expect(sentInit().signal).toBeUndefined();
        expect(isLogoutPending()).toBe(true);

        // The server answers late: the flag is cleared then.
        answerLater(answer(200));
        await jest.advanceTimersByTimeAsync(0);
        expect(isLogoutPending()).toBe(false);
      } finally {
        warn.mockRestore();
        jest.useRealTimers();
      }
    });

    it('marks the client as signing out before it waits for a refresh', async () => {
      const order: string[] = [];
      mockedClient.beginSigningOut.mockImplementation(() => {
        order.push('signing-out');
      });
      mockedClient.waitForRefreshToSettle.mockImplementation(async () => {
        order.push('wait-refresh');
      });
      fetchMock.mockImplementation(async () => {
        order.push('send');
        return answer(200);
      });

      await authApi.logout();

      expect(order).toEqual(['signing-out', 'wait-refresh', 'send']);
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

      // Bug #348: the cookie refresh goes through the client's single-flight.
      expect(mockedClient.refreshCookieSession).toHaveBeenCalledTimes(1);
      expect(apiClient.post).not.toHaveBeenCalled();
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
