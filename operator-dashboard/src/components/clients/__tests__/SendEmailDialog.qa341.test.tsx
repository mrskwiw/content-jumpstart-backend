/** QA #341: Send Email sends once and reports failure. */
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { toast } from 'sonner';
import { SendEmailDialog } from '../SendEmailDialog';
import { clientsApi } from '@/api/clients';
import { renderWithProviders } from '@/test-utils';
import { serverError } from '@/__tests__/setup/httpErrors';

jest.mock('sonner', () => ({ toast: Object.assign(jest.fn(), { success: jest.fn(), error: jest.fn() }) }));
jest.mock('@/api/clients', () => ({ clientsApi: { sendEmail: jest.fn() } }));
const api = clientsApi as jest.Mocked<typeof clientsApi>;
const CLIENT = { id: 'c1', name: 'Acme', email: 'a@acme.co' } as never;

function open() {
  const { wrapper } = renderWithProviders();
  render(<SendEmailDialog client={CLIENT} onClose={jest.fn()} onSuccess={jest.fn()} />, { wrapper });
  fireEvent.change(screen.getByPlaceholderText('Email subject...'), { target: { value: 'Hello' } });
  fireEvent.change(screen.getByPlaceholderText('Write your message...'), { target: { value: 'Body' } });
}
const sendBtn = () => screen.getByRole('button', { name: /send email|sending/i });

describe('Send Email (#341)', () => {
  beforeEach(() => jest.clearAllMocks());

  it('double-click sends one email', async () => {
    api.sendEmail.mockImplementation(() => new Promise((r) => setTimeout(() => r({ status: 'sent' } as never), 50)));
    open();
    fireEvent.click(sendBtn());
    fireEvent.click(sendBtn());
    await waitFor(() => expect(api.sendEmail).toHaveBeenCalledTimes(1));
  });

  it('a 500 toasts a friendly error and Send is usable again', async () => {
    api.sendEmail.mockRejectedValue(serverError());
    open();
    fireEvent.click(sendBtn());
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
    expect(String(jest.mocked(toast.error).mock.calls[0][0])).not.toMatch(/status code/i);
    await waitFor(() => expect(sendBtn()).toBeEnabled());
  });
});
