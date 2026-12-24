/** Bug #341: a failed config/status load is an error + Retry, not "Not configured" / a Stub default. */
import { describe, it, expect, jest, beforeEach } from '@jest/globals';
import { render, screen, fireEvent } from '@testing-library/react';
import { renderWithProviders } from '@/test-utils';
import { serverError, rateLimited } from '@/__tests__/setup/httpErrors';
import Integrations from '../Integrations';

jest.mock('@/api/settings', () => ({
  settingsApi: {
    getWebSearchConfig: jest.fn(), getIntegrationStatus: jest.fn(), updateWebSearchConfig: jest.fn(),
    testConnection: jest.fn(), deleteWebSearchKey: jest.fn(),
  },
}));
import { settingsApi } from '@/api/settings';

const cfg = settingsApi.getWebSearchConfig as jest.Mock<() => Promise<unknown>>;
const status = settingsApi.getIntegrationStatus as jest.Mock<() => Promise<unknown>>;
const goodCfg = { provider: 'brave', brave_api_key_configured: true, tavily_api_key_configured: false, serpapi_api_key_configured: false, brave_api_key_source: 'app', can_edit: true }; // pragma: allowlist secret

function renderPage() {
  const { wrapper } = renderWithProviders();
  render(<Integrations />, { wrapper });
}

describe('Integrations page load failure (#341)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    status.mockResolvedValue({});
  });

  it('config 500: error + Retry instead of an editable form defaulting to Stub; Retry reloads', async () => {
    cfg.mockRejectedValueOnce(serverError()).mockResolvedValue(goodCfg);
    renderPage();
    expect(await screen.findByText(/couldn't load your integration settings/i)).toBeInTheDocument();
    expect(screen.queryByLabelText(/active provider/i)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /retry/i }));
    expect(await screen.findByLabelText(/active provider/i)).toHaveValue('brave');
  });

  it('config 429 with Retry-After: 30 says when to retry', async () => {
    cfg.mockRejectedValue(rateLimited(30));
    renderPage();
    expect(await screen.findByText(/try again in 30 seconds/i)).toBeInTheDocument();
    expect(screen.queryByLabelText(/active provider/i)).not.toBeInTheDocument();
  });

  it('status 500 alone: shows the error banner with Retry', async () => {
    cfg.mockResolvedValue(goodCfg);
    status.mockRejectedValueOnce(serverError()).mockResolvedValue({});
    renderPage();
    expect(await screen.findByText(/couldn't load integration status/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /retry/i }));
    await screen.findByLabelText(/active provider/i);
    expect(screen.queryByText(/couldn't load integration status/i)).not.toBeInTheDocument();
  });
});
