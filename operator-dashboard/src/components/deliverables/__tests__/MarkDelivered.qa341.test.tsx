/** QA #341: Mark Delivered validates the proof URL, reports failure, never double-submits. */
import { screen, fireEvent, waitFor } from '@testing-library/react';
import { toast } from 'sonner';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import { OverviewTab } from '../tabs/OverviewTab';
import { deliverablesApi } from '@/api/deliverables';
import { serverError, rateLimited } from '@/__tests__/setup/httpErrors';
import { mockDeliverables } from '@/__tests__/setup/fixtures';
import type { DeliverableDetails } from '@/types/domain';

jest.mock('sonner', () => ({ toast: Object.assign(jest.fn(), { success: jest.fn(), error: jest.fn() }) }));
jest.mock('@/api/deliverables', () => ({ deliverablesApi: { markDelivered: jest.fn() } }));

const api = deliverablesApi as jest.Mocked<typeof deliverablesApi>;
const DETAILS = { ...mockDeliverables[0], posts: [] } as unknown as DeliverableDetails;

function open() {
  renderWithProviders(<OverviewTab deliverable={DETAILS} />);
  fireEvent.click(screen.getByRole('button', { name: /^mark delivered$/i }));
  return screen.getByRole('dialog');
}
const confirmBtn = () => {
  const dialog = screen.getByRole('dialog');
  return Array.from(dialog.querySelectorAll('button')).find((b) => /mark delivered/i.test(b.textContent ?? ''))!;
};

describe('Mark Delivered dialog (#341)', () => {
  beforeEach(() => jest.clearAllMocks());

  it('double-click sends one PATCH', async () => {
    api.markDelivered.mockResolvedValue({} as never);
    open();
    fireEvent.click(confirmBtn());
    fireEvent.click(confirmBtn());
    await waitFor(() => expect(api.markDelivered).toHaveBeenCalledTimes(1));
  });

  it('a 500 toasts, keeps the dialog open and the button usable', async () => {
    api.markDelivered.mockRejectedValue(serverError());
    open();
    fireEvent.click(confirmBtn());
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
    expect((toast.error as unknown as jest.Mock).mock.calls[0][0]).not.toMatch(/status code/i);
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    await waitFor(() => expect(confirmBtn()).toBeEnabled());
  });

  it('a 429 says when to retry', async () => {
    api.markDelivered.mockRejectedValue(rateLimited(12));
    open();
    fireEvent.click(confirmBtn());
    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect((toast.error as unknown as jest.Mock).mock.calls[0][0]).toMatch(/try again in 12 seconds/i);
  });

  it('an invalid proof URL shows an inline error and sends nothing', async () => {
    open();
    fireEvent.change(screen.getByLabelText(/proof url/i), { target: { value: 'not a url' } });
    fireEvent.click(confirmBtn());
    expect(await screen.findByText(/valid link starting with http/i)).toBeInTheDocument();
    expect(api.markDelivered).not.toHaveBeenCalled();
  });

  it('a valid proof URL is sent', async () => {
    api.markDelivered.mockResolvedValue({} as never);
    open();
    fireEvent.change(screen.getByLabelText(/proof url/i), { target: { value: 'https://example.com/p' } });
    fireEvent.click(confirmBtn());
    await waitFor(() =>
      expect(api.markDelivered).toHaveBeenCalledWith(
        DETAILS.id,
        expect.objectContaining({ proofUrl: 'https://example.com/p' }),
      ),
    );
  });
});
