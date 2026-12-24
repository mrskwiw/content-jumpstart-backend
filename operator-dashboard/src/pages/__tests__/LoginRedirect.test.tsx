import { describe, it, expect, beforeEach, jest } from '@jest/globals';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithRouter } from '@/__tests__/setup/test-utils';
import Login from '../Login';

const authState = {
  login: jest.fn() as jest.MockedFunction<
    (credentials: { email: string; password: string }) => Promise<void>
  >,
  isAuthenticated: false,
  isLoading: false,
};

let navigateMock: jest.Mock;

jest.mock('@/contexts/AuthContext', () => ({
  useAuth: () => authState,
}));

jest.mock('react-router-dom', () => {
  const actual = jest.requireActual<typeof import('react-router-dom')>('react-router-dom');
  return { ...actual, useNavigate: () => navigateMock };
});

async function signIn(next: string) {
  authState.login.mockResolvedValue(undefined);
  renderWithRouter(<Login />, { initialEntries: [`/login?next=${encodeURIComponent(next)}`] });
  await userEvent.type(screen.getByPlaceholderText(/you@example.com/i), 'a@b.co');
  await userEvent.type(screen.getByPlaceholderText(/••••••••/i), 'pw');
  await userEvent.click(screen.getByRole('button', { name: /^sign in$/i }));
}

describe('Login post-login redirect (issue-014)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    authState.login.mockReset();
    authState.isAuthenticated = false;
    authState.isLoading = false;
    navigateMock = jest.fn();
  });

  it('lands on the deep link after login', async () => {
    await signIn('/dashboard/clients');
    await waitFor(() =>
      expect(navigateMock).toHaveBeenCalledWith('/dashboard/clients', { replace: true })
    );
  });

  it('ignores an off-site next and lands on /dashboard', async () => {
    await signIn('https://evil.example');
    await waitFor(() =>
      expect(navigateMock).toHaveBeenCalledWith('/dashboard', { replace: true })
    );
  });
});
