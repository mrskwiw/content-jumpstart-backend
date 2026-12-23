import { render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';
import PendingInvitesBadge from '@/components/layout/PendingInvitesBadge';
import { teamsApi } from '@/api/teams';
import { renderWithProviders } from '@/test-utils';

jest.mock('@/api/teams', () => ({
  TEAM_KEYS: { myInvites: ['team', 'invites', 'mine'] },
  teamsApi: { listMyInvites: jest.fn() },
}));

const listMyInvites = teamsApi.listMyInvites as jest.Mock;

const invite = (id: string) => ({
  id,
  team_name: 'Globex',
  role: 'viewer',
  invited_by: 'Hank',
  expires_at: '2026-12-30T10:00:00Z',
});

/** Render the badge inside the shared providers. */
function renderBadge() {
  const { wrapper } = renderWithProviders();
  return render(<PendingInvitesBadge />, { wrapper });
}

describe('PendingInvitesBadge', () => {
  beforeEach(() => listMyInvites.mockReset());

  it('shows the pending count and links to the Team page', async () => {
    listMyInvites.mockResolvedValue({ invites: [invite('a'), invite('b')] });
    renderBadge();
    const link = await screen.findByRole('link', { name: '2 pending team invitations' });
    expect(link).toHaveAttribute('href', '/dashboard/team');
    expect(link).toHaveTextContent('2');
  });

  it('uses the singular for one invitation', async () => {
    listMyInvites.mockResolvedValue({ invites: [invite('a')] });
    renderBadge();
    expect(await screen.findByRole('link', { name: '1 pending team invitation' })).toBeInTheDocument();
  });

  it('is hidden when there are no invitations', async () => {
    listMyInvites.mockResolvedValue({ invites: [] });
    const { container } = renderBadge();
    await waitFor(() => expect(listMyInvites).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });

  it('is hidden when the query fails', async () => {
    listMyInvites.mockRejectedValue({ response: { status: 500 } });
    const { container } = renderBadge();
    await waitFor(() => expect(listMyInvites).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });
});
