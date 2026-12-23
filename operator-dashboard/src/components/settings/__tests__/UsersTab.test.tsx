/**
 * UsersTab: Add User sends the server's schema and shows server errors (Bug #312);
 * own-row Deactivate / Remove Admin are not offered (Bug #317).
 */
import { describe, it, expect, jest, beforeEach } from '@jest/globals';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders as render } from '@/__tests__/setup/test-utils';
import UsersTab from '../UsersTab';
import { usersApi } from '@/api/users';

jest.mock('@/contexts/AuthContext', () => ({
  useAuth: () => ({ user: { id: 'me' } }),
  AuthProvider: ({ children }: { children: unknown }) => children,
}));

jest.mock('@/api/users', () => ({
  usersApi: {
    list: jest.fn(),
    getStats: jest.fn(),
    create: jest.fn(),
    activate: jest.fn(),
    deactivate: jest.fn(),
    promote: jest.fn(),
    demote: jest.fn(),
    resetPassword: jest.fn(),
  },
}));

const mocked = usersApi as jest.Mocked<typeof usersApi>;
const me = { id: 'me', email: 'me@x.com', fullName: 'Me', isActive: true, isSuperuser: true, createdAt: '', updatedAt: null };
const other = { id: 'u2', email: 'o@x.com', fullName: 'Other', isActive: true, isSuperuser: true, createdAt: '', updatedAt: null };

async function fillAndSubmit(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole('button', { name: /add user/i }));
  await user.type(screen.getByPlaceholderText('user@example.com'), 'new@x.com');
  await user.type(screen.getByPlaceholderText('John Doe'), 'New Person');
  await user.type(screen.getByPlaceholderText(/min 8 chars/i), 'Passw0rdX');  // pragma: allowlist secret
  await user.click(screen.getByRole('button', { name: /create user/i }));
}

describe('UsersTab', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mocked.list.mockResolvedValue([me, other]);
    mocked.getStats.mockResolvedValue({ total: 2, active: 2, inactive: 0, admins: 2 });
  });

  it('creates a user and closes the dialog', async () => {
    mocked.create.mockResolvedValue({ ...other, id: 'u3', email: 'new@x.com' });
    const user = userEvent.setup();
    render(<UsersTab />);
    await fillAndSubmit(user);
    await waitFor(() =>
      expect(mocked.create).toHaveBeenCalledWith({
        email: 'new@x.com',
        fullName: 'New Person',
        password: 'Passw0rdX',  // pragma: allowlist secret
        isSuperuser: false,
      })
    );
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  });

  it('keeps the dialog open and shows the server error on a duplicate email', async () => {
    mocked.create.mockRejectedValue({
      response: { status: 400, data: { detail: 'Email already registered' } },
    });
    const user = userEvent.setup();
    render(<UsersTab />);
    await fillAndSubmit(user);
    expect(await screen.findByRole('alert')).toHaveTextContent('Email already registered');
    expect(screen.getByRole('dialog')).toBeInTheDocument();
  });

  it('does not offer Deactivate or Remove Admin on your own row', async () => {
    const user = userEvent.setup();
    render(<UsersTab />);
    const menus = await screen.findAllByRole('button', { name: /user actions menu/i });
    await user.click(menus[0]); // first row = me
    expect(screen.queryByText('Deactivate')).not.toBeInTheDocument();
    expect(screen.queryByText('Remove Admin')).not.toBeInTheDocument();
    expect(screen.getByText('Reset Password')).toBeInTheDocument();
    await user.click(menus[1]); // someone else: both offered
    expect(screen.getByText('Deactivate')).toBeInTheDocument();
    expect(screen.getByText('Remove Admin')).toBeInTheDocument();
  });
});
