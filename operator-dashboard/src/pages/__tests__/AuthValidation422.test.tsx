/**
 * QA-1223 NEW-422-CRASH: a FastAPI 422 `detail` array was rendered as a React child
 * (React error #31) on Login, Forgot password and Verify email.
 */
import { describe, it, expect, jest, beforeEach } from '@jest/globals';
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { AxiosError, AxiosHeaders } from 'axios';
import { renderWithRouter } from '@/__tests__/setup/test-utils';
import { authApi } from '@/api/auth';
import ForgotPassword from '../ForgotPassword';
import VerifyEmail from '../VerifyEmail';
import Login from '../Login';
import { getAuthErrorMessage, isEmailUnverifiedError } from '@/utils/errorMessages';

const detail = [{ type: 'string_too_long', loc: ['body', 'email'], msg: 'String should have at most 64 characters' }];

function make422(): AxiosError {
  return new AxiosError('Request failed', 'ERR_BAD_REQUEST', undefined, undefined, {
    status: 422,
    statusText: 'Unprocessable',
    data: { detail },
    headers: {},
    config: { headers: new AxiosHeaders() },
  });
}

const authState = { login: jest.fn(), isAuthenticated: false, isLoading: false };
jest.mock('@/contexts/AuthContext', () => ({ useAuth: () => authState }));
jest.mock('@/api/auth', () => ({
  authApi: { forgotPassword: jest.fn(), verifyEmail: jest.fn(), resendVerification: jest.fn() },
}));

describe('422 detail arrays render as text', () => {
  beforeEach(() => jest.clearAllMocks());

  it('getAuthErrorMessage returns a string for a 422 array', () => {
    const msg = getAuthErrorMessage(make422());
    expect(typeof msg).toBe('string');
    expect(msg).toContain('at most 64 characters');
    expect(isEmailUnverifiedError(make422())).toBe(false);
  });

  it('Forgot password shows the message instead of crashing', async () => {
    (authApi.forgotPassword as jest.Mock).mockImplementation(() => Promise.reject(make422()));
    const user = userEvent.setup();
    renderWithRouter(<ForgotPassword />);
    await user.type(screen.getByPlaceholderText(/you@example.com/i), 'a@b.co');
    await user.click(screen.getByRole('button', { name: /send|reset/i }));
    expect(await screen.findByText(/at most 64 characters/)).toBeInTheDocument();
  });

  it('Login shows the message instead of crashing', async () => {
    (authState.login as jest.Mock).mockImplementation(() => Promise.reject(make422()));
    const user = userEvent.setup();
    renderWithRouter(<Login />);
    await user.type(screen.getByPlaceholderText(/you@example.com/i), 'a@b.co');
    await user.type(screen.getByPlaceholderText(/••••••••/i), 'password123');
    await user.click(screen.getByRole('button', { name: /sign in/i }));
    expect(await screen.findByText(/at most 64 characters/)).toBeInTheDocument();
  });

  it('Verify email shows the message instead of crashing', async () => {
    (authApi.verifyEmail as jest.Mock).mockImplementation(() => Promise.reject(make422()));
    renderWithRouter(<VerifyEmail />, { initialEntries: ['/verify-email?token=abc'] });
    expect(await screen.findByText(/at most 64 characters/)).toBeInTheDocument();
  });
});
