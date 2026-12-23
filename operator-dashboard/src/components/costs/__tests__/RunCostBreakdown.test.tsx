import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { RunCostBreakdown } from '../RunCostBreakdown';
import { costsApi, type RunCostBreakdown as RunCosts } from '../../../api/costs';

jest.mock('../../../api/costs', () => ({ costsApi: { getRunCosts: jest.fn() } }));

const base: RunCosts = {
  runId: 'run-1',
  projectId: 'p1',
  status: 'succeeded',
  startedAt: '2026-12-01T00:00:00Z',
  completedAt: '2026-12-01T00:01:00Z',
  totalInputTokens: 500,
  totalOutputTokens: 700,
  totalCacheCreationTokens: 0,
  totalCacheReadTokens: 3800,
  totalCostUsd: 0.5,
  estimatedCostUsd: null,
  totalPosts: 30,
  postsWithTokenData: 30,
  avgCostPerPost: 0.016,
  cacheSavingsUsd: 0.2,
};

function renderRun(costs: RunCosts) {
  (costsApi.getRunCosts as jest.Mock).mockResolvedValue(costs);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <RunCostBreakdown runId="run-1" />
    </QueryClientProvider>
  );
}

describe('RunCostBreakdown cache share (BUGS #302)', () => {
  it('shows cache reads as a share of input tokens, not input + output', async () => {
    renderRun(base);
    // 3800 / (500 + 0 + 3800) = 88.4%. The old formula gave 3800 / 1200 = 316.7%.
    expect(await screen.findByText(/88\.4%/)).toBeTruthy();
  });

  it('never exceeds 100%', async () => {
    renderRun({ ...base, totalInputTokens: 0, totalCacheReadTokens: 9000 });
    expect(await screen.findByText(/100\.0%/)).toBeTruthy();
  });
});
