import { render, screen, waitFor, within, fireEvent } from '@testing-library/react';
import Team from '@/pages/Team';
import { teamsApi } from '@/api/teams';
import { toast } from 'sonner';
import { renderWithProviders } from '@/test-utils';
import '@testing-library/jest-dom';

jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

jest.mock('@/contexts/AuthContext', () => ({
  useAuth: () => ({ user: { id: 'u-owner', email: 'owner@example.com' } }),
}));

const OWNER_TEAM = {
  team: {
    team_id: 't1',
    name: 'Acme Team',
    my_role: 'owner',
    members: [
      { user_id: 'u-owner', email: 'owner@example.com', full_name: 'Owner', role: 'owner' },
      { user_id: 'u-ed', email: 'editor@example.com', full_name: 'Ed', role: 'editor' },
    ],
  },
};

jest.mock('@/api/teams', () => ({
  TEAM_KEYS: {
    me: ['team', 'me'],
    invites: ['team', 'invites'],
    myInvites: ['team', 'invites', 'mine'],
  },
  teamsApi: {
    getMyTeam: jest.fn(),
    inviteMember: jest.fn(),
    listInvites: jest.fn(),
    revokeInvite: jest.fn(),
    listMyInvites: jest.fn(),
    acceptInvite: jest.fn(),
    declineInvite: jest.fn(),
  },
}));

const api = teamsApi as jest.Mocked<typeof teamsApi>;

const PENDING = {
  id: 'tinv-1',
  email: 'new@example.com',
  role: 'editor' as const,
  status: 'pending',
  invited_by: 'Owner',
  created_at: '2026-12-23T10:00:00Z',
  expires_at: '2026-12-30T10:00:00Z',
};

const MINE = {
  id: 'tinv-9',
  team_name: 'Globex',
  role: 'viewer' as const,
  invited_by: 'Hank',
  expires_at: '2026-12-30T10:00:00Z',
};

/** Render the Team page inside the shared providers. */
function renderTeam() {
  const { wrapper, client } = renderWithProviders();
  return { ...render(<Team />, { wrapper }), client };
}

beforeEach(() => {
  jest.clearAllMocks();
  api.getMyTeam.mockResolvedValue(OWNER_TEAM as never);
  api.listInvites.mockResolvedValue({ invites: [] });
  api.listMyInvites.mockResolvedValue({ invites: [] });
});

describe('Team page', () => {
  it('renders the team + members with owner management controls', async () => {
    renderTeam();
    await waitFor(() => expect(screen.getByText('Acme Team')).toBeInTheDocument());
    expect(screen.getByText('editor@example.com')).toBeInTheDocument();
    // An owner sees the invite control and the delete-team danger zone.
    expect(screen.getByLabelText('Email address to invite')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Delete team' })).toBeInTheDocument();
  });

  it('offers to create a team when the user is solo', async () => {
    api.getMyTeam.mockResolvedValueOnce({ team: null });
    renderTeam();
    await waitFor(() => expect(screen.getByText(/not on a team yet/i)).toBeInTheDocument());
    expect(screen.getByPlaceholderText('Team name')).toBeInTheDocument();
  });
});

describe('Pending invites (manager)', () => {
  it('sends an invite, toasts "Invite sent to <email>" and refreshes the list', async () => {
    api.inviteMember.mockResolvedValue({ status: 'invited', invite: PENDING });
    renderTeam();
    const input = await screen.findByLabelText('Email address to invite');
    fireEvent.change(input, { target: { value: 'new@example.com' } });
    api.listInvites.mockResolvedValue({ invites: [PENDING] });
    fireEvent.click(screen.getByRole('button', { name: 'Invite' }));

    await waitFor(() =>
      expect(api.inviteMember).toHaveBeenCalledWith('new@example.com', 'viewer')
    );
    await waitFor(() =>
      expect(toast.success).toHaveBeenCalledWith('Invite sent to new@example.com')
    );
    const table = await screen.findByRole('table', { name: 'Pending invites' });
    expect(within(table).getByText('new@example.com')).toBeInTheDocument();
    // nothing suggests the person was added immediately
    expect(screen.queryByText(/now appear in the list/i)).not.toBeInTheDocument();
  });

  it('lists pending invites and revokes one', async () => {
    api.listInvites.mockResolvedValue({ invites: [PENDING] });
    api.revokeInvite.mockResolvedValue(undefined);
    renderTeam();
    const table = await screen.findByRole('table', { name: 'Pending invites' });
    expect(within(table).getByText('new@example.com')).toBeInTheDocument();
    expect(within(table).getByText('editor')).toBeInTheDocument();

    api.listInvites.mockResolvedValue({ invites: [] });
    fireEvent.click(within(table).getByRole('button', { name: 'Revoke invite to new@example.com' }));
    await waitFor(() => expect(api.revokeInvite).toHaveBeenCalledWith('tinv-1'));
    await waitFor(() =>
      expect(screen.queryByRole('table', { name: 'Pending invites' })).not.toBeInTheDocument()
    );
  });

  it('shows the server message when an invite fails', async () => {
    api.inviteMember.mockRejectedValue({
      response: { status: 409, data: { detail: 'This team already has 50 pending invites' } },
    });
    renderTeam();
    const input = await screen.findByLabelText('Email address to invite');
    fireEvent.change(input, { target: { value: 'x@example.com' } });
    fireEvent.click(screen.getByRole('button', { name: 'Invite' }));
    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith('This team already has 50 pending invites')
    );
  });

  it('does not fetch pending invites for a non-manager', async () => {
    api.getMyTeam.mockResolvedValue({
      team: { ...OWNER_TEAM.team, my_role: 'viewer' },
    } as never);
    renderTeam();
    await screen.findByText('Acme Team');
    expect(api.listInvites).not.toHaveBeenCalled();
  });
});

describe('Your invitations', () => {
  it('accepts after confirming, with the leave/join/privacy wording', async () => {
    api.listMyInvites.mockResolvedValue({ invites: [MINE] });
    api.acceptInvite.mockResolvedValue({ status: 'success', team_id: 't2', role: 'viewer' });
    renderTeam();
    const section = await screen.findByRole('region', { name: 'Your invitations' });
    expect(within(section).getByText('Globex')).toBeInTheDocument();
    fireEvent.click(within(section).getByRole('button', { name: 'Accept invite to Globex' }));

    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent(
      "You'll leave Acme Team and join Globex as viewer. Your existing private work stays private."
    );
    expect(api.acceptInvite).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Accept and switch teams' }));
    await waitFor(() => expect(api.acceptInvite).toHaveBeenCalledWith('tinv-9', 'viewer', 't1', false));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(toast.success).toHaveBeenCalledWith('You joined Globex');
  });

  it('cancelling the confirm does not accept', async () => {
    api.listMyInvites.mockResolvedValue({ invites: [MINE] });
    renderTeam();
    const section = await screen.findByRole('region', { name: 'Your invitations' });
    fireEvent.click(within(section).getByRole('button', { name: 'Accept invite to Globex' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(api.acceptInvite).not.toHaveBeenCalled();
  });

  it('shows a 409 message inline', async () => {
    api.listMyInvites.mockResolvedValue({ invites: [MINE] });
    api.acceptInvite.mockRejectedValue({
      response: {
        status: 409,
        data: { detail: 'Transfer ownership of your current team first' },
      },
    });
    renderTeam();
    const section = await screen.findByRole('region', { name: 'Your invitations' });
    fireEvent.click(within(section).getByRole('button', { name: 'Accept invite to Globex' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Accept and switch teams' }));
    const alert = await within(dialog).findByRole('alert');
    expect(alert).toHaveTextContent('Transfer ownership of your current team first');
  });

  it('uses join-only wording for a solo user and still lists invitations', async () => {
    api.getMyTeam.mockResolvedValue({ team: null });
    api.listMyInvites.mockResolvedValue({ invites: [MINE] });
    renderTeam();
    const section = await screen.findByRole('region', { name: 'Your invitations' });
    fireEvent.click(within(section).getByRole('button', { name: 'Accept invite to Globex' }));
    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent(
      "You'll join Globex as viewer. Your existing private work stays private."
    );
  });

  it('declines', async () => {
    api.listMyInvites.mockResolvedValue({ invites: [MINE] });
    api.declineInvite.mockResolvedValue(undefined);
    renderTeam();
    const section = await screen.findByRole('region', { name: 'Your invitations' });
    api.listMyInvites.mockResolvedValue({ invites: [] });
    fireEvent.click(within(section).getByRole('button', { name: 'Decline invite to Globex' }));
    await waitFor(() => expect(api.declineInvite).toHaveBeenCalledWith('tinv-9'));
    await waitFor(() =>
      expect(screen.queryByRole('region', { name: 'Your invitations' })).not.toBeInTheDocument()
    );
  });
});

describe('review round 3', () => {
  it('warns a sole owner that their current team will be deleted', async () => {
    api.getMyTeam.mockResolvedValue({
      team: { ...OWNER_TEAM.team, members: [OWNER_TEAM.team.members[0]] },
    } as never);
    api.listMyInvites.mockResolvedValue({ invites: [MINE] });
    renderTeam();
    const section = await screen.findByRole('region', { name: 'Your invitations' });
    fireEvent.click(within(section).getByRole('button', { name: 'Accept invite to Globex' }));
    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent(
      "You'll leave Acme Team and join Globex as viewer. Your existing private work stays private."
    );
    expect(dialog).toHaveTextContent(
      "You're the only member of Acme Team, so it will be deleted and its pending invites cancelled."
    );
  });

  it('does not add the delete warning when the team has other members', async () => {
    api.listMyInvites.mockResolvedValue({ invites: [MINE] });
    renderTeam();
    const section = await screen.findByRole('region', { name: 'Your invitations' });
    fireEvent.click(within(section).getByRole('button', { name: 'Accept invite to Globex' }));
    const dialog = await screen.findByRole('dialog');
    expect(dialog).not.toHaveTextContent(/will be deleted/);
  });

  it('drops membership-scoped caches after switching teams', async () => {
    api.listMyInvites.mockResolvedValue({ invites: [MINE] });
    api.acceptInvite.mockResolvedValue({ status: 'success', team_id: 't2', role: 'viewer' });
    const { client } = renderTeam();
    client.setQueryData(['projects', 'list'], [{ id: 'old-team-project' }]);
    client.setQueryData(['clients'], [{ id: 'old-team-client' }]);
    const section = await screen.findByRole('region', { name: 'Your invitations' });
    fireEvent.click(within(section).getByRole('button', { name: 'Accept invite to Globex' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Accept and switch teams' }));
    await waitFor(() => expect(api.acceptInvite).toHaveBeenCalled());
    await waitFor(() => expect(client.getQueryData(['projects', 'list'])).toBeUndefined());
    expect(client.getQueryData(['clients'])).toBeUndefined();
  });

  it('shows an error with Retry when pending invites fail to load', async () => {
    // a 4xx is not retried, so the failure shows at once (5xx would retry first)
    api.listInvites.mockRejectedValue({ response: { status: 403 } });
    renderTeam();
    const alert = await screen.findByText("Couldn't load pending invites.");
    expect(alert).toBeInTheDocument();
    api.listInvites.mockResolvedValue({ invites: [PENDING] });
    fireEvent.click(screen.getByRole('button', { name: 'Retry loading pending invites' }));
    expect(await screen.findByRole('table', { name: 'Pending invites' })).toBeInTheDocument();
  });
});

describe('review round 4', () => {
  it('after a role change the dialog asks for review before accepting the new terms', async () => {
    api.listMyInvites.mockResolvedValue({ invites: [{ ...MINE, role: 'admin' }] });
    api.acceptInvite.mockRejectedValueOnce({
      response: { status: 409, data: { detail: 'This invitation changed: the role is now viewer.' } },
    });
    renderTeam();
    const section = await screen.findByRole('region', { name: 'Your invitations' });
    fireEvent.click(within(section).getByRole('button', { name: 'Accept invite to Globex' }));
    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent('as admin');
    api.listMyInvites.mockResolvedValue({ invites: [MINE] }); // now viewer
    fireEvent.click(within(dialog).getByRole('button', { name: 'Accept and switch teams' }));
    await within(dialog).findByText('This invitation changed: the role is now viewer.', {
      selector: '[role="status"]',
    });
    // the confirmation stays bound to what the user saw: Accept is off until they review
    expect(within(dialog).getByRole('button', { name: 'Accept and switch teams' })).toBeDisabled();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Review updated invitation' }));
    expect(dialog).toHaveTextContent('as viewer');
    api.acceptInvite.mockResolvedValue({ status: 'success', team_id: 't2', role: 'viewer' });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Accept and switch teams' }));
    await waitFor(() =>
      expect(api.acceptInvite).toHaveBeenLastCalledWith('tinv-9', 'viewer', 't1', false)
    );
  });

  it('a withdrawn invite cannot be accepted from an open dialog', async () => {
    api.listMyInvites.mockResolvedValue({ invites: [MINE] });
    api.acceptInvite.mockRejectedValueOnce({
      response: { status: 404, data: { detail: 'Invite not found' } },
    });
    renderTeam();
    const section = await screen.findByRole('region', { name: 'Your invitations' });
    fireEvent.click(within(section).getByRole('button', { name: 'Accept invite to Globex' }));
    const dialog = await screen.findByRole('dialog');
    api.listMyInvites.mockResolvedValue({ invites: [] }); // revoked elsewhere
    fireEvent.click(within(dialog).getByRole('button', { name: 'Accept and switch teams' }));
    await within(dialog).findByText('This invitation is no longer available.');
    expect(within(dialog).getByRole('button', { name: 'Accept and switch teams' })).toBeDisabled();
  });

  it('an ambiguous accept failure resets membership-scoped caches', async () => {
    api.listMyInvites.mockResolvedValue({ invites: [MINE] });
    api.acceptInvite.mockRejectedValue({ code: 'ERR_NETWORK' });
    const { client } = renderTeam();
    client.setQueryData(['clients'], [{ id: 'old-team-client' }]);
    const section = await screen.findByRole('region', { name: 'Your invitations' });
    fireEvent.click(within(section).getByRole('button', { name: 'Accept invite to Globex' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Accept and switch teams' }));
    await waitFor(() => expect(client.getQueryData(['clients'])).toBeUndefined());
  });

  it('hides cached invite rows when the refresh is refused (403)', async () => {
    api.listInvites.mockResolvedValue({ invites: [PENDING] });
    const { client } = renderTeam();
    await screen.findByRole('table', { name: 'Pending invites' });
    api.listInvites.mockRejectedValue({ response: { status: 403 } });
    await client.refetchQueries({ queryKey: ['team', 'invites'], exact: true });
    await waitFor(() =>
      expect(screen.queryByRole('table', { name: 'Pending invites' })).not.toBeInTheDocument()
    );
  });

  it('re-fetches the team after an accept fails (the switch may have committed)', async () => {
    api.listMyInvites.mockResolvedValue({ invites: [MINE] });
    api.acceptInvite.mockRejectedValue({ code: 'ERR_NETWORK' });
    renderTeam();
    const section = await screen.findByRole('region', { name: 'Your invitations' });
    const callsBefore = api.getMyTeam.mock.calls.length;
    fireEvent.click(within(section).getByRole('button', { name: 'Accept invite to Globex' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Accept and switch teams' }));
    await within(dialog).findByRole('alert');
    await waitFor(() => expect(api.getMyTeam.mock.calls.length).toBeGreaterThan(callsBefore));
  });

  it('keeps known invites (and Revoke) visible when a refresh fails transiently', async () => {
    api.listInvites.mockResolvedValue({ invites: [PENDING] });
    const { client } = renderTeam();
    await screen.findByRole('table', { name: 'Pending invites' });
    api.listInvites.mockRejectedValue({ response: { status: 429 } });
    await client.refetchQueries({ queryKey: ['team', 'invites'], exact: true });
    expect(await screen.findByText("Couldn't load pending invites.")).toBeInTheDocument();
    const table = screen.getByRole('table', { name: 'Pending invites' });
    expect(within(table).getByRole('button', { name: 'Revoke invite to new@example.com' })).toBeInTheDocument();
  });
});

describe('fix round 1', () => {
  /** Open the accept dialog for the Globex invite and return it. */
  async function openAccept() {
    const section = await screen.findByRole('region', { name: 'Your invitations' });
    fireEvent.click(within(section).getByRole('button', { name: 'Accept invite to Globex' }));
    return screen.findByRole('dialog');
  }

  it('M1: accept sends the team the user is on now', async () => {
    api.listMyInvites.mockResolvedValue({ invites: [MINE] });
    api.acceptInvite.mockResolvedValue({ status: 'success', team_id: 't2', role: 'viewer' });
    renderTeam();
    const dialog = await openAccept();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Accept and switch teams' }));
    await waitFor(() => expect(api.acceptInvite).toHaveBeenCalledWith('tinv-9', 'viewer', 't1', false));
  });

  it('a sole owner confirms the disband it was warned about', async () => {
    api.getMyTeam.mockResolvedValue({
      team: { ...OWNER_TEAM.team, members: [OWNER_TEAM.team.members[0]] },
    } as never);
    api.listMyInvites.mockResolvedValue({ invites: [MINE] });
    api.acceptInvite.mockResolvedValue({ status: 'success', team_id: 't2', role: 'viewer' });
    renderTeam();
    const dialog = await openAccept();
    expect(dialog).toHaveTextContent(/it will be deleted/);
    fireEvent.click(within(dialog).getByRole('button', { name: 'Accept and switch teams' }));
    await waitFor(() =>
      expect(api.acceptInvite).toHaveBeenCalledWith('tinv-9', 'viewer', 't1', true)
    );
  });

  it('M1: a solo user sends null as the expected team', async () => {
    api.getMyTeam.mockResolvedValue({ team: null });
    api.listMyInvites.mockResolvedValue({ invites: [MINE] });
    api.acceptInvite.mockResolvedValue({ status: 'success', team_id: 't2', role: 'viewer' });
    renderTeam();
    const dialog = await openAccept();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Accept and switch teams' }));
    await waitFor(() => expect(api.acceptInvite).toHaveBeenCalledWith('tinv-9', 'viewer', null, false));
  });

  it('M2: an ambiguous accept failure is also toasted', async () => {
    api.listMyInvites.mockResolvedValue({ invites: [MINE] });
    api.acceptInvite.mockRejectedValue({
      response: { status: 503, data: { detail: 'Service unavailable' } },
    });
    renderTeam();
    const dialog = await openAccept();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Accept and switch teams' }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Service unavailable'));
  });

  it('M2: a definite refusal is shown inline only', async () => {
    api.listMyInvites.mockResolvedValue({ invites: [MINE] });
    api.acceptInvite.mockRejectedValue({
      response: { status: 409, data: { detail: 'Transfer ownership of your current team first' } },
    });
    renderTeam();
    const dialog = await openAccept();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Accept and switch teams' }));
    await within(dialog).findByRole('alert');
    expect(toast.error).not.toHaveBeenCalled();
  });

  it('M3: rows refused with a 403 stay hidden through a failed retry until a fresh load', async () => {
    api.listInvites.mockResolvedValue({ invites: [PENDING] });
    const { client } = renderTeam();
    await screen.findByRole('table', { name: 'Pending invites' });
    api.listInvites.mockRejectedValue({ response: { status: 403 } });
    await client.refetchQueries({ queryKey: ['team', 'invites'], exact: true });
    await waitFor(() =>
      expect(screen.queryByRole('table', { name: 'Pending invites' })).not.toBeInTheDocument()
    );
    // a retry that fails differently must not bring the cached rows back
    api.listInvites.mockRejectedValue({ response: { status: 429 } });
    await client.refetchQueries({ queryKey: ['team', 'invites'], exact: true });
    await screen.findByText("Couldn't load pending invites.");
    expect(screen.queryByRole('table', { name: 'Pending invites' })).not.toBeInTheDocument();
    // a successful load after the refusal shows rows again
    api.listInvites.mockResolvedValue({ invites: [PENDING] });
    fireEvent.click(screen.getByRole('button', { name: 'Retry loading pending invites' }));
    expect(await screen.findByRole('table', { name: 'Pending invites' })).toBeInTheDocument();
  });

  it("M5: a member who doesn't own the team is told they lose access to its work", async () => {
    api.getMyTeam.mockResolvedValue({
      team: { ...OWNER_TEAM.team, my_role: 'editor' },
    } as never);
    api.listMyInvites.mockResolvedValue({ invites: [MINE] });
    renderTeam();
    const dialog = await openAccept();
    expect(dialog).toHaveTextContent("You'll lose access to Acme Team's clients and projects.");
  });

  it('M5: the owner is not told that', async () => {
    api.listMyInvites.mockResolvedValue({ invites: [MINE] });
    renderTeam();
    const dialog = await openAccept();
    expect(dialog).not.toHaveTextContent(/lose access/);
  });

  it('M8: expiry shows a time and a zone, in both lists', async () => {
    api.listInvites.mockResolvedValue({ invites: [PENDING] });
    api.listMyInvites.mockResolvedValue({ invites: [MINE] });
    renderTeam();
    const table = await screen.findByRole('table', { name: 'Pending invites' });
    const zoned = /\d{1,2}:\d{2}.*([A-Z]{2,}|GMT[+-]\d)/;
    expect(within(table).getByText(zoned)).toBeInTheDocument();
    const section = await screen.findByRole('region', { name: 'Your invitations' });
    expect(within(section).getByText(zoned)).toBeInTheDocument();
  });

  it('M10: a failed load of your invitations shows an alert with Retry', async () => {
    api.listMyInvites.mockRejectedValue({ response: { status: 403 } });
    renderTeam();
    expect(await screen.findByText("Couldn't load your invitations.")).toBeInTheDocument();
    api.listMyInvites.mockResolvedValue({ invites: [MINE] });
    fireEvent.click(screen.getByRole('button', { name: 'Retry loading your invitations' }));
    const section = await screen.findByRole('region', { name: 'Your invitations' });
    expect(within(section).getByText('Globex')).toBeInTheDocument();
  });
});

describe('review of ff00c5f: the dialog is bound to the team terms it showed', () => {
  const SOLO_OWNER = {
    team: { ...OWNER_TEAM.team, members: [OWNER_TEAM.team.members[0]] },
  };

  async function openAccept() {
    const section = await screen.findByRole('region', { name: 'Your invitations' });
    fireEvent.click(within(section).getByRole('button', { name: 'Accept invite to Globex' }));
    return screen.findByRole('dialog');
  }

  it('a team refresh that would now disband asks for review before accepting', async () => {
    api.listMyInvites.mockResolvedValue({ invites: [MINE] });
    api.acceptInvite.mockResolvedValue({ status: 'success', team_id: 't2', role: 'viewer' });
    const { client } = renderTeam();
    const dialog = await openAccept();
    expect(dialog).not.toHaveTextContent(/it will be deleted/);

    // the teammate leaves while the dialog is open: accepting would now delete the team
    api.getMyTeam.mockResolvedValue(SOLO_OWNER as never);
    await client.invalidateQueries({ queryKey: ['team', 'me'] });
    await within(dialog).findByText(/your team changed/i);
    expect(dialog).not.toHaveTextContent(/it will be deleted/);
    const accept = within(dialog).getByRole('button', { name: 'Accept and switch teams' });
    expect(accept).toBeDisabled();

    fireEvent.click(within(dialog).getByRole('button', { name: 'Review the change' }));
    expect(dialog).toHaveTextContent(/it will be deleted/);
    expect(accept).toBeEnabled();
    fireEvent.click(accept);
    await waitFor(() =>
      expect(api.acceptInvite).toHaveBeenCalledWith('tinv-9', 'viewer', 't1', true)
    );
  });

  it('a sole owner of an unnamed team still sees the deletion warning', async () => {
    api.getMyTeam.mockResolvedValue({ team: { ...SOLO_OWNER.team, name: '' } } as never);
    api.listMyInvites.mockResolvedValue({ invites: [MINE] });
    api.acceptInvite.mockResolvedValue({ status: 'success', team_id: 't2', role: 'viewer' });
    renderTeam();
    const dialog = await openAccept();
    expect(dialog).toHaveTextContent(
      "You're the only member of your current team, so it will be deleted"
    );
    fireEvent.click(within(dialog).getByRole('button', { name: 'Accept and switch teams' }));
    await waitFor(() =>
      expect(api.acceptInvite).toHaveBeenCalledWith('tinv-9', 'viewer', 't1', true)
    );
  });
});
