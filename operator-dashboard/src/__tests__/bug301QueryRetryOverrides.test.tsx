/**
 * Bug #301 fix round 1: per-query `retry` overrides replaced the global
 * shouldRetryQuery default and still retried a 429, spending more of the very
 * rate-limit window that refused the request. Each override must refuse to retry 4xx.
 */
import { describe, it, expect, jest, beforeEach } from '@jest/globals';
import type { ReactNode } from 'react';
import { render, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { ThemeProvider } from '@/contexts/ThemeContext';
import { ProjectCostSummary } from '@/components/costs/ProjectCostSummary';
import { RunCostBreakdown } from '@/components/costs/RunCostBreakdown';
import { GenerationPanel } from '@/components/wizard/GenerationPanel';
import AppLayout from '@/components/layout/AppLayout';
import Subscribe from '@/pages/Subscribe';
import { costsApi } from '@/api/costs';
import { creditsApi } from '@/api/credits';
import apiClient from '@/api/client';

jest.mock('@/api/costs', () => ({
  costsApi: { getProjectCosts: jest.fn(), getRunCosts: jest.fn() },
}));
jest.mock('@/api/credits', () => ({ creditsApi: { getBalance: jest.fn() } }));
jest.mock('@/api/media', () => ({ mediaApi: { createImagePosts: jest.fn() } }));
jest.mock('@/api/client', () => ({ __esModule: true, default: { get: jest.fn(), post: jest.fn() } }));
jest.mock('@/contexts/AuthContext', () => ({
  useAuth: () => ({ user: { id: 'u1', email: 'u1@example.com' }, logout: jest.fn() }),
}));
jest.mock('@/components/ui/AIAssistantSidebar', () => ({ __esModule: true, default: () => null }));
jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

const rateLimited = { response: { status: 429, data: {}, headers: {} } };

/** Render `ui` with a client whose retries fire immediately (retryDelay 0). */
function renderWithClient(ui: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retryDelay: 0 } } });
  return render(
    <MemoryRouter>
      <QueryClientProvider client={client}>
        <ThemeProvider>{ui}</ThemeProvider>
      </QueryClientProvider>
    </MemoryRouter>,
  );
}

/** Let any (zero-delay) retry fire, then report how often `fn` ran. */
async function settledCalls(fn: jest.Mock): Promise<number> {
  await waitFor(() => expect(fn).toHaveBeenCalled());
  await new Promise((resolve) => setTimeout(resolve, 50));
  return fn.mock.calls.length;
}

describe('Bug #301: per-query retry overrides never retry a 429', () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it('ProjectCostSummary', async () => {
    const fn = costsApi.getProjectCosts as jest.Mock;
    fn.mockRejectedValue(rateLimited);
    renderWithClient(<ProjectCostSummary projectId="p1" />);
    expect(await settledCalls(fn)).toBe(1);
  });

  it('RunCostBreakdown', async () => {
    const fn = costsApi.getRunCosts as jest.Mock;
    fn.mockRejectedValue(rateLimited);
    renderWithClient(<RunCostBreakdown runId="r1" />);
    expect(await settledCalls(fn)).toBe(1);
  });

  it('GenerationPanel credit balance', async () => {
    const fn = creditsApi.getBalance as jest.Mock;
    fn.mockRejectedValue(rateLimited);
    renderWithClient(<GenerationPanel projectId="p1" onComplete={jest.fn()} />);
    expect(await settledCalls(fn)).toBe(1);
  });

  it('AppLayout credit balance', async () => {
    const fn = creditsApi.getBalance as jest.Mock;
    fn.mockRejectedValue(rateLimited);
    renderWithClient(<AppLayout />);
    expect(await settledCalls(fn)).toBe(1);
  });

  it('Subscribe account status and credit packages', async () => {
    const fn = apiClient.get as jest.Mock;
    fn.mockRejectedValue(rateLimited);
    renderWithClient(<Subscribe />);
    // Three queries (status + packages + top-up options, BUGS #371), one call each - no retries.
    await waitFor(() => expect(fn).toHaveBeenCalledTimes(3));
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(fn).toHaveBeenCalledTimes(3);
  });

  it('still retries a server error once where the override capped retries at 1', async () => {
    const fn = costsApi.getProjectCosts as jest.Mock;
    fn.mockRejectedValue({ response: { status: 503, data: {}, headers: {} } });
    renderWithClient(<ProjectCostSummary projectId="p1" />);
    await waitFor(() => expect(fn).toHaveBeenCalledTimes(2));
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(fn).toHaveBeenCalledTimes(2);
  });
});
