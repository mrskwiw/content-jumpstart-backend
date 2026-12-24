/**
 * QA-1223 (#342 lows): auth buttons that navigate push one history entry on a
 * double click, and an invalid reset link says it expired and offers a new one.
 */
import { describe, it, expect, jest, beforeEach } from '@jest/globals';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { AxiosError, AxiosHeaders } from 'axios';
import { renderWithRouter } from '@/__tests__/setup/test-utils';
import { authApi } from '@/api/auth';
import ForgotPassword from '../ForgotPassword';
import ResetPassword from '../ResetPassword';
import VerifyEmail from '../VerifyEmail';
import Login from '../Login';

const navigateSpy = jest.fn();
jest.mock('react-router-dom', () => ({
  ...(jest.requireActual('react-router-dom') as object),
  useNavigate: () => navigateSpy,
}));

const authState = { login: jest.fn(), isAuthenticated: false, isLoading: false };
jest.mock('@/contexts/AuthContext', () => ({ useAuth: () => authState }));
jest.mock('@/api/auth', () => ({
  authApi: {
    forgotPassword: jest.fn(),
    verifyEmail: jest.fn(),
    resendVerification: jest.fn(),
    resetPassword: jest.fn(),
  },
}));

function make400(detail: string): AxiosError {
  return new AxiosError('Request failed', 'ERR_BAD_REQUEST', undefined, undefined, {
    status: 400,
    statusText: 'Bad Request',
    data: { detail },
    headers: {},
    config: { headers: new AxiosHeaders() },
  });
}

describe('double-click navigation pushes one history entry', () => {
  beforeEach(() => jest.clearAllMocks());

  it('Login "Forgot password?"', async () => {
    const user = userEvent.setup();
    renderWithRouter(<Login />);
    await user.dblClick(screen.getByRole('button', { name: /forgot password/i }));
    expect(navigateSpy).toHaveBeenCalledTimes(1);
  });

  it('Forgot password "Back to sign in"', async () => {
    const user = userEvent.setup();
    renderWithRouter(<ForgotPassword />);
    await user.dblClick(screen.getByRole('button', { name: /back to sign in/i }));
    expect(navigateSpy).toHaveBeenCalledTimes(1);
  });

  it('Verify email "Back to sign in"', async () => {
    (authApi.verifyEmail as jest.Mock).mockImplementation(() => Promise.reject(make400('bad')));
    const user = userEvent.setup();
    renderWithRouter(<VerifyEmail />, { initialEntries: ['/verify-email?token=abc'] });
    await user.dblClick(await screen.findByRole('button', { name: /back to sign in/i }));
    expect(navigateSpy).toHaveBeenCalledTimes(1);
  });

  it('Reset password "Request a new link"', async () => {
    const user = userEvent.setup();
    renderWithRouter(<ResetPassword />, { initialEntries: ['/reset-password'] });
    await user.dblClick(screen.getByRole('button', { name: /request a new link/i }));
    expect(navigateSpy).toHaveBeenCalledTimes(1);
  });
});

describe('invalid reset link', () => {
  beforeEach(() => jest.clearAllMocks());

  it('says the link has expired and offers a new one after the server rejects the token', async () => {
    (authApi.resetPassword as jest.Mock).mockImplementation(() =>
      Promise.reject(make400('Invalid or expired reset link. Please request a new one.')),
    );
    const user = userEvent.setup();
    renderWithRouter(<ResetPassword />, { initialEntries: ['/reset-password?token=fake'] });
    await user.type(document.getElementById('new-password') as HTMLElement, 'Abcdefg1');
    await user.type(document.getElementById('confirm-password') as HTMLElement, 'Abcdefg1');
    await user.click(screen.getByRole('button', { name: /update password/i }));
    expect(
      await screen.findByText(/This link has expired — request a new one/),
    ).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.getByRole('button', { name: /request a new link/i })).toBeInTheDocument(),
    );
    expect(screen.queryByLabelText(/new password/i)).not.toBeInTheDocument();
  });

  it('keeps the form for a rejected password (not a link problem)', async () => {
    (authApi.resetPassword as jest.Mock).mockImplementation(() =>
      Promise.reject(make400('New password must be different from your current password')),
    );
    const user = userEvent.setup();
    renderWithRouter(<ResetPassword />, { initialEntries: ['/reset-password?token=ok'] });
    await user.type(document.getElementById('new-password') as HTMLElement, 'Abcdefg1');
    await user.type(document.getElementById('confirm-password') as HTMLElement, 'Abcdefg1');
    await user.click(screen.getByRole('button', { name: /update password/i }));
    expect(await screen.findByText(/must be different/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /update password/i })).toBeInTheDocument();
  });
});
