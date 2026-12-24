/**
 * Accessibility tests for the Settings > Integrations tab (Bug #305).
 *
 * The tab sits under the Settings page <h1>, so its headings must not skip a level.
 */
import { describe, it, expect, jest } from '@jest/globals';
import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders as render } from '@/__tests__/setup/test-utils';
import { IntegrationsTab } from '../IntegrationsTab';
import { settingsApi } from '@/api/settings';

jest.mock('@/api/client', () => ({
  __esModule: true,
  default: {
    get: jest.fn().mockResolvedValue({ data: { status: 'unavailable' } }),
  },
}));

jest.mock('@/api/settings', () => ({
  settingsApi: {
    getWebSearchConfig: jest.fn().mockResolvedValue({}),
    getIntegrationStatus: jest.fn().mockResolvedValue({ anthropic: true }),
    testConnection: jest.fn(),
  },
}));

jest.mock('@/hooks/usePreferences', () => ({
  useAutoRefreshInterval: () => false,
}));

/**
 * Collect the numeric heading levels in document order.
 *
 * @param container - Element to search within
 * @returns Heading levels (1-6) in the order they appear
 */
function headingLevels(container: HTMLElement): number[] {
  return within(container)
    .getAllByRole('heading')
    .map(h => Number(h.tagName.charAt(1)));
}

describe('IntegrationsTab heading order (#305)', () => {
  it('does not skip a heading level beneath the page h1', async () => {
    const { container } = render(
      <div>
        <h1>Settings</h1>
        <IntegrationsTab />
      </div>
    );

    // Integration names render as headings; wait for the list to appear.
    expect(await screen.findByRole('heading', { name: 'Anthropic Claude API' })).toBeInTheDocument();

    const levels = headingLevels(container);
    expect(levels[0]).toBe(1);
    levels.forEach((level, i) => {
      if (i === 0) return;
      expect(level).toBeLessThanOrEqual(levels[i - 1] + 1);
    });
  });

  it('renders integration names as h2 under the page heading', async () => {
    render(
      <div>
        <h1>Settings</h1>
        <IntegrationsTab />
      </div>
    );

    expect(await screen.findByRole('heading', { level: 2, name: 'Anthropic Claude API' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { level: 3, name: 'Anthropic Claude API' })).toBeNull();
  });
});

describe('IntegrationsTab (Bug #317)', () => {
  it('shows Anthropic as connected, not Coming Soon', async () => {
    render(<IntegrationsTab />);
    const card = (await screen.findByRole('heading', { name: 'Anthropic Claude API' })).closest('div.rounded-lg') as HTMLElement;
    expect(await within(card).findByText('Connected')).toBeInTheDocument();
    expect(within(card).queryByText(/coming soon/i)).toBeNull();
  });

  it('tests a saved web-search key without retyping it', async () => {
    (settingsApi.getWebSearchConfig as jest.Mock).mockResolvedValue({
      provider: 'brave', brave_api_key_configured: true, tavily_api_key_configured: false, serpapi_api_key_configured: false, brave_api_key_source: 'app', can_edit: true, // pragma: allowlist secret (Task 23: an admin)
    });
    (settingsApi.testConnection as jest.Mock).mockResolvedValue({ success: true, message: 'Successfully connected', provider: 'brave', results_count: 3 });
    const user = userEvent.setup();
    render(<IntegrationsTab />);
    const card = (await screen.findByRole('heading', { name: 'Brave Search' })).closest('div.rounded-lg') as HTMLElement;
    await user.click(await within(card).findByRole('button', { name: 'Configure' }));
    await user.click(await screen.findByRole('button', { name: /test saved key/i }));
    expect(await screen.findByText('Successfully connected')).toBeInTheDocument();
    expect((settingsApi.testConnection as jest.Mock).mock.calls[0][0]).toEqual({ provider: 'brave' });
  });

  it('shows when to retry a rate-limited key test, not a generic failure (final review F3)', async () => {
    (settingsApi.getWebSearchConfig as jest.Mock).mockResolvedValue({
      provider: 'brave', brave_api_key_configured: true, tavily_api_key_configured: false, serpapi_api_key_configured: false, brave_api_key_source: 'app', can_edit: true, // pragma: allowlist secret (Task 23: an admin)
    });
    (settingsApi.testConnection as jest.Mock).mockRejectedValue({ response: { status: 429, data: { error: { message: 'Rate limit exceeded', retry_after: 30 } } } });
    const user = userEvent.setup();
    render(<IntegrationsTab />);
    const card = (await screen.findByRole('heading', { name: 'Brave Search' })).closest('div.rounded-lg') as HTMLElement;
    await user.click(await within(card).findByRole('button', { name: 'Configure' }));
    await user.click(await screen.findByRole('button', { name: /test saved key/i }));
    expect(await screen.findByText(/try again in 30 seconds/i)).toBeInTheDocument();
  });
});
