/**
 * Drives the REAL apiClient (no module mock) through a scripted axios adapter to pin
 * the cookie-session behaviour (AUTH-COOKIES spec §7.5, §8.1; controller ruling R8):
 * CSRF header on writes, no Authorization header, single-flight body-less refresh,
 * and exactly one logout + one navigation when the session cannot be recovered.
 *
 * MSW is not used: `msw/node` cannot load under this repo's jsdom/ts-jest setup
 * (ESM-only `until-async`), so the transport is faked at the axios adapter instead —
 * the same seam as `auth-logout-interceptor.test.ts` used.
 */
import { describe, it, expect, beforeEach, afterEach, jest } from '@jest/globals';
import { AxiosError, type AxiosAdapter, type AxiosResponse, type InternalAxiosRequestConfig } from 'axios';
import apiClient, { resetSessionState, SigningOutError } from '../client';
import { authApi, isLogoutPending } from '../auth';

interface SeenRequest {
  method: string;
  path: string;
  headers: Record<string, unknown>;
  body: unknown;
}

interface Reply {
  status: number;
  data?: unknown;
  delayMs?: number;
  /** Reject like a dropped connection (an AxiosError with no response). */
  networkError?: boolean;
  /** Never answer (a hung server). */
  hang?: boolean;
}

type Handler = (req: SeenRequest, callIndex: number) => Reply;

const CSRF_FAILED = {
  detail: 'Your session security check failed. Refresh the page and try again.',
  code: 'csrf_failed',
};

/** Path part of an axios request URL (`/api/x?y` → `/api/x`). */
function pathOf(url: string | undefined): string {
  return new URL(url ?? '', 'http://localhost:8000').pathname;
}

/** Set `document.cookie` entries for the jsdom origin. */
function setCookie(name: string, value: string): void {
  document.cookie = `${name}=${value}; path=/`;
}

/** Expire every cookie this suite may have set. */
function clearCookies(): void {
  for (const name of ['cj_csrf', 'cj_at', 'cj_rt']) {
    document.cookie = `${name}=; path=/; expires=Thu, 01 Jan 1970 00:00:00 GMT`;
  }
}

describe('apiClient cookie sessions', () => {
  const originalAdapter = apiClient.defaults.adapter;
  const originalFetch = global.fetch;
  const originalLocation = window.location;
  let seen: SeenRequest[];
  let handlers: Record<string, Handler>;
  let calls: Record<string, number>;
  let navigations: string[];
  /** `METHOD path` of each request, in the order its response settled. */
  let finished: string[];

  const seenFor = (key: string): SeenRequest[] =>
    seen.filter((r) => `${r.method} ${r.path}` === key);

  beforeEach(() => {
    seen = [];
    handlers = {};
    calls = {};
    navigations = [];
    finished = [];
    resetSessionState();
    clearCookies();
    localStorage.clear();
    jest.spyOn(console, 'warn').mockImplementation(() => undefined);

    const fakeLocation = {
      pathname: '/dashboard',
      search: '',
      get href(): string {
        return `http://localhost${this.pathname}`;
      },
      set href(value: string) {
        navigations.push(value);
      },
    };
    Object.defineProperty(window, 'location', { configurable: true, writable: true, value: fakeLocation });

    const adapter: AxiosAdapter = async (config: InternalAxiosRequestConfig) => {
      const method = (config.method ?? 'get').toUpperCase();
      const path = pathOf(config.url);
      const body: unknown =
        typeof config.data === 'string' && config.data !== '' ? JSON.parse(config.data) : config.data;
      const req: SeenRequest = { method, path, headers: { ...config.headers.toJSON() }, body };
      seen.push(req);
      const key = `${method} ${path}`;
      const index = calls[key] ?? 0;
      calls[key] = index + 1;
      const handler = handlers[key];
      const reply: Reply = handler ? handler(req, index) : { status: 200, data: { ok: true } };
      if (reply.hang === true) {
        await new Promise<never>(() => undefined);
      }
      if (reply.delayMs !== undefined) {
        await new Promise((resolve) => setTimeout(resolve, reply.delayMs));
      }
      finished.push(key);
      if (reply.networkError === true) {
        throw new AxiosError('Network Error', AxiosError.ERR_NETWORK, config, null, undefined);
      }
      const response: AxiosResponse = {
        data: reply.data ?? '',
        status: reply.status,
        statusText: String(reply.status),
        headers: {},
        config,
      };
      if (reply.status >= 400) {
        throw new AxiosError('fail', String(reply.status), config, null, response);
      }
      return response;
    };
    apiClient.defaults.adapter = adapter;

    // Logout goes out as `fetch(keepalive)` (bug #347): route it through the same
    // handler table and `seen` log as the axios requests.
    global.fetch = (async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
      const method = (init?.method ?? 'GET').toUpperCase();
      const path = pathOf(String(input));
      const headers = { ...((init?.headers as Record<string, string> | undefined) ?? {}) };
      seen.push({ method, path, headers, body: init?.body ?? undefined });
      const key = `${method} ${path}`;
      const index = calls[key] ?? 0;
      calls[key] = index + 1;
      const handler = handlers[key];
      const reply: Reply = handler ? handler(seen[seen.length - 1], index) : { status: 200, data: { ok: true } };
      if (reply.hang === true) {
        await new Promise<never>(() => undefined);
      }
      if (reply.delayMs !== undefined) {
        await new Promise((resolve) => setTimeout(resolve, reply.delayMs));
      }
      finished.push(key);
      if (reply.networkError === true) {
        throw new TypeError('Failed to fetch');
      }
      return { ok: reply.status >= 200 && reply.status < 300, status: reply.status } as unknown as Response;
    }) as typeof fetch;
  });

  afterEach(() => {
    apiClient.defaults.adapter = originalAdapter;
    global.fetch = originalFetch;
    Object.defineProperty(window, 'location', { configurable: true, writable: true, value: originalLocation });
    jest.restoreAllMocks();
    clearCookies();
    localStorage.clear();
  });

  describe('request headers', () => {
    it('sends X-CSRF-Token from the cj_csrf cookie on a POST', async () => {
      setCookie('cj_csrf', 'abc');

      await apiClient.post('/api/clients', { name: 'x' });

      expect(seenFor('POST /api/clients')[0].headers['X-CSRF-Token']).toBe('abc');
    });

    it('sends X-CSRF-Token on PUT, PATCH and DELETE too', async () => {
      setCookie('cj_csrf', 'abc');

      await apiClient.put('/api/a', {});
      await apiClient.patch('/api/b', {});
      await apiClient.delete('/api/c');

      expect(seen.map((r) => r.headers['X-CSRF-Token'])).toEqual(['abc', 'abc', 'abc']);
    });

    it('does not send X-CSRF-Token on a GET', async () => {
      setCookie('cj_csrf', 'abc');

      await apiClient.get('/api/clients');

      expect(seenFor('GET /api/clients')[0].headers['X-CSRF-Token']).toBeUndefined();
    });

    it('omits X-CSRF-Token on a write when there is no cj_csrf cookie', async () => {
      await apiClient.post('/api/clients', {});

      expect(seen[0].headers['X-CSRF-Token']).toBeUndefined();
    });

    it('never sends an Authorization header, even with a legacy stored token', async () => {
      localStorage.setItem('access_token', 'legacy-access');
      setCookie('cj_csrf', 'abc');

      await apiClient.get('/api/clients');
      await apiClient.post('/api/clients', {});

      expect(seen).toHaveLength(2);
      for (const req of seen) {
        expect(req.headers.Authorization).toBeUndefined();
      }
    });
  });

  describe('401 → single-flight cookie refresh', () => {
    it('three parallel 401s trigger exactly one body-less refresh, then three retries', async () => {
      setCookie('cj_csrf', 'abc');
      for (const name of ['a', 'b', 'c']) {
        handlers[`GET /api/${name}`] = (_req, i) =>
          i === 0 ? { status: 401, data: { detail: 'expired' } } : { status: 200, data: { name } };
      }
      handlers['POST /api/auth/refresh'] = () => ({ status: 204, delayMs: 20 });

      const results = await Promise.all([
        apiClient.get('/api/a'),
        apiClient.get('/api/b'),
        apiClient.get('/api/c'),
      ]);

      expect(results.map((r) => r.data)).toEqual([{ name: 'a' }, { name: 'b' }, { name: 'c' }]);
      const refreshes = seenFor('POST /api/auth/refresh');
      expect(refreshes).toHaveLength(1);
      expect(refreshes[0].body).toBeUndefined();
      expect(refreshes[0].headers['X-CSRF-Token']).toBe('abc');
      expect(seenFor('GET /api/a')).toHaveLength(2);
      expect(seenFor('GET /api/b')).toHaveLength(2);
      expect(seenFor('GET /api/c')).toHaveLength(2);
      expect(navigations).toEqual([]);
    });

    it('a later 401 after a finished refresh starts a new refresh', async () => {
      handlers['GET /api/a'] = (_req, i) => (i % 2 === 0 ? { status: 401 } : { status: 200 });
      handlers['POST /api/auth/refresh'] = () => ({ status: 204 });

      await apiClient.get('/api/a');
      await apiClient.get('/api/a');

      expect(seenFor('POST /api/auth/refresh')).toHaveLength(2);
    });

    it('a retry that 401s again rejects without a second refresh', async () => {
      handlers['GET /api/a'] = () => ({ status: 401 });
      handlers['POST /api/auth/refresh'] = () => ({ status: 204 });

      await expect(apiClient.get('/api/a')).rejects.toMatchObject({ response: { status: 401 } });

      expect(seenFor('POST /api/auth/refresh')).toHaveLength(1);
      expect(seenFor('GET /api/a')).toHaveLength(2);
    });

    it.each(['/api/auth/login', '/api/auth/logout', '/api/auth/refresh'])(
      'a 401 from %s does not trigger a refresh',
      async (path) => {
        handlers[`POST ${path}`] = () => ({ status: 401, data: { detail: 'no' } });

        await apiClient.post(path).catch(() => undefined);

        expect(seen.map((r) => r.path)).toEqual([path]);
        expect(navigations).toEqual([]);
      }
    );

    it('a failed refresh (401) → one logout without a body, one navigation, no loop', async () => {
      localStorage.setItem('user', JSON.stringify({ id: 'u1' }));
      handlers['GET /api/a'] = () => ({ status: 401 });
      handlers['GET /api/b'] = () => ({ status: 401 });
      handlers['POST /api/auth/refresh'] = () => ({ status: 401, data: { detail: 'Invalid refresh token' }, delayMs: 10 });

      const outcomes = await Promise.allSettled([apiClient.get('/api/a'), apiClient.get('/api/b')]);

      expect(outcomes.map((o) => o.status)).toEqual(['rejected', 'rejected']);
      expect(seenFor('POST /api/auth/refresh')).toHaveLength(1);
      const logouts = seenFor('POST /api/auth/logout');
      expect(logouts).toHaveLength(1);
      expect(logouts[0].body).toBeUndefined();
      expect(navigations).toEqual(['/login']);
      expect(localStorage.getItem('user')).toBeNull();
      // No retry of the originals after the failed refresh.
      expect(seenFor('GET /api/a')).toHaveLength(1);
    });

    it('a second wave of 401s after the session ended neither logs out nor navigates again', async () => {
      handlers['GET /api/a'] = () => ({ status: 401 });
      handlers['POST /api/auth/refresh'] = () => ({ status: 401 });

      await apiClient.get('/api/a').catch(() => undefined);
      await apiClient.get('/api/a').catch(() => undefined);

      expect(seenFor('POST /api/auth/logout')).toHaveLength(1);
      expect(navigations).toEqual(['/login']);
    });

    it('a refresh 403 csrf_failed → logout, then /login', async () => {
      handlers['GET /api/a'] = () => ({ status: 401 });
      handlers['POST /api/auth/refresh'] = () => ({ status: 403, data: CSRF_FAILED });

      await expect(apiClient.get('/api/a')).rejects.toBeDefined();

      const order = seen.map((r) => `${r.method} ${r.path}`);
      expect(order).toEqual(['GET /api/a', 'POST /api/auth/refresh', 'POST /api/auth/logout']);
      expect(navigations).toEqual(['/login']);
    });

    it('does not navigate when already on /login', async () => {
      (window.location as { pathname: string }).pathname = '/login';
      handlers['GET /api/a'] = () => ({ status: 401 });
      handlers['POST /api/auth/refresh'] = () => ({ status: 401 });

      await apiClient.get('/api/a').catch(() => undefined);

      expect(seenFor('POST /api/auth/logout')).toHaveLength(1);
      expect(navigations).toEqual([]);
    });

    it('a /me 401 refreshes and retries, and on refresh failure rejects without navigating', async () => {
      setCookie('cj_csrf', 'abc');
      handlers['GET /api/auth/me'] = () => ({ status: 401 });
      handlers['POST /api/auth/refresh'] = () => ({ status: 401 });

      await expect(apiClient.get('/api/auth/me')).rejects.toMatchObject({ response: { status: 401 } });

      expect(seenFor('POST /api/auth/refresh')).toHaveLength(1);
      expect(seenFor('POST /api/auth/logout')).toHaveLength(0);
      expect(navigations).toEqual([]);
    });

    it('a /me 401 whose refresh fails csrf_failed clears the stale cookies via logout, without navigating', async () => {
      setCookie('cj_csrf', 'abc');
      handlers['GET /api/auth/me'] = () => ({ status: 401 });
      handlers['POST /api/auth/refresh'] = () => ({ status: 403, data: CSRF_FAILED });

      await expect(apiClient.get('/api/auth/me')).rejects.toBeDefined();

      expect(seenFor('POST /api/auth/logout')).toHaveLength(1);
      expect(navigations).toEqual([]);
    });

    it('a /me 401 recovers when the refresh succeeds', async () => {
      setCookie('cj_csrf', 'abc');
      handlers['GET /api/auth/me'] = (_req, i) => (i === 0 ? { status: 401 } : { status: 200, data: { id: 'u1' } });
      handlers['POST /api/auth/refresh'] = () => ({ status: 204 });

      const { data } = await apiClient.get('/api/auth/me');

      expect(data).toEqual({ id: 'u1' });
    });
  });

  describe('refresh failures that are not auth failures (keep the session)', () => {
    it('a 503 from the refresh rejects with the 503 (bug #349), not the original 401, and does not log out', async () => {
      setCookie('cj_csrf', 'abc');
      handlers['GET /api/a'] = () => ({ status: 401, data: { detail: 'expired' } });
      handlers['POST /api/auth/refresh'] = () => ({ status: 503, data: { detail: 'down' } });

      const thrown: unknown = await apiClient.get('/api/a').catch((e: unknown) => e);

      expect(thrown).toBeInstanceOf(AxiosError);
      expect((thrown as AxiosError).response?.status).toBe(503);
      expect((thrown as AxiosError).config?.url).toBe('/api/auth/refresh');

      expect(seenFor('POST /api/auth/logout')).toHaveLength(0);
      expect(navigations).toEqual([]);
    });

    it('a network error on the refresh rejects with that network error and does not log out', async () => {
      setCookie('cj_csrf', 'abc');
      handlers['GET /api/a'] = () => ({ status: 401 });
      handlers['POST /api/auth/refresh'] = () => ({ status: 0, networkError: true });

      const thrown: unknown = await apiClient.get('/api/a').catch((e: unknown) => e);

      expect(thrown).toBeInstanceOf(AxiosError);
      expect((thrown as AxiosError).code).toBe(AxiosError.ERR_NETWORK);
      expect((thrown as AxiosError).response).toBeUndefined();

      expect(seenFor('POST /api/auth/logout')).toHaveLength(0);
      expect(navigations).toEqual([]);
    });

    it('a 429 from the refresh keeps the session too, and surfaces the 429', async () => {
      handlers['GET /api/a'] = () => ({ status: 401 });
      handlers['POST /api/auth/refresh'] = () => ({ status: 429 });

      await expect(apiClient.get('/api/a')).rejects.toMatchObject({ response: { status: 429 } });

      expect(seenFor('POST /api/auth/logout')).toHaveLength(0);
    });

    it('a /me 401 whose refresh 503s rejects with the 503 (not a sign-out answer) and does not log out', async () => {
      setCookie('cj_csrf', 'abc');
      handlers['GET /api/auth/me'] = () => ({ status: 401 });
      handlers['POST /api/auth/refresh'] = () => ({ status: 503 });

      await expect(apiClient.get('/api/auth/me')).rejects.toMatchObject({ response: { status: 503 } });

      expect(seenFor('POST /api/auth/logout')).toHaveLength(0);
    });
  });

  describe('/me without a cj_csrf cookie', () => {
    it('a /me 401 with no cj_csrf makes no refresh request', async () => {
      handlers['GET /api/auth/me'] = () => ({ status: 401 });

      await expect(apiClient.get('/api/auth/me')).rejects.toMatchObject({ response: { status: 401 } });

      expect(seenFor('POST /api/auth/refresh')).toHaveLength(0);
      expect(seenFor('POST /api/auth/logout')).toHaveLength(0);
      expect(seenFor('GET /api/auth/me')).toHaveLength(1);
    });

    it('the legacy upgrade (refresh with a body token) still goes out without a cj_csrf cookie', async () => {
      handlers['POST /api/auth/refresh'] = () => ({ status: 204 });

      await apiClient.post('/api/auth/refresh', { refresh_token: 'legacy' });

      expect(seenFor('POST /api/auth/refresh')).toHaveLength(1);
    });
  });

  describe('login and logout wait for an in-flight refresh', () => {
    it('a login started while a refresh is in flight is sent only after it settles', async () => {
      setCookie('cj_csrf', 'abc');
      handlers['GET /api/a'] = () => ({ status: 401 });
      handlers['POST /api/auth/refresh'] = () => ({ status: 204, delayMs: 30 });
      let refreshDoneAtLogin: boolean | null = null;
      handlers['POST /api/auth/login'] = () => {
        refreshDoneAtLogin = finished.includes('POST /api/auth/refresh');
        return { status: 200, data: { mfa_setup_required: false, user: { id: 'u-b', email: 'b@x.co' } } };
      };

      const pending = apiClient.get('/api/a').catch(() => undefined);
      await new Promise((resolve) => setTimeout(resolve, 5));
      await authApi.login({ email: 'b@x.co', password: 'pw' }); // pragma: allowlist secret
      await pending;

      expect(refreshDoneAtLogin).toBe(true);
    });

    it('a logout started while a refresh is in flight is sent only after it settles', async () => {
      setCookie('cj_csrf', 'abc');
      handlers['GET /api/a'] = () => ({ status: 401 });
      handlers['POST /api/auth/refresh'] = () => ({ status: 503, delayMs: 30 });
      let refreshDoneAtLogout: boolean | null = null;
      handlers['POST /api/auth/logout'] = () => {
        refreshDoneAtLogout = finished.includes('POST /api/auth/refresh');
        return { status: 200 };
      };

      const pending = apiClient.get('/api/a').catch(() => undefined);
      await new Promise((resolve) => setTimeout(resolve, 5));
      await authApi.logout();
      await pending;

      expect(refreshDoneAtLogout).toBe(true);
    });
  });

  describe('body-less refreshes share the single-flight; none after logout begins (bug #348)', () => {
    it('an activity refresh and an interceptor refresh at the same time send one request', async () => {
      setCookie('cj_csrf', 'abc');
      handlers['GET /api/a'] = (_req, i) => (i === 0 ? { status: 401 } : { status: 200, data: { ok: 1 } });
      handlers['POST /api/auth/refresh'] = () => ({ status: 204, delayMs: 20 });

      const activity = authApi.refresh();
      const request = apiClient.get('/api/a');
      await Promise.all([activity, request]);

      expect(seenFor('POST /api/auth/refresh')).toHaveLength(1);
      expect(seenFor('GET /api/a')).toHaveLength(2);
    });

    it('an activity refresh in flight when logout is clicked is awaited before the logout is sent', async () => {
      setCookie('cj_csrf', 'abc');
      handlers['POST /api/auth/refresh'] = () => ({ status: 204, delayMs: 30 });
      let refreshDoneAtLogout: boolean | null = null;
      handlers['POST /api/auth/logout'] = () => {
        refreshDoneAtLogout = finished.includes('POST /api/auth/refresh');
        return { status: 200 };
      };

      const activity = authApi.refresh();
      await new Promise((resolve) => setTimeout(resolve, 5));
      await authApi.logout();
      await activity;

      expect(refreshDoneAtLogout).toBe(true);
      expect(seen.map((r) => `${r.method} ${r.path}`)).toEqual(['POST /api/auth/refresh', 'POST /api/auth/logout']);
    });

    it('no refresh starts once logout has begun: activity refresh is refused, a 401 is not refreshed', async () => {
      setCookie('cj_csrf', 'abc');
      handlers['POST /api/auth/logout'] = () => ({ status: 200, delayMs: 20 });
      handlers['GET /api/a'] = () => ({ status: 401 });

      const logout = authApi.logout();
      await expect(authApi.refresh()).rejects.toBeInstanceOf(SigningOutError);
      await expect(apiClient.get('/api/a')).rejects.toMatchObject({ response: { status: 401 } });
      await logout;
      await expect(authApi.refresh()).rejects.toBeInstanceOf(SigningOutError);

      expect(seenFor('POST /api/auth/refresh')).toHaveLength(0);
      expect(navigations).toEqual([]);
    });

    it('a login re-arms refreshes after a logout', async () => {
      handlers['POST /api/auth/login'] = () => ({
        status: 200,
        data: { mfa_setup_required: false, user: { id: 'u-b', email: 'b@x.co' } },
      });
      handlers['POST /api/auth/refresh'] = () => ({ status: 204 });

      await authApi.logout();
      await authApi.login({ email: 'b@x.co', password: 'pw' }); // pragma: allowlist secret
      await authApi.refresh();

      expect(seenFor('POST /api/auth/refresh')).toHaveLength(1);
    });
  });

  describe('a hung logout', () => {
    afterEach(() => {
      jest.useRealTimers();
    });

    it('a never-answering logout still navigates to /login after the 5 s timeout', async () => {
      jest.useFakeTimers();
      handlers['GET /api/a'] = () => ({ status: 401 });
      handlers['POST /api/auth/refresh'] = () => ({ status: 401 });
      handlers['POST /api/auth/logout'] = () => ({ status: 200, hang: true });

      const outcome = apiClient.get('/api/a').catch((e: unknown) => e);
      await jest.advanceTimersByTimeAsync(4_999);
      expect(navigations).toEqual([]);

      await jest.advanceTimersByTimeAsync(1);
      await outcome;

      expect(seenFor('POST /api/auth/logout')).toHaveLength(1);
      expect(navigations).toEqual(['/login']);
      // Not aborted, and still owed: the next page load logs out again (bug #347).
      expect(isLogoutPending()).toBe(true);
    });

    it('a login after a slow logout waits for the logout answer first (its Set-Cookie must land first)', async () => {
      handlers['POST /api/auth/logout'] = () => ({ status: 200, delayMs: 40 });
      let logoutDoneAtLogin: boolean | null = null;
      handlers['POST /api/auth/login'] = () => {
        logoutDoneAtLogin = finished.includes('POST /api/auth/logout');
        return { status: 200, data: { mfa_setup_required: false, user: { id: 'u-b', email: 'b@x.co' } } };
      };

      const logout = authApi.logout();
      await new Promise((resolve) => setTimeout(resolve, 5));
      await authApi.login({ email: 'b@x.co', password: 'pw' }); // pragma: allowlist secret
      await logout;

      expect(logoutDoneAtLogin).toBe(true);
    });
  });

  describe('other errors', () => {
    it('a 402 account_expired goes to the subscribe path, without a refresh', async () => {
      handlers['GET /api/a'] = () => ({
        status: 402,
        data: { detail: { code: 'account_expired', subscribe_path: '/subscribe?plan=x' } },
      });

      await expect(apiClient.get('/api/a')).rejects.toMatchObject({ response: { status: 402 } });

      expect(navigations).toEqual(['/subscribe?plan=x']);
      expect(seen).toHaveLength(1);
    });

    it('a 402 account_expired without a subscribe path falls back to /subscribe', async () => {
      handlers['GET /api/a'] = () => ({ status: 402, data: { detail: { code: 'account_expired' } } });

      await apiClient.get('/api/a').catch(() => undefined);

      expect(navigations).toEqual(['/subscribe']);
    });

    it('a 402 on return from a paid top-up remembers the payment for /subscribe', async () => {
      window.sessionStorage.setItem('cj.topup.return', JSON.stringify({ baseline: 0 }));
      (window.location as { search: string }).search = '?tab=credits&checkout=success';
      handlers['GET /api/a'] = () => ({ status: 402, data: { detail: { code: 'account_expired' } } });

      await apiClient.get('/api/a').catch(() => undefined);

      expect(navigations).toEqual(['/subscribe']);
      expect(JSON.parse(window.sessionStorage.getItem('cj.topup.return') ?? '{}')).toEqual({ baseline: 0, until: expect.any(Number) });
      window.sessionStorage.clear();
    });

    it('a 402 already on the subscribe page does not navigate (no loop)', async () => {
      (window.location as { pathname: string }).pathname = '/subscribe';
      handlers['GET /api/a'] = () => ({ status: 402, data: { detail: { code: 'account_expired' } } });

      await apiClient.get('/api/a').catch(() => undefined);

      expect(navigations).toEqual([]);
    });

    it('a 402 with another code passes through', async () => {
      handlers['GET /api/a'] = () => ({ status: 402, data: { detail: 'Payment required' } });

      await expect(apiClient.get('/api/a')).rejects.toMatchObject({ response: { status: 402 } });

      expect(navigations).toEqual([]);
    });

    it('a non-axios adapter failure is rethrown untouched', async () => {
      const boom = new Error('adapter exploded');
      apiClient.defaults.adapter = async () => {
        throw boom;
      };

      await expect(apiClient.get('/api/a')).rejects.toBe(boom);
      expect(navigations).toEqual([]);
    });
  });

  describe('403 csrf_failed from any request (R8)', () => {
    it.each([
      '/api/auth/forgot-password',
      '/api/auth/reset-password',
      '/api/auth/verify-email',
      '/api/auth/resend-verification',
    ])('%s: logs out, then retries the request once', async (path) => {
      setCookie('cj_csrf', 'stale');
      handlers[`POST ${path}`] = (_req, i) =>
        i === 0 ? { status: 403, data: CSRF_FAILED } : { status: 200, data: { status: 'ok' } };
      handlers['POST /api/auth/logout'] = () => {
        clearCookies(); // the server clears every cookie
        return { status: 200, data: { message: 'ok' } };
      };

      const { data } = await apiClient.post(path, { email: 'a@b.co' });

      expect(data).toEqual({ status: 'ok' });
      expect(seen.map((r) => `${r.method} ${r.path}`)).toEqual([
        `POST ${path}`,
        'POST /api/auth/logout',
        `POST ${path}`,
      ]);
      expect(seen[1].body).toBeUndefined();
      expect(seen[2].body).toEqual({ email: 'a@b.co' });
      expect(seen[2].headers['X-CSRF-Token']).toBeUndefined();
      expect(navigations).toEqual([]);
    });

    it('a signed-out route that fails csrf again is not retried a second time', async () => {
      handlers['POST /api/auth/forgot-password'] = () => ({ status: 403, data: CSRF_FAILED });

      await expect(apiClient.post('/api/auth/forgot-password', {})).rejects.toMatchObject({
        response: { status: 403 },
      });

      expect(seenFor('POST /api/auth/forgot-password')).toHaveLength(2);
      expect(seenFor('POST /api/auth/logout')).toHaveLength(1);
    });

    it('a normal write: one logout and one navigation, even for parallel failures', async () => {
      localStorage.setItem('user', JSON.stringify({ id: 'u1' }));
      handlers['POST /api/a'] = () => ({ status: 403, data: CSRF_FAILED });
      handlers['DELETE /api/b'] = () => ({ status: 403, data: CSRF_FAILED });

      const outcomes = await Promise.allSettled([apiClient.post('/api/a', {}), apiClient.delete('/api/b')]);

      expect(outcomes.map((o) => o.status)).toEqual(['rejected', 'rejected']);
      expect(seenFor('POST /api/auth/logout')).toHaveLength(1);
      expect(navigations).toEqual(['/login']);
      expect(localStorage.getItem('user')).toBeNull();
      expect(seenFor('POST /api/a')).toHaveLength(1);
      expect(seenFor('DELETE /api/b')).toHaveLength(1);
    });

    it('a plain 403 without the csrf code is passed through untouched', async () => {
      handlers['POST /api/a'] = () => ({ status: 403, data: { detail: 'Forbidden' } });

      await expect(apiClient.post('/api/a', {})).rejects.toMatchObject({ response: { status: 403 } });

      expect(seen).toHaveLength(1);
      expect(navigations).toEqual([]);
    });
  });
});
