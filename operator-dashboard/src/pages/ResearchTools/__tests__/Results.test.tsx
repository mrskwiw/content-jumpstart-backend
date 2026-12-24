import { describe, it, expect, jest, beforeEach } from '@jest/globals';
import { screen, within, fireEvent, waitFor } from '@testing-library/react';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import ResearchResults from '../Results';

jest.mock('@/api', () => ({
  researchApi: {
    getAllResults: jest.fn(),
    listTools: jest.fn(),
  },
  clientsApi: { list: jest.fn() },
}));
import { researchApi, clientsApi } from '@/api';

const api = researchApi as jest.Mocked<typeof researchApi>;
const clients = clientsApi as jest.Mocked<typeof clientsApi>;

describe('Research Results tool filter (Bug #307)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    clients.list.mockResolvedValue([] as never);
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

describe('Research Results client column (issue-018)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    api.listTools.mockResolvedValue([] as never);
    clients.list.mockResolvedValue([
      { id: 'c1', name: 'Acme Dental' },
      { id: 'c2', name: 'Bright Bakery' },
    ] as never);
    api.getAllResults.mockResolvedValue({
      results: ['c1', 'c2'].map((clientId, i) => ({
        id: `r${i}`, clientId, toolName: 'seo_keyword_research', toolLabel: 'SEO Keyword Research',
        createdAt: '2026-12-19T00:00:00Z', outputs: {}, data: {}, status: 'completed',
      })),
      total: 2,
    } as never);
  });

  it('results list shows the client name', async () => {
    renderWithProviders(<ResearchResults />);
    const rows = await screen.findAllByRole('heading', { level: 2 });
    expect(rows).toHaveLength(2);
    // the client name sits in each row (the filter <option> has the same text)
    const names = (await screen.findAllByText(/^(Acme Dental|Bright Bakery)$/))
      .filter((el) => el.tagName === 'P')
      .map((el) => el.textContent);
    expect(names).toEqual(['Acme Dental', 'Bright Bakery']);
  });

  it('offers a client filter that is sent to the API', async () => {
    renderWithProviders(<ResearchResults />);
    const select = await screen.findByLabelText(/filter by client/i);
    await screen.findByRole('option', { name: 'Bright Bakery' });
    fireEvent.change(select, { target: { value: 'c2' } });
    await waitFor(() =>
      expect(api.getAllResults).toHaveBeenLastCalledWith(expect.objectContaining({ clientId: 'c2' }))
    );
  });

  it('says so, with a retry, when client names fail to load', async () => {
    clients.list.mockRejectedValue(new Error('down'));
    renderWithProviders(<ResearchResults />);
    expect(await screen.findByRole('alert')).toHaveTextContent(/client names could not be loaded/i);
    clients.list.mockResolvedValue([{ id: 'c1', name: 'Acme Dental' }] as never);
    fireEvent.click(screen.getByRole('button', { name: /retry/i }));
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument());
  });
});
