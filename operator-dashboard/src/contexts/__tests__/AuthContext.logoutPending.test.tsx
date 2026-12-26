/**
 * Bug #347: a logout the server never confirmed is owed at the next boot. With the
 * `cj_logout_pending` flag set, boot POSTs logout first, never asks /me, never
 * paints the cached user, and ends signed out. The real auth module runs; only the
 * transport (`fetch`) and the legacy upgrade are faked.
 */
import { describe, it, expect, jest, beforeEach, afterEach } from '@jest/globals';
import { renderHook, waitFor } from '@testing-library/react';
import { AuthProvider, useAuth } from '../AuthContext';
import { authApi, LOGOUT_PENDING_KEY } from '@/api/auth';
import { resetSessionState } from '@/api/client';
import { upgradeLegacySession } from '@/api/sessionUpgrade';
import type { User } from '@/types/api';

jest.mock('@/api/sessionUpgrade', () => ({
  ...jest.requireActual<typeof import('@/api/sessionUpgrade')>('@/api/sessionUpgrade'),
  upgradeLegacySession: jest.fn(),
}));

const mockedUpgrade = upgradeLegacySession as jest.MockedFunction<typeof upgradeLegacySession>;

const cachedUser: User = {
  id: 'user-a',
  email: 'a@example.com',
  fullName: 'User A',
  isActive: true,
  isSuperuser: false,
  createdAt: '2026-01-01T00:00:00Z',
};

/** A Response-like answer with just what logout reads. */
function answer(status: number): Response {
  return { ok: status >= 200 && status < 300, status } as unknown as Response;
}

describe('AuthContext boot with a pending logout (bug #347)', () => {
  const realFetch = global.fetch;
  let fetchMock: jest.MockedFunction<typeof fetch>;
  let meSpy: jest.SpiedFunction<typeof authApi.me>;

  beforeEach(() => {
    resetSessionState();
    localStorage.clear();
    // A session that looks alive: readable CSRF cookie + cached user.
    document.cookie = 'cj_csrf=tok; path=/';
    localStorage.setItem('user', JSON.stringify(cachedUser));
    localStorage.setItem(LOGOUT_PENDING_KEY, '1');
    mockedUpgrade.mockResolvedValue('none');
    fetchMock = jest.fn<typeof fetch>();
    global.fetch = fetchMock;
    meSpy = jest.spyOn(authApi, 'me').mockResolvedValue(cachedUser);
    jest.spyOn(console, 'warn').mockImplementation(() => undefined);
  });

  afterEach(() => {
    global.fetch = realFetch;
    jest.restoreAllMocks();
    document.cookie = 'cj_csrf=; path=/; expires=Thu, 01 Jan 1970 00:00:00 GMT';
    localStorage.clear();
  });

  it('POSTs logout, never calls /me or paints the cached user, ends signed out and clears the flag', async () => {
    const seenUsers: Array<string | null> = [];
    fetchMock.mockResolvedValue(answer(200));

    const { result } = renderHook(
      () => {
        const auth = useAuth();
        seenUsers.push(auth.user?.id ?? null);
        return auth;
      },
      { wrapper: AuthProvider }
    );

    await waitFor(() => expect(result.current.isLoading).toBe(false));

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(String(fetchMock.mock.calls[0][0])).toMatch(/\/api\/auth\/logout$/);
    expect((fetchMock.mock.calls[0][1] as RequestInit).keepalive).toBe(true);
    expect(meSpy).not.toHaveBeenCalled();
    expect(mockedUpgrade).not.toHaveBeenCalled();
    expect(result.current.user).toBeNull();
    expect(result.current.isAuthenticated).toBe(false);
    expect(seenUsers).not.toContain('user-a');
    expect(localStorage.getItem(LOGOUT_PENDING_KEY)).toBeNull();
    expect(localStorage.getItem('user')).toBeNull();
  });

  it('keeps the flag (retry next load) and stays signed out when the boot logout fails', async () => {
    fetchMock.mockRejectedValue(new TypeError('Failed to fetch'));

    const { result } = renderHook(() => useAuth(), { wrapper: AuthProvider });

    await waitFor(() => expect(result.current.isLoading).toBe(false));

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(meSpy).not.toHaveBeenCalled();
    expect(result.current.user).toBeNull();
    expect(localStorage.getItem(LOGOUT_PENDING_KEY)).toBe('1');
  });

  it('keeps the flag when the boot logout answers 503', async () => {
    fetchMock.mockResolvedValue(answer(503));

    const { result } = renderHook(() => useAuth(), { wrapper: AuthProvider });

    await waitFor(() => expect(result.current.isLoading).toBe(false));

    expect(meSpy).not.toHaveBeenCalled();
    expect(result.current.user).toBeNull();
    expect(localStorage.getItem(LOGOUT_PENDING_KEY)).toBe('1');
  });

  it('without the flag, boot asks /me as before and sends no logout', async () => {
    localStorage.removeItem(LOGOUT_PENDING_KEY);

    const { result } = renderHook(() => useAuth(), { wrapper: AuthProvider });

    await waitFor(() => expect(meSpy).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(result.current.user?.id).toBe('user-a'));
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
