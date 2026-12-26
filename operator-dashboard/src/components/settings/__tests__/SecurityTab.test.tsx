/**
 * BUGS #287: the privacy notice (section 15) sends readers to Settings to review or
 * delete their data. These tests pin that the Security tab actually offers both:
 * a personal data export for every user, and a working, typed-confirmation delete.
 */
import { describe, it, expect, beforeEach, afterEach, jest } from '@jest/globals';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithRouter } from '@/__tests__/setup/test-utils';
import { SecurityTab } from '../SecurityTab';
import * as privacyApi from '@/api/privacyApi';

const logout = jest.fn<() => Promise<void>>();
let isSuperuser = false;
let isAuthenticated = false;

jest.mock('@/contexts/AuthContext', () => ({
  useAuth: () => ({ user: { isSuperuser }, isAuthenticated, logout }),
}));

const mockNavigate = jest.fn();
jest.mock('react-router-dom', () => ({
  ...(jest.requireActual('react-router-dom') as object),
  useNavigate: () => mockNavigate,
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

  it('does not promise permanent erasure it does not perform (Codex review of 73fc697)', async () => {
    renderWithRouter(<SecurityTab />);
    await userEvent.click(screen.getByRole('button', { name: /delete my account/i }));
    expect(screen.queryByText(/permanent/i)).not.toBeInTheDocument();
    expect(screen.getByText(/for 30 days an administrator can restore it/i)).toBeInTheDocument();
    expect(screen.getByText(/erased automatically/i)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /support@content-jumpstart.com/i })).toHaveAttribute(
      'href',
      'mailto:support@content-jumpstart.com'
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
    const confirm = screen.getByRole('button', { name: /confirm deletion/i });
    expect(confirm).toBeDisabled();

    await userEvent.type(screen.getByLabelText(/type delete to confirm/i), 'delete');
    expect(confirm).toBeDisabled();
    await userEvent.clear(screen.getByLabelText(/type delete to confirm/i));
    await userEvent.type(screen.getByLabelText(/type delete to confirm/i), 'DELETE');
    // DELETE alone is not enough: the current password is required too (BUGS #296).
    expect(confirm).toBeDisabled();
    await userEvent.type(screen.getByLabelText(/current password/i), 'Secret!Pass1');
    expect(confirm).toBeEnabled();

    await userEvent.click(confirm);

    await waitFor(() => expect(api.deleteMyAccount).toHaveBeenCalledWith('Secret!Pass1'));
    expect(api.deleteMyAccount).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(logout).toHaveBeenCalledTimes(1));
  });

  it('shows the server reason when deletion is refused (last administrator)', async () => {
    api.deleteMyAccount.mockRejectedValue({
      response: { data: { detail: 'Cannot delete the last active administrator' } },
    });
    renderWithRouter(<SecurityTab />);

    await userEvent.click(screen.getByRole('button', { name: /delete my account/i }));
    await userEvent.type(screen.getByLabelText(/type delete to confirm/i), 'DELETE');
    await userEvent.type(screen.getByLabelText(/current password/i), 'Secret!Pass1');
    await userEvent.click(screen.getByRole('button', { name: /confirm deletion/i }));

    expect(
      await screen.findByText(/cannot delete the last active administrator/i)
    ).toBeInTheDocument();
    expect(logout).not.toHaveBeenCalled();
  });

  it('shows the server error and stays signed in when the password is wrong', async () => {
    api.deleteMyAccount.mockRejectedValue({
      response: { status: 403, data: { detail: 'Password is incorrect' } },
    });
    renderWithRouter(<SecurityTab />);

    await userEvent.click(screen.getByRole('button', { name: /delete my account/i }));
    await userEvent.type(screen.getByLabelText(/type delete to confirm/i), 'DELETE');
    await userEvent.type(screen.getByLabelText(/current password/i), 'wrong');
    await userEvent.click(screen.getByRole('button', { name: /confirm deletion/i }));

    expect(await screen.findByText(/password is incorrect/i)).toBeInTheDocument();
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
    expect(screen.getByLabelText(/current password/i)).toHaveValue('');
    expect(api.deleteMyAccount).not.toHaveBeenCalled();
  });

  it('points administrators to Settings → Data; the workspace close is not here', () => {
    isSuperuser = true;
    const { unmount } = renderWithRouter(<SecurityTab />);
    expect(screen.getByText(/settings → data/i)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /close workspace/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /export all data/i })).not.toBeInTheDocument();
    unmount();

    isSuperuser = false;
    renderWithRouter(<SecurityTab />);
    expect(screen.queryByText(/settings → data/i)).not.toBeInTheDocument();
  });
});

describe('SecurityTab - session status (Bug #307)', () => {
  beforeEach(() => localStorage.clear());
  afterEach(() => localStorage.clear());

  it('shows Authenticated when the session is signed in', () => {
    isAuthenticated = true;
    renderWithRouter(<SecurityTab />);
    expect(screen.getByText('Authenticated')).toBeInTheDocument();
  });

  it('shows Not authenticated when signed out', () => {
    isAuthenticated = false;
    renderWithRouter(<SecurityTab />);
    expect(screen.getByText('Not authenticated')).toBeInTheDocument();
  });
});

describe('SecurityTab — Sign Out & Clear Session (AUTH-COOKIES)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    logout.mockResolvedValue(undefined);
  });

  it('ends the cookie session via logout() once, then navigates to /login', async () => {
    renderWithRouter(<SecurityTab />);

    await userEvent.click(screen.getByRole('button', { name: /sign out & clear session/i }));

    await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith('/login'));
    expect(logout).toHaveBeenCalledTimes(1);
    expect(logout.mock.invocationCallOrder[0]).toBeLessThan(mockNavigate.mock.invocationCallOrder[0]);
  });
});
