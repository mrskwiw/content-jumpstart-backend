/** QA #341: Deliverable Download reports failure (toast, not alert) and never double-submits. */
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { toast } from 'sonner';
import Deliverables from '@/pages/Deliverables';
import { deliverablesApi } from '@/api/deliverables';
import { renderWithProviders } from '@/test-utils';
import { serverError, rateLimited } from '@/__tests__/setup/httpErrors';
import { mockDeliverables } from '@/__tests__/setup/fixtures';

jest.mock('sonner', () => ({ toast: Object.assign(jest.fn(), { success: jest.fn(), error: jest.fn() }) }));
jest.mock('@/api/deliverables', () => ({
  deliverablesApi: { list: jest.fn(), markDelivered: jest.fn(), download: jest.fn() },
}));
jest.mock('@/api/clients', () => ({ clientsApi: { list: jest.fn().mockResolvedValue([]) } }));

const api = deliverablesApi as jest.Mocked<typeof deliverablesApi>;

function renderPage() {
  const { wrapper } = renderWithProviders();
  render(<Deliverables />, { wrapper });
}

describe('Deliverables download (#341)', () => {
  let alertSpy: jest.SpyInstance;
  beforeEach(() => {
    jest.clearAllMocks();
    alertSpy = jest.spyOn(window, 'alert').mockImplementation(() => undefined);
    api.list.mockResolvedValue([mockDeliverables[0]]);
  });
  afterEach(() => alertSpy.mockRestore());

  it('a 500 toasts a friendly error (no alert, no raw text) and Download is usable again', async () => {
    api.download.mockRejectedValue(serverError());
    renderPage();
    fireEvent.click((await screen.findAllByRole('button', { name: /^download$/i }))[0]);
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
    expect((toast.error as unknown as jest.Mock).mock.calls[0][0]).not.toMatch(/status code/i);
    expect(alertSpy).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.getAllByRole('button', { name: /^download$/i })[0]).toBeEnabled());
  });

  it('a missing file says to export again', async () => {
    api.download.mockRejectedValue(
      Object.assign(new Error('nf'), { isAxiosError: true, response: { status: 404, data: new Blob([]) } }),
    );
    renderPage();
    fireEvent.click((await screen.findAllByRole('button', { name: /^download$/i }))[0]);
    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect((toast.error as unknown as jest.Mock).mock.calls[0][0]).toMatch(
      /no longer available\. Export the project again to get a new copy/i,
    );
  });

  it('a 429 says when to retry', async () => {
    api.download.mockRejectedValue(rateLimited(30));
    renderPage();
    fireEvent.click((await screen.findAllByRole('button', { name: /^download$/i }))[0]);
    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect((toast.error as unknown as jest.Mock).mock.calls[0][0]).toMatch(/try again in 30 seconds/i);
  });

  it('double-click downloads once', async () => {
    URL.createObjectURL = jest.fn(() => 'blob:x');
    URL.revokeObjectURL = jest.fn();
    api.download.mockResolvedValue({ blob: new Blob(['x']), filename: 'a.txt' });
    renderPage();
    const btn = (await screen.findAllByRole('button', { name: /^download$/i }))[0];
    fireEvent.click(btn);
    fireEvent.click(btn);
    await waitFor(() => expect(api.download).toHaveBeenCalledTimes(1));
  });
});
