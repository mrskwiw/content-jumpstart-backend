import { TextEncoder, TextDecoder } from 'util';
import { streamChat, type ChatStreamEvent } from '../streamChat';
import { authApi } from '@/api/auth';
import { endSession } from '@/api/client';
import { AxiosError } from 'axios';

jest.mock('@/api/auth', () => ({ authApi: { refresh: jest.fn() } }));
jest.mock('@/api/client', () => ({
  ...jest.requireActual<typeof import('@/api/client')>('@/api/client'),
  endSession: jest.fn(),
}));

/** An axios-shaped rejection from `authApi.refresh()`; no response = network error. */
function refreshError(status: number | null): AxiosError {
  if (status === null) return new AxiosError('Network Error', AxiosError.ERR_NETWORK);
  return new AxiosError(`Request failed with status code ${status}`, String(status), undefined, null, {
    data: { detail: 'x' },
    status,
    statusText: String(status),
    headers: {},
    config: {} as never,
  });
}

// jsdom lacks the web-streams / encoding globals that streamChat relies on.
(globalThis as unknown as { TextEncoder: typeof TextEncoder }).TextEncoder ??= TextEncoder;
(globalThis as unknown as { TextDecoder: typeof TextDecoder }).TextDecoder ??=
  TextDecoder as unknown as typeof globalThis.TextDecoder;

/** Minimal Response-like object exposing exactly what streamChat reads. */
function fakeResponse(status: number, chunks: string[]) {
  const encoder = new TextEncoder();
  let i = 0;
  const reader = {
    read: async () =>
      i < chunks.length
        ? { done: false, value: encoder.encode(chunks[i++]) }
        : { done: true, value: undefined },
  };
  return {
    status,
    ok: status >= 200 && status < 300,
    body: status >= 200 && status < 300 ? { getReader: () => reader } : null,
  } as unknown as Response;
}

function sse(obj: Record<string, unknown>): string {
  return `event: chat\ndata: ${JSON.stringify(obj)}\n\n`;
}

describe('streamChat', () => {
  const realFetch = global.fetch;
  beforeEach(() => {
    document.cookie = 'cj_csrf=csrf-tok; Path=/';
    jest.clearAllMocks();
  });
  afterEach(() => {
    global.fetch = realFetch;
    document.cookie = 'cj_csrf=; Max-Age=0; Path=/';
    jest.restoreAllMocks();
  });

  it('parses SSE frames into typed events, even when split across chunks', async () => {
    const response = fakeResponse(200, [
      sse({ type: 'start', conversation_id: 'c1' }),
      'event: chat\ndata: {"type":"to', // deliberately split mid-frame
      'ken","text":"Hi"}\n\n',
      sse({ type: 'complete', conversation_id: 'c1' }),
    ]);
    global.fetch = jest.fn().mockResolvedValue(response) as unknown as typeof fetch;

    const events: ChatStreamEvent[] = [];
    await streamChat({ message: 'hi' }, { onEvent: (e) => events.push(e) });

    expect(events.map((e) => e.type)).toEqual(['start', 'token', 'complete']);
    const token = events.find((e) => e.type === 'token') as { text: string };
    expect(token.text).toBe('Hi');
  });

  it('emits an error event on a rate-limit (429) response', async () => {
    global.fetch = jest
      .fn()
      .mockResolvedValue(fakeResponse(429, [])) as unknown as typeof fetch;

    const events: ChatStreamEvent[] = [];
    await streamChat({ message: 'hi' }, { onEvent: (e) => events.push(e) });

    expect(events).toHaveLength(1);
    expect(events[0].type).toBe('error');
  });

  it('sends the conversation id, CSRF token and cookies, never a Bearer token', async () => {
    const fetchMock = jest
      .fn()
      .mockResolvedValue(fakeResponse(200, [sse({ type: 'complete' })]));
    global.fetch = fetchMock as unknown as typeof fetch;

    await streamChat({ message: 'hi', conversationId: 'c9' }, { onEvent: () => {} });

    const init = fetchMock.mock.calls[0][1];
    const headers = init.headers as Record<string, string>;
    expect(headers).not.toHaveProperty('Authorization');
    expect(headers['X-CSRF-Token']).toBe('csrf-tok');
    expect(init.credentials).toBe('same-origin');
    expect(JSON.parse(init.body as string)).toMatchObject({
      message: 'hi',
      conversation_id: 'c9',
    });
  });
  it('refreshes the cookie session once on a 401, then retries the stream', async () => {
    const fetchMock = jest
      .fn()
      .mockResolvedValueOnce(fakeResponse(401, []))
      .mockResolvedValueOnce(fakeResponse(200, [sse({ type: 'complete' })]));
    global.fetch = fetchMock as unknown as typeof fetch;
    (authApi.refresh as jest.Mock).mockResolvedValue(undefined);

    const events: ChatStreamEvent[] = [];
    await streamChat({ message: 'hi' }, { onEvent: (e) => events.push(e) });

    expect(authApi.refresh).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(events.map((e) => e.type)).toEqual(['complete']);
    expect(endSession).not.toHaveBeenCalled();
  });

  it('ends the session once when the cookie refresh fails with 401', async () => {
    global.fetch = jest.fn().mockResolvedValue(fakeResponse(401, [])) as unknown as typeof fetch;
    (authApi.refresh as jest.Mock).mockRejectedValue(refreshError(401));

    const events: ChatStreamEvent[] = [];
    await streamChat({ message: 'hi' }, { onEvent: (e) => events.push(e) });

    expect(endSession).toHaveBeenCalledTimes(1);
    expect(events[0].type).toBe('error');
  });

  it('ends the session when the cookie refresh fails csrf_failed', async () => {
    global.fetch = jest.fn().mockResolvedValue(fakeResponse(401, [])) as unknown as typeof fetch;
    const csrf = refreshError(403);
    (csrf.response as { data: unknown }).data = { code: 'csrf_failed' };
    (authApi.refresh as jest.Mock).mockRejectedValue(csrf);

    await streamChat({ message: 'hi' }, { onEvent: () => undefined });

    expect(endSession).toHaveBeenCalledTimes(1);
  });

  it.each([
    ['a 503', 503],
    ['a 429', 429],
    ['a network error', null],
  ])('keeps the session when the cookie refresh fails with %s', async (_label, status) => {
    const fetchMock = jest.fn().mockResolvedValue(fakeResponse(401, []));
    global.fetch = fetchMock as unknown as typeof fetch;
    (authApi.refresh as jest.Mock).mockRejectedValue(refreshError(status));

    const events: ChatStreamEvent[] = [];
    await streamChat({ message: 'hi' }, { onEvent: (e) => events.push(e) });

    expect(endSession).not.toHaveBeenCalled();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(events).toHaveLength(1);
    expect(events[0]).toMatchObject({ type: 'error' });
    expect((events[0] as { error: string }).error).not.toMatch(/session has ended/i);
  });

  it('ends the session on a csrf_failed 403', async () => {
    const res = {
      status: 403,
      ok: false,
      body: null,
      clone() {
        return this;
      },
      json: async () => ({ code: 'csrf_failed' }),
    } as unknown as Response;
    global.fetch = jest.fn().mockResolvedValue(res) as unknown as typeof fetch;

    const events: ChatStreamEvent[] = [];
    await streamChat({ message: 'hi' }, { onEvent: (e) => events.push(e) });

    expect(endSession).toHaveBeenCalledTimes(1);
    expect(events[0].type).toBe('error');
  });
});
