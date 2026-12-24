import { render, screen, waitFor, within, fireEvent } from '@testing-library/react';
import Team from '@/pages/Team';
import { teamsApi } from '@/api/teams';
import { renderWithProviders } from '@/test-utils';
import '@testing-library/jest-dom';

jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock('@/contexts/AuthContext', () => ({
  useAuth: () => ({ user: { id: 'u-ed', email: 'editor@example.com' } }),
}));
jest.mock('@/api/teams', () => ({
  TEAM_KEYS: { me: ['team', 'me'], invites: ['team', 'invites'], myInvites: ['team', 'invites', 'mine'] },
  teamsApi: {
    getMyTeam: jest.fn(),
    listInvites: jest.fn(),
    listMyInvites: jest.fn(),
    removeMember: jest.fn(),
    acceptInvite: jest.fn(),
    declineInvite: jest.fn(),
  },
}));

const api = teamsApi as jest.Mocked<typeof teamsApi>;

const MEMBER_TEAM = {
  team: {
    team_id: 't1',
    name: 'Acme Team',
    my_role: 'editor',
    members: [
      { user_id: 'u-owner', email: 'owner@example.com', full_name: 'Owner', role: 'owner' },
      { user_id: 'u-ed', email: 'editor@example.com', full_name: 'Ed', role: 'editor' },
    ],
  },
};
const MINE = {
  id: 'tinv-9',
  team_name: 'Globex',
  role: 'viewer' as const,
  invited_by: 'Hank',
  expires_at: '2026-12-30T10:00:00Z',
};

function renderTeam() {
  const { wrapper } = renderWithProviders();
  return render(<Team />, { wrapper });
}

beforeEach(() => {
  jest.clearAllMocks();
  api.getMyTeam.mockResolvedValue(MEMBER_TEAM as never);
  api.listInvites.mockResolvedValue({ invites: [] });
  api.listMyInvites.mockResolvedValue({ invites: [] });
  api.removeMember.mockResolvedValue(undefined);
});

describe('Leave uses the styled dialog (issue-050)', () => {
  it('opens an in-page dialog, never window.confirm, and leaves on confirm', async () => {
    const nativeConfirm = jest.spyOn(window, 'confirm').mockReturnValue(true);
    renderTeam();
    fireEvent.click(await screen.findByRole('button', { name: /leave/i }));
    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent(/leave acme team/i);
    expect(nativeConfirm).not.toHaveBeenCalled();
    expect(api.removeMember).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Leave team' }));
    await waitFor(() => expect(api.removeMember).toHaveBeenCalledWith('u-ed'));
    nativeConfirm.mockRestore();
  });

  it('cancel keeps you on the team', async () => {
    renderTeam();
    fireEvent.click(await screen.findByRole('button', { name: /leave/i }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(api.removeMember).not.toHaveBeenCalled();
  });
});

describe('Accept copy for a user with no team (issue-050)', () => {
  it('says join, not switch teams', async () => {
    api.getMyTeam.mockResolvedValue({ team: null } as never);
    api.listMyInvites.mockResolvedValue({ invites: [MINE] });
    renderTeam();
    const section = await screen.findByRole('region', { name: 'Your invitations' });
    fireEvent.click(within(section).getByRole('button', { name: 'Accept invite to Globex' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByRole('button', { name: 'Accept and join' })).toBeInTheDocument();
    expect(within(dialog).queryByRole('button', { name: /switch teams/i })).not.toBeInTheDocument();
  });

  it('still says switch teams for someone who is on a team', async () => {
    api.listMyInvites.mockResolvedValue({ invites: [MINE] });
    renderTeam();
    const section = await screen.findByRole('region', { name: 'Your invitations' });
    fireEvent.click(within(section).getByRole('button', { name: 'Accept invite to Globex' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByRole('button', { name: 'Accept and switch teams' })).toBeInTheDocument();
  });
});
