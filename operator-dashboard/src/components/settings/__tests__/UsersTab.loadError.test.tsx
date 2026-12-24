/** Bug #341: a failed user-list load shows an error with Retry, never "No users found". */
import { describe, it, expect, jest, beforeEach } from '@jest/globals';
import { screen, fireEvent } from '@testing-library/react';
import { renderWithProviders as render } from '@/__tests__/setup/test-utils';
import { serverError, rateLimited } from '@/__tests__/setup/httpErrors';
import UsersTab from '../UsersTab';
import { usersApi } from '@/api/users';

jest.mock('@/contexts/AuthContext', () => ({
  useAuth: () => ({ user: { id: 'me' } }),
  AuthProvider: ({ children }: { children: unknown }) => children,
}));
jest.mock('@/api/users', () => ({
  usersApi: { list: jest.fn(), getStats: jest.fn(), create: jest.fn(), activate: jest.fn(), deactivate: jest.fn(), promote: jest.fn(), demote: jest.fn(), resetPassword: jest.fn() },
}));

const mocked = usersApi as jest.Mocked<typeof usersApi>;
const me = { id: 'me', email: 'me@x.com', fullName: 'Me', isActive: true, isSuperuser: true, createdAt: '', updatedAt: null };

describe('UsersTab load failure (#341)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mocked.getStats.mockResolvedValue({ total: 1, active: 1, inactive: 0, admins: 1 });
  });

  it('500: error + Retry, no "No users found" / "0 of 0"; Retry reloads', async () => {
    mocked.list.mockRejectedValueOnce(serverError()).mockResolvedValue([me]);
    render(<UsersTab />);
    expect(await screen.findByText(/couldn't load users/i)).toBeInTheDocument();
    expect(screen.queryByText(/No users found/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Showing 0 of 0/i)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /retry/i }));
    expect(await screen.findByText('me@x.com')).toBeInTheDocument();
  });

  it('429 with Retry-After: 30 says when to retry', async () => {
    mocked.list.mockRejectedValue(rateLimited(30));
    render(<UsersTab />);
    expect(await screen.findByText(/try again in 30 seconds/i)).toBeInTheDocument();
    expect(screen.queryByText(/No users found/i)).not.toBeInTheDocument();
  });
});
