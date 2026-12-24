/** Bug #341: a failed results load shows an error with Retry, never "No research results found". */
import { screen, fireEvent } from '@testing-library/react';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import { serverError, rateLimited } from '@/__tests__/setup/httpErrors';
import ResearchResults from '../Results';

jest.mock('@/api', () => ({
  researchApi: { getAllResults: jest.fn(), listTools: jest.fn() },
  clientsApi: { list: jest.fn() },
}));
import { researchApi, clientsApi } from '@/api';

const api = researchApi as jest.Mocked<typeof researchApi>;

describe('ResearchResults load failure (#341)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    (clientsApi.list as jest.Mock).mockResolvedValue([]);
    api.listTools.mockResolvedValue([] as never);
  });

  it('500: error + Retry, no empty-state copy; Retry reloads', async () => {
    api.getAllResults.mockRejectedValueOnce(serverError()).mockResolvedValue({ results: [], total: 0 } as never);
    renderWithProviders(<ResearchResults />);
    expect(await screen.findByText(/couldn't load research results/i)).toBeInTheDocument();
    expect(screen.queryByText(/No research results found/i)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /retry/i }));
    expect(await screen.findByText(/No research results found/i)).toBeInTheDocument();
  });

  it('429 with Retry-After: 30 says when to retry', async () => {
    api.getAllResults.mockRejectedValue(rateLimited(30));
    renderWithProviders(<ResearchResults />);
    expect(await screen.findByText(/try again in 30 seconds/i)).toBeInTheDocument();
    expect(screen.queryByText(/No research results found/i)).not.toBeInTheDocument();
  });
});
