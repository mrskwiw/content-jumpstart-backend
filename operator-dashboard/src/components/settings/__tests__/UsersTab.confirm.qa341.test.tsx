/** QA #341: Make Admin / Deactivate ask first, toast the outcome, send one request. */
import { describe, it, expect, jest, beforeEach } from '@jest/globals';
import { screen, waitFor, fireEvent, within } from '@testing-library/react';
import { toast } from 'sonner';
import { renderWithProviders as render } from '@/__tests__/setup/test-utils';
import UsersTab from '../UsersTab';
import { usersApi } from '@/api/users';

jest.mock('sonner', () => ({ toast: Object.assign(jest.fn(), { success: jest.fn(), error: jest.fn() }) }));
jest.mock('@/contexts/AuthContext', () => ({
  useAuth: () => ({ user: { id: 'me' } }),
  AuthProvider: ({ children }: { children: unknown }) => children,
}));
jest.mock('@/api/users', () => ({
  usersApi: {
    list: jest.fn(), getStats: jest.fn(), create: jest.fn(), activate: jest.fn(),
    deactivate: jest.fn(), promote: jest.fn(), demote: jest.fn(), resetPassword: jest.fn(),
  },
}));

const api = usersApi as jest.Mocked<typeof usersApi>;
const me = { id: 'me', email: 'me@x.com', fullName: 'Me', isActive: true, isSuperuser: true, createdAt: '', updatedAt: null };
const other = { id: 'u2', email: 'o@x.com', fullName: 'Other', isActive: true, isSuperuser: false, createdAt: '', updatedAt: null };

async function pick(label: RegExp) {
  render(<UsersTab />);
  const menus = await screen.findAllByRole('button', { name: /user actions menu/i });
  fireEvent.click(menus[1]);
  fireEvent.click(screen.getByText(label));
}
const confirmButton = async (name: RegExp) => within(await screen.findByRole('dialog')).getByRole('button', { name });

describe('UsersTab confirms (#341)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    api.list.mockResolvedValue([me, other] as never);
    api.getStats.mockResolvedValue({ total: 2, active: 2, inactive: 0, admins: 1 });
  });

  it('Make Admin asks first, sends one request on a double-click, and toasts success', async () => {
    api.promote.mockImplementation(() => new Promise((r) => setTimeout(() => r({ ...other, isSuperuser: true } as never), 50)));
    await pick(/make admin/i);
    expect(api.promote).not.toHaveBeenCalled();
    const btn = await confirmButton(/^make admin$/i);
    fireEvent.click(btn);
    fireEvent.click(btn);
    await waitFor(() => expect(api.promote).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith(expect.stringMatching(/admin/i)));
  });

  it('Cancel sends nothing', async () => {
    await pick(/make admin/i);
    fireEvent.click(await confirmButton(/cancel/i));
    expect(api.promote).not.toHaveBeenCalled();
  });

  it('Deactivate asks first and toasts success', async () => {
    api.deactivate.mockResolvedValue({ ...other, isActive: false } as never);
    await pick(/^deactivate$/i);
    expect(api.deactivate).not.toHaveBeenCalled();
    fireEvent.click(await confirmButton(/^deactivate$/i));
    await waitFor(() => expect(api.deactivate).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith(expect.stringMatching(/deactivated/i)));
  });

  it('a 500 on Deactivate toasts an error and the app stays usable', async () => {
    api.deactivate.mockRejectedValue({ response: { status: 500, data: {} } });
    await pick(/^deactivate$/i);
    fireEvent.click(await confirmButton(/^deactivate$/i));
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
    expect(String(jest.mocked(toast.error).mock.calls[0][0])).toMatch(/deactivate/i);
  });
});
