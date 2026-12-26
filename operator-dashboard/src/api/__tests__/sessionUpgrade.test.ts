/**
 * One-time upgrade of a pre-cookie session (AUTH-COOKIES spec §8.4, Review Focus 2),
 * driven through the REAL apiClient with a scripted axios adapter.
 */
import { describe, it, expect, beforeEach, afterEach, jest } from '@jest/globals';
import { AxiosError, type AxiosAdapter, type AxiosResponse, type InternalAxiosRequestConfig } from 'axios';
import apiClient, { resetSessionState } from '../client';
import { upgradeLegacySession } from '../sessionUpgrade';

interface SeenRequest {
  method: string;
  url: string;
  body: unknown;
}

describe('upgradeLegacySession', () => {
  const originalAdapter = apiClient.defaults.adapter;
  let seen: SeenRequest[];
  let refreshStatus: number;

  beforeEach(() => {
    seen = [];
    refreshStatus = 204;
    resetSessionState();
    localStorage.clear();
    jest.spyOn(console, 'warn').mockImplementation(() => undefined);
    const adapter: AxiosAdapter = async (config: InternalAxiosRequestConfig) => {
      const body: unknown =
        typeof config.data === 'string' && config.data !== '' ? JSON.parse(config.data) : config.data;
      seen.push({ method: (config.method ?? 'get').toUpperCase(), url: config.url ?? '', body });
      const response: AxiosResponse = {
        data: refreshStatus === 204 ? '' : { detail: 'Invalid refresh token' },
        status: refreshStatus,
        statusText: String(refreshStatus),
        headers: {},
        config,
      };
      if (refreshStatus >= 400) {
        throw new AxiosError('fail', String(refreshStatus), config, null, response);
      }
      return response;
    };
    apiClient.defaults.adapter = adapter;
  });

  afterEach(() => {
    apiClient.defaults.adapter = originalAdapter;
    jest.restoreAllMocks();
    localStorage.clear();
  });

  it('swaps a legacy refresh token for cookies: body token, 204 → "upgraded", storage clean', async () => {
    localStorage.setItem('access_token', 'a-legacy');
    localStorage.setItem('refresh_token', 'r-legacy');

    await expect(upgradeLegacySession()).resolves.toBe('upgraded');

    expect(seen).toEqual([
      { method: 'POST', url: '/api/auth/refresh', body: { refresh_token: 'r-legacy' } },
    ]);
    expect(localStorage.getItem('access_token')).toBeNull();
    expect(localStorage.getItem('refresh_token')).toBeNull();
  });

  it('a dead legacy token → "failed", storage clean, and a second call → "none" with no request', async () => {
    localStorage.setItem('access_token', 'a-legacy');
    localStorage.setItem('refresh_token', 'garbage');
    refreshStatus = 401;

    await expect(upgradeLegacySession()).resolves.toBe('failed');

    expect(localStorage.getItem('access_token')).toBeNull();
    expect(localStorage.getItem('refresh_token')).toBeNull();
    expect(seen).toHaveLength(1);

    await expect(upgradeLegacySession()).resolves.toBe('none');
    expect(seen).toHaveLength(1);
  });

  it('a failed upgrade does not trigger the session-ending logout', async () => {
    localStorage.setItem('refresh_token', 'garbage');
    refreshStatus = 401;

    await upgradeLegacySession();

    expect(seen.map((r) => r.url)).toEqual(['/api/auth/refresh']);
  });

  it('with nothing stored → "none", with no request', async () => {
    await expect(upgradeLegacySession()).resolves.toBe('none');

    expect(seen).toEqual([]);
  });

  it('a lone legacy access token is removed, with no request → "none"', async () => {
    localStorage.setItem('access_token', 'a-legacy');

    await expect(upgradeLegacySession()).resolves.toBe('none');

    expect(localStorage.getItem('access_token')).toBeNull();
    expect(seen).toEqual([]);
  });
});
