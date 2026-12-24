/** QA #341: Refresh metrics / Download PDF report failures and never double-submit. */
import { describe, it, expect, jest, beforeEach } from '@jest/globals';
import { screen, fireEvent, waitFor } from '@testing-library/react';
import { toast } from 'sonner';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import Engagement from '../Engagement';
import { engagementApi } from '@/api/engagement';

jest.mock('sonner', () => ({ toast: Object.assign(jest.fn(), { success: jest.fn(), error: jest.fn() }) }));
jest.mock('@/api/engagement', () => ({
  engagementApi: {
    overview: jest.fn(),
    benchmarks: jest.fn(),
    trend: jest.fn(),
    insights: jest.fn(),
    topPosts: jest.fn(),
    collect: jest.fn(),
    reportPdf: jest.fn(),
  },
}));

const api = engagementApi as jest.Mocked<typeof engagementApi>;
const serverError = { response: { status: 500, data: {} }, message: 'Request failed with status code 500' };

beforeEach(() => {
  jest.clearAllMocks();
  api.overview.mockResolvedValue({ posts: 1, impressions: 10, engagement: 1, engagement_rate: 0.1 } as never);
  api.benchmarks.mockResolvedValue([]);
  api.trend.mockResolvedValue({ direction: 'flat', change_pct: 0 } as never);
  api.insights.mockResolvedValue([]);
  api.topPosts.mockResolvedValue([]);
  URL.createObjectURL = jest.fn(() => 'blob:x');
  URL.revokeObjectURL = jest.fn();
});

describe('Engagement actions (#341)', () => {
  it('double-clicking Refresh metrics sends one collect call', async () => {
    api.collect.mockResolvedValue({} as never);
    renderWithProviders(<Engagement />);
    const btn = await screen.findByRole('button', { name: /refresh metrics/i });
    fireEvent.click(btn);
    fireEvent.click(btn);
    await waitFor(() => expect(api.collect).toHaveBeenCalledTimes(1));
  });

  it('a 500 on Refresh metrics toasts a friendly error and the button is usable again', async () => {
    api.collect.mockRejectedValue(serverError);
    renderWithProviders(<Engagement />);
    fireEvent.click(await screen.findByRole('button', { name: /refresh metrics/i }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
    const message = (toast.error as jest.Mock).mock.calls[0][0] as string;
    expect(message).toMatch(/refresh/i);
    expect(message).not.toMatch(/status code/i);
    await waitFor(() => expect(screen.getByRole('button', { name: /refresh metrics/i })).toBeEnabled());
  });

  it('a 429 on Download PDF says when to retry', async () => {
    api.reportPdf.mockRejectedValue({
      response: { status: 429, headers: {}, data: { error: { retry_after: 30 } } },
    });
    renderWithProviders(<Engagement />);
    fireEvent.click(await screen.findByRole('button', { name: /download pdf/i }));
    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect((toast.error as jest.Mock).mock.calls[0][0]).toMatch(/try again in 30 seconds/i);
    await waitFor(() => expect(screen.getByRole('button', { name: /download pdf/i })).toBeEnabled());
  });

  it('double-clicking Download PDF requests one report', async () => {
    api.reportPdf.mockResolvedValue(new Blob(['%PDF']));
    renderWithProviders(<Engagement />);
    const btn = await screen.findByRole('button', { name: /download pdf/i });
    fireEvent.click(btn);
    fireEvent.click(btn);
    await waitFor(() => expect(api.reportPdf).toHaveBeenCalledTimes(1));
  });
});
