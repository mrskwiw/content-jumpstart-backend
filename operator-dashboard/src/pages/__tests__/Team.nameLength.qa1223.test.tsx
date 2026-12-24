/** QA-1223 (#342): team names are length-limited and a long name cannot overflow the header. */
import { render, screen } from '@testing-library/react';
import Team from '@/pages/Team';
import { teamsApi } from '@/api/teams';
import { renderWithProviders } from '@/test-utils';
import '@testing-library/jest-dom';

jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock('@/contexts/AuthContext', () => ({ useAuth: () => ({ user: { id: 'u1', email: 'a@b.co' } }) }));
jest.mock('@/api/teams', () => ({
  TEAM_KEYS: { me: ['team', 'me'], invites: ['team', 'invites'], myInvites: ['team', 'invites', 'mine'] },
  teamsApi: { getMyTeam: jest.fn(), listMyInvites: jest.fn(), listInvites: jest.fn() },
}));
const api = teamsApi as jest.Mocked<typeof teamsApi>;

function renderTeam() {
  const { wrapper } = renderWithProviders();
  render(<Team />, { wrapper });
}

beforeEach(() => {
  jest.clearAllMocks();
  api.listMyInvites.mockResolvedValue({ invites: [] } as never);
  api.listInvites.mockResolvedValue({ invites: [] } as never);
});

it('the Team name field stops at 80 characters', async () => {
  api.getMyTeam.mockResolvedValue({ team: null });
  renderTeam();
  expect(await screen.findByLabelText('Team name')).toHaveAttribute('maxlength', '80');
});

it('a very long existing name is truncated in the header, with the full name on hover', async () => {
  const name = 'N'.repeat(200);
  api.getMyTeam.mockResolvedValue({
    team: { team_id: 't1', name, my_role: 'owner', members: [{ user_id: 'u1', email: 'a@b.co', full_name: 'A', role: 'owner' }] },
  } as never);
  renderTeam();
  const h1 = await screen.findByRole('heading', { level: 1 });
  expect(h1).toHaveClass('truncate');
  expect(h1).toHaveAttribute('title', name);
});
