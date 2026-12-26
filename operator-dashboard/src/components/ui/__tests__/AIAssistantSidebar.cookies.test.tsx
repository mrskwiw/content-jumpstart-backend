/**
 * AUTH-COOKIES: the assistant's raw `fetch` calls ride the session cookies and echo
 * the CSRF token; they never send an Authorization header.
 */
import { describe, it, expect, jest, beforeEach, afterEach } from '@jest/globals';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import AIAssistantSidebar from '../AIAssistantSidebar';
import { endSession } from '@/api/client';

jest.mock('@/api/assistant', () => ({
  assistantApi: {
    listConversations: jest.fn<() => Promise<unknown[]>>().mockResolvedValue([]),
    getSuggestions: jest.fn<() => Promise<unknown[]>>().mockResolvedValue([]),
    getConversation: jest.fn<() => Promise<unknown>>().mockResolvedValue({ messages: [] }),
    deleteConversation: jest.fn<() => Promise<void>>().mockResolvedValue(undefined),
  },
}));
jest.mock('@/utils/streamChat', () => ({ streamChat: jest.fn() }));
jest.mock('@/api/client', () => ({ endSession: jest.fn<() => Promise<void>>() }));

const mockedEndSession = endSession as jest.MockedFunction<typeof endSession>;

/** Minimal Response stand-in (jsdom has no Response global). */
function fakeResponse(status: number, body: unknown): Response {
  const res = {
    status,
    ok: status >= 200 && status < 300,
    json: async () => body,
    clone: () => res,
  };
  return res as unknown as Response;
}

/** Headers of the first fetch call, as a plain record. */
function sentHeaders(fetchMock: jest.Mock): Record<string, string> {
  const init = fetchMock.mock.calls[0][1] as RequestInit;
  return init.headers as Record<string, string>;
}

describe('AIAssistantSidebar on cookie auth', () => {
  const realFetch = global.fetch;

  beforeEach(() => {
    Element.prototype.scrollIntoView = jest.fn();
    localStorage.clear();
    mockedEndSession.mockResolvedValue(undefined);
  });
  afterEach(() => {
    global.fetch = realFetch;
    document.cookie = 'cj_csrf=; Max-Age=0; Path=/';
    jest.clearAllMocks();
  });

  const open = () => {
    render(
      <MemoryRouter>
        <AIAssistantSidebar />
      </MemoryRouter>
    );
    fireEvent.click(screen.getByRole('button', { name: /toggle ai assistant/i }));
  };

  it('sends X-CSRF-Token and no Authorization header', async () => {
    document.cookie = 'cj_csrf=csrf-abc; Path=/';
    const fetchMock = jest.fn<typeof fetch>().mockResolvedValue(
      fakeResponse(200, { suggestions: [] })
    );
    global.fetch = fetchMock as unknown as typeof fetch;

    open();
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());

    const headers = sentHeaders(fetchMock as unknown as jest.Mock);
    expect(headers['X-CSRF-Token']).toBe('csrf-abc');
    expect(headers).not.toHaveProperty('Authorization');
    expect((fetchMock.mock.calls[0][1] as RequestInit).credentials).toBe('same-origin');
  });

  it('omits X-CSRF-Token when there is no csrf cookie', async () => {
    const fetchMock = jest.fn<typeof fetch>().mockResolvedValue(
      fakeResponse(200, { suggestions: [] })
    );
    global.fetch = fetchMock as unknown as typeof fetch;

    open();
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());

    expect(sentHeaders(fetchMock as unknown as jest.Mock)).not.toHaveProperty('X-CSRF-Token');
  });

  it('ends the session on a csrf_failed answer', async () => {
    const fetchMock = jest.fn<typeof fetch>().mockResolvedValue(
      fakeResponse(403, { detail: 'x', code: 'csrf_failed' })
    );
    global.fetch = fetchMock as unknown as typeof fetch;

    open();
    await waitFor(() => expect(mockedEndSession).toHaveBeenCalledTimes(1));
  });
});
