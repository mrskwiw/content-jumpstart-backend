/** Bug #341: failed status/credentials loads are an error + Retry, not "No accounts connected yet". */
import { render, screen, fireEvent } from '@testing-library/react';
import Connections from '@/pages/Distribution/Connections';
import { distributionApi } from '@/api/distribution';
import { clientsApi } from '@/api/clients';
import { renderWithProviders } from '@/test-utils';
import { serverError, rateLimited } from '@/__tests__/setup/httpErrors';

jest.mock('@/api/distribution', () => ({
  distributionApi: {
    oauthStatus: jest.fn(), listCredentials: jest.fn(), oauthStart: jest.fn(),
    deleteCredential: jest.fn(), patchCredential: jest.fn(), connect: jest.fn(),
  },
}));
jest.mock('@/api/clients', () => ({ clientsApi: { list: jest.fn() } }));

const dist = distributionApi as jest.Mocked<typeof distributionApi>;

function renderPage() {
  const { wrapper } = renderWithProviders();
  render(<Connections />, { wrapper });
}

describe('Connections load failure (#341)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    (clientsApi.list as jest.Mock).mockResolvedValue([]);
  });

  it('500 on both: error + Retry, no empty-state copy; Retry reloads', async () => {
    dist.oauthStatus.mockRejectedValueOnce(serverError()).mockResolvedValue({ all: ['linkedin'], configured: ['linkedin'] });
    dist.listCredentials.mockRejectedValueOnce(serverError()).mockResolvedValue([]);
    renderPage();
    expect(await screen.findByText(/couldn't load your connected accounts/i)).toBeInTheDocument();
    expect(screen.queryByText(/No accounts connected yet/i)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /retry/i }));
    expect(await screen.findByText(/No accounts connected yet/i)).toBeInTheDocument();
  });

  it('429 with Retry-After: 30 says when to retry', async () => {
    dist.oauthStatus.mockRejectedValue(rateLimited(30));
    dist.listCredentials.mockResolvedValue([]);
    renderPage();
    expect(await screen.findByText(/try again in 30 seconds/i)).toBeInTheDocument();
    expect(screen.queryByText(/No accounts connected yet/i)).not.toBeInTheDocument();
  });
});
