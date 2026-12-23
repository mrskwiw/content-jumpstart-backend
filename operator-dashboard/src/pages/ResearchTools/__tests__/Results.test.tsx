import { describe, it, expect, jest, beforeEach } from '@jest/globals';
import { screen, within } from '@testing-library/react';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import ResearchResults from '../Results';

jest.mock('@/api', () => ({
  researchApi: {
    getAllResults: jest.fn(),
    listTools: jest.fn(),
  },
}));
import { researchApi } from '@/api';

const api = researchApi as jest.Mocked<typeof researchApi>;

describe('Research Results tool filter (Bug #307)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    api.getAllResults.mockResolvedValue({ results: [], total: 0 } as never);
    api.listTools.mockResolvedValue([
      { name: 'voice_analysis', label: 'Voice Analysis' },
      { name: 'seo_keyword_research', label: 'SEO Keyword Research' },
      { name: 'story_mining', label: 'Story Mining' },
      { name: 'icp_workshop', label: 'ICP Workshop' },
      { name: 'platform_strategy', label: 'Platform Strategy' },
    ] as never);
  });

  it('lists every tool from the tools API, humanised', async () => {
    renderWithProviders(<ResearchResults />);
    const select = await screen.findByLabelText(/filter by tool/i);
    await screen.findByRole('option', { name: 'Story Mining' });
    const options = within(select).getAllByRole('option').map((o) => o.textContent);
    expect(options).toEqual(
      expect.arrayContaining([
        'All Tools',
        'Voice Analysis',
        'SEO Keyword Research',
        'Story Mining',
        'ICP Workshop',
        'Platform Strategy',
      ])
    );
  });

  it('still offers the tools seen in results when the catalog request fails', async () => {
    api.listTools.mockRejectedValue(new Error('boom'));
    api.getAllResults.mockResolvedValue({
      results: [
        {
          id: 'r1', toolName: 'story_mining', toolLabel: 'Story_mining', createdAt: '2026-12-19T00:00:00Z',
          outputs: {}, data: {}, status: 'succeeded',
        },
      ],
      total: 1,
    } as never);
    renderWithProviders(<ResearchResults />);
    expect(await screen.findByRole('option', { name: 'Story Mining' })).toBeInTheDocument();
  });
});
