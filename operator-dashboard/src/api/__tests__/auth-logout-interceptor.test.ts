/**
 * Drives the REAL apiClient (no module mock) through its 401 refresh interceptor
 * to verify logout revokes the ROTATED refresh token (BUGS #323).
 */
import { describe, it, expect, beforeEach, afterEach, jest } from '@jest/globals';
import axios, { AxiosError, type AxiosAdapter, type InternalAxiosRequestConfig } from 'axios';
import { authApi } from '../auth';
import apiClient from '../client';

interface Seen {
  url: string;
  body: unknown;
  auth: string | undefined;
}

function respond(config: InternalAxiosRequestConfig, status: number, data: unknown) {
  const response = { data, status, statusText: String(status), headers: {}, config };
  if (status >= 400) {
    throw new AxiosError('fail', String(status), config, null, response);
  }
  return response;
}

describe('authApi.logout through the real apiClient', () => {
  const originalAdapter = apiClient.defaults.adapter;
  let seen: Seen[];
  let logoutStatuses: number[];
  let errorSpy: ReturnType<typeof jest.spyOn>;

  beforeEach(() => {
    seen = [];
    logoutStatuses = [];
    localStorage.setItem('access_token', 'a-old');
    localStorage.setItem('refresh_token', 'r-old');
    localStorage.setItem('user', '{}');
    errorSpy = jest.spyOn(console, 'error').mockImplementation(() => undefined);
    jest.spyOn(console, 'warn').mockImplementation(() => undefined);
    const adapter: AxiosAdapter = async (config) => {
      const body: unknown = typeof config.data === 'string' ? JSON.parse(config.data) : config.data;
      seen.push({ url: config.url ?? '', body, auth: config.headers.Authorization as string | undefined });
      return respond(config, logoutStatuses.shift() ?? 200, {});
    };
    apiClient.defaults.adapter = adapter;
  });

  afterEach(() => {
    apiClient.defaults.adapter = originalAdapter;
    jest.restoreAllMocks();
    localStorage.clear();
  });

  it('retries logout with the ROTATED refresh token after a 401 + refresh', async () => {
    logoutStatuses = [401, 200];
    jest.spyOn(axios, 'post').mockResolvedValue({
      data: { access_token: 'a-new', refresh_token: 'r-new' },
    });

    await authApi.logout();

    const logouts = seen.filter((s) => s.url.includes('/auth/logout'));
    expect(logouts).toHaveLength(2);
    expect(logouts[0].body).toEqual({ refresh_token: 'r-old' });
    expect(logouts[1].body).toEqual({ refresh_token: 'r-new' });
    expect(logouts[1].auth).toBe('Bearer a-new');
    expect(localStorage.getItem('access_token')).toBeNull();
    expect(localStorage.getItem('refresh_token')).toBeNull();
    expect(localStorage.getItem('user')).toBeNull();
    expect(errorSpy).not.toHaveBeenCalled(); // jsdom reports navigation here
  });

  it('does not navigate to /login when the refresh fails during logout', async () => {
    logoutStatuses = [401];
    jest.spyOn(axios, 'post').mockRejectedValue(new Error('refresh failed'));

    await expect(authApi.logout()).resolves.toBeUndefined();

    expect(localStorage.getItem('refresh_token')).toBeNull();
    expect(errorSpy).not.toHaveBeenCalled();
  });
});
