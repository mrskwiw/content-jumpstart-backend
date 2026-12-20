import { describe, it, expect, jest, beforeEach } from '@jest/globals';
import { screen, fireEvent, waitFor } from '@testing-library/react';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import Engagement from '../Engagement';
import { engagementApi } from '@/api/engagement';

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

beforeEach(() => {
  jest.clearAllMocks();
  api.overview.mockResolvedValue({ posts: 1, impressions: 10, engagement: 1, engagement_rate: 0.1 } as never);
  api.benchmarks.mockResolvedValue([]);
  api.trend.mockResolvedValue({ direction: 'flat', change_pct: 0 } as never);
  api.insights.mockResolvedValue([]);
  api.reportPdf.mockResolvedValue(new Blob(['%PDF']));
  URL.createObjectURL = jest.fn(() => 'blob:x');
  URL.revokeObjectURL = jest.fn();
});

describe('Engagement page (Bug #311)', () => {
  it('separates platform and template in top-post rows ("Stub · untagged", not "STUBuntagged")', async () => {
    api.topPosts.mockResolvedValue([
      { platform: 'stub', template: null, engagement_rate: 0.05 },
      { platform: 'linkedin', template: 'Hook Story', engagement_rate: 0.04 },
    ] as never);
    renderWithProviders(<Engagement />);
    expect(await screen.findByText('Stub · untagged')).toBeInTheDocument();
    expect(screen.getByText('Linkedin · Hook Story')).toBeInTheDocument();
    expect(screen.queryByText(/STUBuntagged/i)).not.toBeInTheDocument();
  });

  it('asks for the PDF dated in the viewer time zone', async () => {
    api.topPosts.mockResolvedValue([]);
    renderWithProviders(<Engagement />);
    fireEvent.click(screen.getByRole('button', { name: /download pdf/i }));
    await waitFor(() => expect(api.reportPdf).toHaveBeenCalledTimes(1));
    const tz = api.reportPdf.mock.calls[0][0];
    expect(typeof tz).toBe('string');
    expect(tz).toMatch(/^[A-Za-z_]+(\/[A-Za-z_+-]+)*$|^UTC$/);
  });
});
