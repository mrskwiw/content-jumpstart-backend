/** QA #341: Integrations Delete Key / Save report with toasts (no alert) and never double-submit. */
import { describe, it, expect, jest, beforeEach } from '@jest/globals';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { toast } from 'sonner';
import { renderWithProviders } from '@/test-utils';
import Integrations from '../Integrations';
import { settingsApi } from '@/api/settings';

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
const CONFIGURED = {
  provider: 'brave', brave_api_key_configured: true, tavily_api_key_configured: false, serpapi_api_key_configured: false, brave_api_key_source: 'app', can_edit: true, // pragma: allowlist secret (Task 23: an admin)
};

async function openDelete() {
  const { wrapper } = renderWithProviders();
  render(<Integrations />, { wrapper });
  fireEvent.click(await screen.findByRole('button', { name: /delete key/i }));
  const dialog = await screen.findByRole('dialog');
  return Array.from(dialog.querySelectorAll('button')).find((b) => /^delete/i.test(b.textContent ?? ''))!;
}

describe('Integrations (#341)', () => {
  let alertSpy: jest.SpiedFunction<typeof window.alert>;
  beforeEach(() => {
    jest.clearAllMocks();
    alertSpy = jest.spyOn(window, 'alert').mockImplementation(() => undefined);
    api.getWebSearchConfig.mockResolvedValue(CONFIGURED as never);
    api.getIntegrationStatus.mockResolvedValue({} as never);
  });

  it('Delete Key asks in a styled dialog, deletes once on double-click, and toasts success', async () => {
    api.deleteApiKey.mockImplementation(() => new Promise((r) => setTimeout(() => r(undefined), 50)));
    const confirmBtn = await openDelete();
    fireEvent.click(confirmBtn);
    fireEvent.click(confirmBtn);
    await waitFor(() => expect(api.deleteApiKey).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(toast.success).toHaveBeenCalled());
    expect(alertSpy).not.toHaveBeenCalled();
  });

  it('a 404 on Delete Key toasts friendly text, not "Request failed with status code 404"', async () => {
    api.deleteApiKey.mockRejectedValue(
      Object.assign(new Error('Request failed with status code 404'), { response: { status: 404, data: { detail: 'No API key found for brave' } } }),
    );
    const confirmBtn = await openDelete();
    fireEvent.click(confirmBtn);
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
    expect(String(jest.mocked(toast.error).mock.calls[0][0])).not.toMatch(/status code/i);
    expect(alertSpy).not.toHaveBeenCalled();
  });

  it('Save Changes toasts instead of alert() and a failed save is reported', async () => {
    api.updateWebSearchConfig.mockRejectedValue({ response: { status: 500, data: {} } });
    const { wrapper } = renderWithProviders();
    render(<Integrations />, { wrapper });
    fireEvent.click(await screen.findByRole('button', { name: /save changes/i }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
    expect(alertSpy).not.toHaveBeenCalled();
  });

  it('a successful save toasts success, no alert', async () => {
    api.updateWebSearchConfig.mockResolvedValue(CONFIGURED as never);
    const { wrapper } = renderWithProviders();
    render(<Integrations />, { wrapper });
    fireEvent.click(await screen.findByRole('button', { name: /save changes/i }));
    await waitFor(() => expect(toast.success).toHaveBeenCalled());
    expect(alertSpy).not.toHaveBeenCalled();
  });
});
