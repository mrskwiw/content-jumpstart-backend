/** QA #341: Create team sends one request and reports failure once. */
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import Team from '@/pages/Team';
import { teamsApi } from '@/api/teams';
import { toast } from 'sonner';
import { renderWithProviders } from '@/test-utils';
import { serverError } from '@/__tests__/setup/httpErrors';

jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock('@/contexts/AuthContext', () => ({ useAuth: () => ({ user: { id: 'u1', email: 'a@b.co' } }) }));
jest.mock('@/api/teams', () => ({
  TEAM_KEYS: { me: ['team', 'me'], invites: ['team', 'invites'], myInvites: ['team', 'invites', 'mine'] },
  teamsApi: { getMyTeam: jest.fn(), createTeam: jest.fn(), listMyInvites: jest.fn(), listInvites: jest.fn() },
}));
const api = teamsApi as jest.Mocked<typeof teamsApi>;

function renderTeam() {
  const { wrapper } = renderWithProviders();
  render(<Team />, { wrapper });
}

describe('Create team (#341)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    api.getMyTeam.mockResolvedValue({ team: null });
    api.listMyInvites.mockResolvedValue({ invites: [] } as never);
  });

  it('double-click sends one create request', async () => {
    api.createTeam.mockImplementation(() => new Promise((r) => setTimeout(() => r({} as never), 50)));
    renderTeam();
    fireEvent.change(await screen.findByLabelText('Team name'), { target: { value: 'Acme' } });
    const btn = screen.getByRole('button', { name: 'Create team' });
    fireEvent.click(btn);
    fireEvent.click(btn);
    await waitFor(() => expect(api.createTeam).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(toast.success).toHaveBeenCalledTimes(1)); // settle before the next test
  });

  it('a 409 toasts a friendly message, not the server text, and Create is usable again', async () => {
    api.createTeam.mockRejectedValue({ response: { status: 409, data: { detail: 'a team was just created for this account' } } });
    renderTeam();
    fireEvent.change(await screen.findByLabelText('Team name'), { target: { value: 'Acme' } });
    fireEvent.click(screen.getByRole('button', { name: 'Create team' }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
    expect(toast.success).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Create team' })).toBeEnabled());
  });

  it('a 500 never shows raw server text', async () => {
    api.createTeam.mockRejectedValue({ ...serverError(), response: { status: 500, data: { detail: 'IntegrityError: UNIQUE constraint failed' } } });
    renderTeam();
    fireEvent.change(await screen.findByLabelText('Team name'), { target: { value: 'Acme' } });
    fireEvent.click(screen.getByRole('button', { name: 'Create team' }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
    expect(String(jest.mocked(toast.error).mock.calls[0][0])).not.toMatch(/IntegrityError|UNIQUE/);
  });
});
