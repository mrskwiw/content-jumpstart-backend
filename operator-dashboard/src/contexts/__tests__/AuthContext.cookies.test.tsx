/**
 * AuthContext on cookie sessions (AUTH-COOKIES spec §8.2, §8.4; Review Focus 5):
 * boot runs the legacy upgrade, then GET /api/auth/me decides signed-in or out.
 */
import { describe, it, expect, jest, beforeEach, afterEach } from '@jest/globals';
import { renderHook, act, waitFor } from '@testing-library/react';
import { QueryClientProvider, useQuery } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { AxiosError } from 'axios';
import { AuthProvider, useAuth } from '../AuthContext';
import { authApi } from '@/api/auth';
import { upgradeLegacySession } from '@/api/sessionUpgrade';
import { endSession } from '@/api/client';
import { queryClient } from '@/providers/queryClient';
import type { User } from '@/types/api';
import { notificationsApi } from '@/api/notifications';

jest.mock('@/api/auth');
jest.mock('@/api/sessionUpgrade');
jest.mock('@/api/notifications', () => ({
  NOTIFICATION_KEYS: { all: ['notifications'], unread: ['notifications', 'unread'] },
  notificationsApi: { unreadCount: jest.fn() },
}));
jest.mock('@/api/client', () => ({
  ...jest.requireActual<typeof import('@/api/client')>('@/api/client'),
  endSession: jest.fn(),
}));

const mockedAuthApi = authApi as jest.Mocked<typeof authApi>;
const mockedEndSession = endSession as jest.MockedFunction<typeof endSession>;
const mockedUpgrade = upgradeLegacySession as jest.MockedFunction<typeof upgradeLegacySession>;

const userA: User = {
  id: 'user-a',
  email: 'a@example.com',
  fullName: 'User A',
  isActive: true,
  isSuperuser: false,
  createdAt: '2026-01-01T00:00:00Z',
};
/** Dummy credential for the mocked login; never sent anywhere. */
const TEST_PASSWORD = 'pw'; // pragma: allowlist secret

const userB: User = { ...userA, id: 'user-b', email: 'b@example.com', fullName: 'User B' };

/** An axios-shaped 401, as `authApi.me()` rejects when there is no session. */
function unauthorized(): AxiosError {
  return new AxiosError('Request failed with status code 401', '401', undefined, null, {
    data: { detail: 'Not authenticated' },
    status: 401,
    statusText: '401',
    headers: {},
    config: {} as never,
  });
}

/** Expire the readable CSRF cookie. */
function clearCsrfCookie(): void {
  document.cookie = 'cj_csrf=; path=/; expires=Thu, 01 Jan 1970 00:00:00 GMT';
}

describe('AuthContext (cookie sessions)', () => {
  beforeEach(() => {
    localStorage.clear();
    clearCsrfCookie();
    queryClient.clear();
    jest.clearAllMocks();
    mockedUpgrade.mockResolvedValue('none');
    jest.spyOn(console, 'error').mockImplementation(() => undefined);
  });

  afterEach(() => {
    jest.restoreAllMocks();
    clearCsrfCookie();
  });

  it('boot: runs the upgrade, then /me; a 200 signs in and refreshes the cached user', async () => {
    const order: string[] = [];
    mockedUpgrade.mockImplementation(async () => {
      order.push('upgrade');
      return 'upgraded';
    });
    mockedAuthApi.me.mockImplementation(async () => {
      order.push('me');
      return userA;
    });

    const { result } = renderHook(() => useAuth(), { wrapper: AuthProvider });
    await waitFor(() => expect(result.current.isLoading).toBe(false));

    expect(order).toEqual(['upgrade', 'me']);
    expect(result.current.isAuthenticated).toBe(true);
    expect(result.current.user).toEqual(userA);
    expect(localStorage.getItem('user')).toBe(JSON.stringify(userA));
  });

  it('boot: /me 401 → signed out and the cached user is dropped', async () => {
    localStorage.setItem('user', JSON.stringify(userA));
    mockedAuthApi.me.mockRejectedValue(unauthorized());

    const { result } = renderHook(() => useAuth(), { wrapper: AuthProvider });
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    await waitFor(() => expect(result.current.user).toBeNull());

    expect(result.current.isAuthenticated).toBe(false);
    expect(localStorage.getItem('user')).toBeNull();
  });

  it('boot: a cached user plus a cj_csrf cookie paints signed-in before /me answers', async () => {
    localStorage.setItem('user', JSON.stringify(userA));
    document.cookie = 'cj_csrf=abc; path=/';
    let answerMe: (user: User) => void = () => undefined;
    mockedAuthApi.me.mockImplementation(
      () =>
        new Promise<User>((resolve) => {
          answerMe = resolve;
        })
    );

    const { result } = renderHook(() => useAuth(), { wrapper: AuthProvider });

    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(result.current.user).toEqual(userA);

    await act(async () => {
      answerMe(userA);
    });
    expect(result.current.user).toEqual(userA);
  });

  it('boot: a cached user without a cj_csrf cookie waits for /me', async () => {
    localStorage.setItem('user', JSON.stringify(userA));
    mockedAuthApi.me.mockImplementation(() => new Promise<User>(() => undefined));

    const { result } = renderHook(() => useAuth(), { wrapper: AuthProvider });
    await act(async () => {
      await Promise.resolve();
    });

    expect(result.current.isLoading).toBe(true);
  });

  it('boot: /me naming a different user than the cache replaces it and clears the query cache', async () => {
    localStorage.setItem('user', JSON.stringify(userA));
    document.cookie = 'cj_csrf=abc; path=/';
    queryClient.setQueryData(['clients'], [{ id: 'c-of-a' }]);
    mockedAuthApi.me.mockResolvedValue(userB);

    const { result } = renderHook(() => useAuth(), { wrapper: AuthProvider });
    await waitFor(() => expect(result.current.user).toEqual(userB));

    expect(queryClient.getQueryData(['clients'])).toBeUndefined();
    expect(localStorage.getItem('user')).toBe(JSON.stringify(userB));
  });

  it('boot: a failed upgrade still asks /me and ends signed out', async () => {
    mockedUpgrade.mockResolvedValue('failed');
    mockedAuthApi.me.mockRejectedValue(unauthorized());

    const { result } = renderHook(() => useAuth(), { wrapper: AuthProvider });
    await waitFor(() => expect(result.current.isLoading).toBe(false));

    expect(mockedAuthApi.me).toHaveBeenCalledTimes(1);
    expect(result.current.isAuthenticated).toBe(false);
  });

  it('login stores no token in localStorage and clears the query cache', async () => {
    mockedAuthApi.me.mockRejectedValue(unauthorized());
    mockedAuthApi.login.mockResolvedValue({ user: userA, mfa_setup_required: false });
    queryClient.setQueryData(['projects'], [{ id: 'p-prev' }]);

    const { result } = renderHook(() => useAuth(), { wrapper: AuthProvider });
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    await act(async () => {
      await result.current.login({ email: 'a@example.com', password: TEST_PASSWORD });
    });

    expect(result.current.user).toEqual(userA);
    expect(localStorage.getItem('access_token')).toBeNull();
    expect(localStorage.getItem('refresh_token')).toBeNull();
    expect(queryClient.getQueryData(['projects'])).toBeUndefined();
  });

  it('logging in as B over A → the user is B and the cache is cleared', async () => {
    localStorage.setItem('user', JSON.stringify(userA));
    mockedAuthApi.me.mockResolvedValue(userA);
    mockedAuthApi.login.mockResolvedValue({ user: userB, mfa_setup_required: false });

    const { result } = renderHook(() => useAuth(), { wrapper: AuthProvider });
    await waitFor(() => expect(result.current.user).toEqual(userA));
    queryClient.setQueryData(['clients'], [{ id: 'c-of-a' }]);

    await act(async () => {
      await result.current.login({ email: 'b@example.com', password: TEST_PASSWORD });
    });

    expect(result.current.user).toEqual(userB);
    expect(localStorage.getItem('user')).toBe(JSON.stringify(userB));
    expect(queryClient.getQueryData(['clients'])).toBeUndefined();
  });

  it('logout calls the endpoint without a body and clears the state', async () => {
    mockedAuthApi.me.mockResolvedValue(userA);
    mockedAuthApi.logout.mockResolvedValue(undefined);

    const { result } = renderHook(() => useAuth(), { wrapper: AuthProvider });
    await waitFor(() => expect(result.current.user).toEqual(userA));
    queryClient.setQueryData(['clients'], [{ id: 'c' }]);

    await act(async () => {
      await result.current.logout();
    });

    expect(mockedAuthApi.logout).toHaveBeenCalledTimes(1);
    expect(mockedAuthApi.logout).toHaveBeenCalledWith();
    expect(result.current.user).toBeNull();
    expect(queryClient.getQueryData(['clients'])).toBeUndefined();
  });

  it('activity refresh uses the cookie (no stored token) once the interval has passed', async () => {
    mockedAuthApi.me.mockResolvedValue(userA);
    mockedAuthApi.refresh.mockResolvedValue(undefined);
    const nowSpy = jest.spyOn(Date, 'now');
    nowSpy.mockReturnValue(1_000);

    const { result } = renderHook(() => useAuth(), { wrapper: AuthProvider });
    await waitFor(() => expect(result.current.user).toEqual(userA));

    nowSpy.mockReturnValue(1_000 + 31 * 60 * 1000);
    await act(async () => {
      window.dispatchEvent(new Event('click'));
    });

    expect(mockedAuthApi.refresh).toHaveBeenCalledTimes(1);
    expect(mockedAuthApi.refresh).toHaveBeenCalledWith();
  });
  describe('boot races and non-401 failures', () => {
    /** An axios-shaped failure with the given status; `null` = no response (network). */
    function failure(status: number | null): AxiosError {
      if (status === null) return new AxiosError('Network Error', AxiosError.ERR_NETWORK);
      return new AxiosError(`Request failed with status code ${status}`, String(status), undefined, null, {
        data: { detail: 'x' },
        status,
        statusText: String(status),
        headers: {},
        config: {} as never,
      });
    }

    /** Make `/me` hang until the returned callbacks answer it. */
    function deferMe(): { resolve: (u: User) => void; reject: (e: unknown) => void } {
      const handle: { resolve: (u: User) => void; reject: (e: unknown) => void } = {
        resolve: () => undefined,
        reject: () => undefined,
      };
      mockedAuthApi.me.mockImplementation(
        () =>
          new Promise<User>((resolve, reject) => {
            handle.resolve = resolve;
            handle.reject = reject;
          })
      );
      return handle;
    }

    it('a login that resolves during an in-flight boot is not undone by the boot 401', async () => {
      const me = deferMe();
      mockedAuthApi.login.mockResolvedValue({ user: userB, mfa_setup_required: false });

      const { result } = renderHook(() => useAuth(), { wrapper: AuthProvider });
      await waitFor(() => expect(mockedAuthApi.me).toHaveBeenCalledTimes(1));
      await act(async () => {
        await result.current.login({ email: 'b@example.com', password: TEST_PASSWORD });
      });
      await act(async () => {
        me.reject(unauthorized());
      });

      expect(result.current.user).toEqual(userB);
      expect(result.current.isLoading).toBe(false);
      expect(localStorage.getItem('user')).toBe(JSON.stringify(userB));
    });

    it('a late /me naming the old user does not replace a login made during boot', async () => {
      const me = deferMe();
      mockedAuthApi.login.mockResolvedValue({ user: userB, mfa_setup_required: false });

      const { result } = renderHook(() => useAuth(), { wrapper: AuthProvider });
      await waitFor(() => expect(mockedAuthApi.me).toHaveBeenCalledTimes(1));
      await act(async () => {
        await result.current.login({ email: 'b@example.com', password: TEST_PASSWORD });
      });
      await act(async () => {
        me.resolve(userA);
      });

      expect(result.current.user).toEqual(userB);
      expect(localStorage.getItem('user')).toBe(JSON.stringify(userB));
    });

    it('a logout during boot stays signed out when /me answers late', async () => {
      localStorage.setItem('user', JSON.stringify(userA));
      document.cookie = 'cj_csrf=abc; path=/';
      const me = deferMe();
      mockedAuthApi.logout.mockImplementation(async () => {
        localStorage.removeItem('user');
      });

      const { result } = renderHook(() => useAuth(), { wrapper: AuthProvider });
      await waitFor(() => expect(result.current.user).toEqual(userA));
      await waitFor(() => expect(mockedAuthApi.me).toHaveBeenCalledTimes(1));
      await act(async () => {
        await result.current.logout();
      });
      await act(async () => {
        me.resolve(userA);
      });

      expect(result.current.user).toBeNull();
      expect(localStorage.getItem('user')).toBeNull();
    });

    it.each([
      ['a 503', 503],
      ['a network error', null],
    ])('boot: /me failing with %s keeps the shown cached user', async (_label, status) => {
      localStorage.setItem('user', JSON.stringify(userA));
      document.cookie = 'cj_csrf=abc; path=/';
      mockedAuthApi.me.mockRejectedValue(failure(status));

      const { result } = renderHook(() => useAuth(), { wrapper: AuthProvider });
      await waitFor(() => expect(mockedAuthApi.me).toHaveBeenCalledTimes(1));
      await act(async () => {
        await Promise.resolve();
      });

      expect(result.current.isLoading).toBe(false);
      expect(result.current.user).toEqual(userA);
      expect(localStorage.getItem('user')).toBe(JSON.stringify(userA));
    });

    it('boot: /me answering 403 (not a transient failure) signs out despite a cached user', async () => {
      localStorage.setItem('user', JSON.stringify(userA));
      document.cookie = 'cj_csrf=abc; path=/';
      mockedAuthApi.me.mockRejectedValue(failure(403));

      const { result } = renderHook(() => useAuth(), { wrapper: AuthProvider });
      await waitFor(() => expect(result.current.user).toBeNull());

      expect(localStorage.getItem('user')).toBeNull();
    });

    it('boot: /me answering 429 keeps the shown cached user', async () => {
      localStorage.setItem('user', JSON.stringify(userA));
      document.cookie = 'cj_csrf=abc; path=/';
      mockedAuthApi.me.mockRejectedValue(failure(429));

      const { result } = renderHook(() => useAuth(), { wrapper: AuthProvider });
      await waitFor(() => expect(mockedAuthApi.me).toHaveBeenCalledTimes(1));
      await act(async () => {
        await Promise.resolve();
      });

      expect(result.current.user).toEqual(userA);
    });

    it('boot: /me 401 with a shown cached user still signs out', async () => {
      localStorage.setItem('user', JSON.stringify(userA));
      document.cookie = 'cj_csrf=abc; path=/';
      mockedAuthApi.me.mockRejectedValue(unauthorized());

      const { result } = renderHook(() => useAuth(), { wrapper: AuthProvider });
      await waitFor(() => expect(result.current.user).toBeNull());

      expect(localStorage.getItem('user')).toBeNull();
    });
  });

  describe('activity refresh', () => {
    /** An axios-shaped 403 with the given error code. */
    function forbidden(code: string): AxiosError {
      return new AxiosError('Request failed with status code 403', '403', undefined, null, {
        data: { detail: 'denied', code },
        status: 403,
        statusText: '403',
        headers: {},
        config: {} as never,
      });
    }

    /** Boot signed in, then click after the debounce window has passed. */
    async function clickAfterInterval(): Promise<ReturnType<typeof renderHook<ReturnType<typeof useAuth>, unknown>>> {
      mockedAuthApi.me.mockResolvedValue(userA);
      const hook = renderHook(() => useAuth(), { wrapper: AuthProvider });
      await waitFor(() => expect(hook.result.current.isAuthenticated).toBe(true));
      const realNow = Date.now();
      jest.spyOn(Date, 'now').mockReturnValue(realNow + 31 * 60 * 1000);
      await act(async () => {
        window.dispatchEvent(new Event('click'));
      });
      return hook;
    }

    it('csrf_failed ends the session once through the client path and signs out', async () => {
      mockedAuthApi.refresh.mockRejectedValue(forbidden('csrf_failed'));
      mockedEndSession.mockResolvedValue(undefined);

      const { result } = await clickAfterInterval();

      expect(mockedAuthApi.refresh).toHaveBeenCalledTimes(1);
      expect(mockedEndSession).toHaveBeenCalledTimes(1);
      expect(result.current.isAuthenticated).toBe(false);
    });

    it('any other refresh failure stays silent and keeps the session', async () => {
      mockedAuthApi.refresh.mockRejectedValue(forbidden('something_else'));

      const { result } = await clickAfterInterval();

      expect(mockedAuthApi.refresh).toHaveBeenCalledTimes(1);
      expect(mockedEndSession).not.toHaveBeenCalled();
      expect(result.current.isAuthenticated).toBe(true);
    });
  });
});

describe('AuthContext (notification cache boundary)', () => {
  const mockedUnread = notificationsApi.unreadCount as jest.MockedFunction<typeof notificationsApi.unreadCount>;

  /** The real singleton QueryClient plus the real AuthProvider, as in the app. */
  function Providers({ children }: { children: ReactNode }) {
    return (
      <QueryClientProvider client={queryClient}>
        <AuthProvider>{children}</AuthProvider>
      </QueryClientProvider>
    );
  }

  beforeEach(() => {
    localStorage.clear();
    queryClient.clear();
    jest.clearAllMocks();
    mockedUpgrade.mockResolvedValue('none');
    mockedAuthApi.me.mockRejectedValue(unauthorized());
    jest.spyOn(console, 'error').mockImplementation(() => undefined);
  });

  afterEach(() => {
    jest.restoreAllMocks();
    queryClient.clear();
  });

  it('logging in as B after A refetches the unread count; A\'s cached count is gone', async () => {
    mockedAuthApi.login
      .mockResolvedValueOnce({ user: userA, mfa_setup_required: false })
      .mockResolvedValueOnce({ user: userB, mfa_setup_required: false });
    mockedUnread.mockResolvedValueOnce(7).mockResolvedValue(2);

    const { result } = renderHook(
      () => {
        const auth = useAuth();
        const unread = useQuery({
          queryKey: ['notifications', 'unread'],
          queryFn: () => notificationsApi.unreadCount(),
          enabled: auth.isAuthenticated,
        });
        return { auth, unread };
      },
      { wrapper: Providers }
    );
    await waitFor(() => expect(result.current.auth.isLoading).toBe(false));

    await act(async () => {
      await result.current.auth.login({ email: 'a@example.com', password: TEST_PASSWORD });
    });
    await waitFor(() => expect(result.current.unread.data).toBe(7));

    await act(async () => {
      await result.current.auth.login({ email: 'b@example.com', password: TEST_PASSWORD });
    });
    await waitFor(() => expect(result.current.unread.data).toBe(2));
    expect(mockedUnread).toHaveBeenCalledTimes(2);
  });

  it('logging out drops the cached unread count', async () => {
    mockedAuthApi.login.mockResolvedValue({ user: userA, mfa_setup_required: false });
    mockedAuthApi.logout.mockResolvedValue(undefined);
    mockedUnread.mockResolvedValue(7);

    const { result } = renderHook(() => useAuth(), { wrapper: Providers });
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    await act(async () => {
      await result.current.login({ email: 'a@example.com', password: TEST_PASSWORD });
    });
    queryClient.setQueryData(['notifications', 'unread'], 7);

    await act(async () => {
      await result.current.logout();
    });
    expect(queryClient.getQueryData(['notifications', 'unread'])).toBeUndefined();
  });
});
