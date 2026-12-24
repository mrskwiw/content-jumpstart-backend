/** Task 23 (#345): the Integrations tab shows the instance's web-search status and source. */
import { describe, it, expect, jest, beforeEach } from '@jest/globals';
import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders as render } from '@/__tests__/setup/test-utils';
import { IntegrationsTab } from '../IntegrationsTab';
import { settingsApi, type WebSearchConfig } from '@/api/settings';

jest.mock('@/api/client', () => ({
  __esModule: true,
  default: { get: jest.fn().mockResolvedValue({ data: { status: 'unavailable' } }) },
}));
jest.mock('@/api/settings', () => ({
  settingsApi: {
    getWebSearchConfig: jest.fn(),
    getIntegrationStatus: jest.fn(),
    testConnection: jest.fn(),
    updateWebSearchConfig: jest.fn(),
  },
}));
jest.mock('@/hooks/usePreferences', () => ({ useAutoRefreshInterval: () => false }));

const api = settingsApi as jest.Mocked<typeof settingsApi>;
const CONFIG: WebSearchConfig = {
  provider: 'brave',
  brave_api_key_configured: true,
  tavily_api_key_configured: true,
  serpapi_api_key_configured: false,
  brave_api_key_source: 'app', // pragma: allowlist secret
  tavily_api_key_source: 'environment', // pragma: allowlist secret
  serpapi_api_key_source: null,
  can_edit: false,
};

/** The card (article-ish container) holding the heading with this name. */
async function card(name: string): Promise<HTMLElement> {
  const heading = await screen.findByRole('heading', { name });
  return heading.closest('.rounded-lg.border') as HTMLElement;
}

describe('IntegrationsTab — instance web search (Task 23)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    api.getIntegrationStatus.mockResolvedValue({ anthropic: true } as never);
  });

  it('shows where each configured key comes from', async () => {
    api.getWebSearchConfig.mockResolvedValue(CONFIG);
    render(<IntegrationsTab />);
    expect(await within(await card('Brave Search')).findByText('Ready — saved in app')).toBeInTheDocument();
    expect(await within(await card('Tavily Web Search')).findByText('Ready — deploy environment')).toBeInTheDocument();
    expect(await within(await card('SerpAPI (Google Search)')).findByText('Not configured')).toBeInTheDocument();
  });

  it('a non-admin opens a read-only view with the admin-only notice', async () => {
    api.getWebSearchConfig.mockResolvedValue(CONFIG);
    const user = userEvent.setup();
    render(<IntegrationsTab />);
    const brave = await card('Brave Search');
    await user.click(await within(brave).findByRole('button', { name: 'Details' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('Only an admin can change web search keys')).toBeInTheDocument();
    expect(within(dialog).queryByLabelText('API Key')).not.toBeInTheDocument();
    expect(within(dialog).queryByRole('button', { name: /save api key/i })).not.toBeInTheDocument();
    expect(within(dialog).queryByRole('button', { name: /test/i })).not.toBeInTheDocument();
  });

  it('an admin gets the key form', async () => {
    api.getWebSearchConfig.mockResolvedValue({ ...CONFIG, can_edit: true });
    const user = userEvent.setup();
    render(<IntegrationsTab />);
    const brave = await card('Brave Search');
    await user.click(await within(brave).findByRole('button', { name: 'Configure' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByLabelText('API Key')).toBeInTheDocument();
    expect(within(dialog).queryByText('Only an admin can change web search keys')).not.toBeInTheDocument();
  });
});
