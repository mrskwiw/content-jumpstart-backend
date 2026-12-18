/**
 * BUGS #287: the privacy notice (section 15) sends readers to Settings to review or
 * delete their data. These tests pin that the Security tab actually offers both:
 * a personal data export for every user, and a working, typed-confirmation delete.
 */
import { describe, it, expect, beforeEach, jest } from '@jest/globals';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithRouter } from '@/__tests__/setup/test-utils';
import { SecurityTab } from '../SecurityTab';
import * as privacyApi from '@/api/privacyApi';

const logout = jest.fn<() => Promise<void>>();
let isSuperuser = false;

jest.mock('@/contexts/AuthContext', () => ({
  useAuth: () => ({ user: { isSuperuser }, logout }),
}));

jest.mock('../MFAPanel', () => ({ MFAPanel: () => null }));

jest.mock('@/api/privacyApi', () => ({
  exportInstanceData: jest.fn(),
  exportMyData: jest.fn(),
  deleteMyAccount: jest.fn(),
  downloadJson: jest.fn(),
}));

const api = privacyApi as jest.Mocked<typeof privacyApi>;

describe('SecurityTab — Data & Privacy (BUGS #287)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    isSuperuser = false;
    logout.mockResolvedValue(undefined);
  });

  it('lets any user download their own data', async () => {
    api.exportMyData.mockResolvedValue({ user: { id: 'u1' } });
    renderWithRouter(<SecurityTab />);

    await userEvent.click(screen.getByRole('button', { name: /download my data/i }));

    await waitFor(() => expect(api.exportMyData).toHaveBeenCalledTimes(1));
    expect(api.downloadJson).toHaveBeenCalledWith(
      { user: { id: 'u1' } },
      expect.stringMatching(/^my_data_export_\d{4}-\d{2}-\d{2}$/)
    );
  });

  it('offers an enabled delete button, not a coming-soon stub', () => {
    renderWithRouter(<SecurityTab />);
    const button = screen.getByRole('button', { name: /delete my account/i });
    expect(button).toBeEnabled();
    expect(screen.queryByText(/coming soon/i)).not.toBeInTheDocument();
  });

  it('only deletes after the user types DELETE, then signs them out', async () => {
    api.deleteMyAccount.mockResolvedValue(undefined);
    renderWithRouter(<SecurityTab />);

    await userEvent.click(screen.getByRole('button', { name: /delete my account/i }));
    const confirm = screen.getByRole('button', { name: /permanently delete/i });
    expect(confirm).toBeDisabled();

    await userEvent.type(screen.getByLabelText(/type delete to confirm/i), 'delete');
    expect(confirm).toBeDisabled();
    await userEvent.clear(screen.getByLabelText(/type delete to confirm/i));
    await userEvent.type(screen.getByLabelText(/type delete to confirm/i), 'DELETE');
    expect(confirm).toBeEnabled();

    await userEvent.click(confirm);

    await waitFor(() => expect(api.deleteMyAccount).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(logout).toHaveBeenCalledTimes(1));
  });

  it('shows the server reason when deletion is refused (last administrator)', async () => {
    api.deleteMyAccount.mockRejectedValue({
      response: { data: { detail: 'Cannot delete the last active administrator' } },
    });
    renderWithRouter(<SecurityTab />);

    await userEvent.click(screen.getByRole('button', { name: /delete my account/i }));
    await userEvent.type(screen.getByLabelText(/type delete to confirm/i), 'DELETE');
    await userEvent.click(screen.getByRole('button', { name: /permanently delete/i }));

    expect(
      await screen.findByText(/cannot delete the last active administrator/i)
    ).toBeInTheDocument();
    expect(logout).not.toHaveBeenCalled();
  });

  it('cancelling closes the confirmation and clears what was typed', async () => {
    renderWithRouter(<SecurityTab />);

    await userEvent.click(screen.getByRole('button', { name: /delete my account/i }));
    await userEvent.type(screen.getByLabelText(/type delete to confirm/i), 'DELETE');
    await userEvent.click(screen.getByRole('button', { name: /^cancel$/i }));

    expect(screen.queryByLabelText(/type delete to confirm/i)).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: /delete my account/i }));
    expect(screen.getByLabelText(/type delete to confirm/i)).toHaveValue('');
    expect(api.deleteMyAccount).not.toHaveBeenCalled();
  });
});
