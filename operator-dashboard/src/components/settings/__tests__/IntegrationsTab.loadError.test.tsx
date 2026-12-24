/** Bug #341: failed status loads are an error + Retry, not every integration "Disconnected / Connect". */
import { describe, it, expect, jest, beforeEach } from '@jest/globals';
import { screen, fireEvent } from '@testing-library/react';
import { renderWithProviders as render } from '@/__tests__/setup/test-utils';
import { serverError, rateLimited } from '@/__tests__/setup/httpErrors';
import { IntegrationsTab } from '../IntegrationsTab';
import { settingsApi } from '@/api/settings';

jest.mock('@/api/client', () => ({
  __esModule: true,
  default: { get: jest.fn().mockResolvedValue({ data: { status: 'unavailable' } }) },
}));
jest.mock('@/api/settings', () => ({
  settingsApi: { getWebSearchConfig: jest.fn(), getIntegrationStatus: jest.fn(), testConnection: jest.fn() },
}));
jest.mock('@/hooks/usePreferences', () => ({ useAutoRefreshInterval: () => false }));

const cfg = settingsApi.getWebSearchConfig as jest.Mock<() => Promise<unknown>>;
const status = settingsApi.getIntegrationStatus as jest.Mock<() => Promise<unknown>>;

describe('IntegrationsTab load failure (#341)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    cfg.mockResolvedValue({ brave_api_key_configured: true, tavily_api_key_configured: false, serpapi_api_key_configured: false });
    status.mockResolvedValue({ anthropic: true });
  });

  it('status 500: error + Retry, no "Not configured" cards; Retry restores them', async () => {
    status.mockRejectedValueOnce(serverError()).mockResolvedValue({ anthropic: true });
    render(<IntegrationsTab />);
    expect(await screen.findByText(/couldn't load integration status/i)).toBeInTheDocument();
    expect(screen.queryByText('Not configured')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Connect' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /retry/i }));
    expect(await screen.findByRole('heading', { name: 'Anthropic Claude API' })).toBeInTheDocument();
  });

  it('web-search 429 with Retry-After: 30 says when to retry', async () => {
    cfg.mockRejectedValue(rateLimited(30));
    render(<IntegrationsTab />);
    expect(await screen.findByText(/try again in 30 seconds/i)).toBeInTheDocument();
    expect(screen.queryByText('Not configured')).not.toBeInTheDocument();
  });
});
