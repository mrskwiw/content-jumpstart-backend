/** Task 23 (#345): web-search keys are per instance; only an admin changes them. */
import { describe, it, expect, jest, beforeEach } from '@jest/globals';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { renderWithProviders } from '@/test-utils';
import Integrations from '../Integrations';
import { settingsApi, type WebSearchConfig } from '@/api/settings';

jest.mock('sonner', () => ({ toast: Object.assign(jest.fn(), { success: jest.fn(), error: jest.fn() }) }));
jest.mock('@/api/settings', () => ({
  settingsApi: {
    getWebSearchConfig: jest.fn(),
    getIntegrationStatus: jest.fn(),
    updateWebSearchConfig: jest.fn(),
    testConnection: jest.fn(),
    deleteApiKey: jest.fn(),
  },
}));
const api = settingsApi as jest.Mocked<typeof settingsApi>;

const BASE: WebSearchConfig = {
  provider: 'brave',
  brave_api_key_configured: true,
  tavily_api_key_configured: true,
  serpapi_api_key_configured: false,
  brave_api_key_source: 'app', // pragma: allowlist secret
  tavily_api_key_source: 'environment', // pragma: allowlist secret
  serpapi_api_key_source: null,
  can_edit: false,
};

function renderPage() {
  const { wrapper } = renderWithProviders();
  render(<Integrations />, { wrapper });
}

describe('Integrations — instance web search (Task 23)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    api.getIntegrationStatus.mockResolvedValue({} as never);
  });

  it('a non-admin sees the status read-only with the admin-only notice', async () => {
    api.getWebSearchConfig.mockResolvedValue(BASE);
    renderPage();
    expect(await screen.findByText('Only an admin can change web search keys')).toBeInTheDocument();
    expect(screen.getByText(/Configured — saved in app/)).toBeInTheDocument();
    expect(screen.getByText(/Configured — deploy environment/)).toBeInTheDocument();
    expect(screen.queryByLabelText('Brave API Key')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Active Provider')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /save changes/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /delete key/i })).not.toBeInTheDocument();
  });

  it('an admin can edit; Delete Key is offered only for a key saved in the app', async () => {
    api.getWebSearchConfig.mockResolvedValue({ ...BASE, can_edit: true });
    renderPage();
    expect(await screen.findByLabelText('Brave API Key')).toBeInTheDocument();
    expect(screen.queryByText('Only an admin can change web search keys')).not.toBeInTheDocument();
    // Brave is saved in the app (deletable); Tavily comes from the deploy env (not).
    expect(screen.getAllByRole('button', { name: /delete key/i })).toHaveLength(1);
    expect(screen.getByRole('button', { name: /save changes/i })).toBeInTheDocument();
  });

  it('after deleting the stored key, a deploy-env key still shows as configured from the environment', async () => {
    api.getWebSearchConfig
      .mockResolvedValueOnce({ ...BASE, can_edit: true })
      .mockResolvedValueOnce({ ...BASE, can_edit: true, brave_api_key_source: 'environment' }); // pragma: allowlist secret
    api.deleteApiKey.mockResolvedValue(undefined);
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: /delete key/i }));
    const dialog = await screen.findByRole('dialog');
    const confirm = Array.from(dialog.querySelectorAll('button')).find((b) => /^delete/i.test(b.textContent ?? ''))!;
    fireEvent.click(confirm);
    await waitFor(() => expect(api.deleteApiKey).toHaveBeenCalledWith('brave'));
    await waitFor(() => expect(screen.getAllByText(/Configured — deploy environment/)).toHaveLength(2));
    expect(screen.queryByRole('button', { name: /delete key/i })).not.toBeInTheDocument();
  });
});
