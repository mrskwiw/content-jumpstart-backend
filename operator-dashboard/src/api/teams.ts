/**
 * Team collaboration API client (COLLAB-01).
 */
import apiClient from './client';
import type {
  AcceptInviteRequest,
  AcceptInviteResponse,
  InviteCreatedResponse,
  InviteRole,
  MyTeamInviteList,
  MyTeamResponse,
  TeamInfo,
  TeamInviteList,
  TeamRole,
} from '@/types/team';

/** React Query keys for the team domain, shared by the Team page and the header badge. */
export const TEAM_KEYS = {
  me: ['team', 'me'],
  invites: ['team', 'invites'],
  myInvites: ['team', 'invites', 'mine'],
} as const;

export const teamsApi = {
  /** The caller's team (or `{ team: null }` if they're solo). */
  async getMyTeam(): Promise<MyTeamResponse> {
    const { data } = await apiClient.get<MyTeamResponse>('/api/teams/me');
    return data;
  },

  /** Create a team; the caller becomes its owner and their resources move into it. */
  async createTeam(name: string): Promise<TeamInfo> {
    const { data } = await apiClient.post<TeamInfo>('/api/teams', { name });
    return data;
  },

  /**
   * Invite an email address into the caller's team (owner/admin only). The answer is
   * the same whoever the address belongs to; nobody joins until they accept (BUGS #320).
   */
  async inviteMember(email: string, role: InviteRole): Promise<InviteCreatedResponse> {
    const { data } = await apiClient.post<InviteCreatedResponse>('/api/teams/invites', {
      email,
      role,
    });
    return data;
  },

  /** The caller's team's pending, unexpired invites (owner/admin only). */
  async listInvites(): Promise<TeamInviteList> {
    const { data } = await apiClient.get<TeamInviteList>('/api/teams/invites');
    return data;
  },

  /** Revoke one of the team's pending invites (owner/admin only). */
  async revokeInvite(inviteId: string): Promise<void> {
    await apiClient.delete(`/api/teams/invites/${encodeURIComponent(inviteId)}`);
  },

  /** Pending invites addressed to the signed-in user's email. */
  async listMyInvites(): Promise<MyTeamInviteList> {
    const { data } = await apiClient.get<MyTeamInviteList>('/api/teams/invites/mine');
    return data;
  },

  /**
   * Accept an invite: leave the current team and join the inviting one.
   *
   * @param inviteId - The invite to accept
   * @param expectedRole - The role the user confirmed; the server refuses (409) if a
   *   manager changed the invite since it was shown
   * @param expectedTeamId - The team the user was on when they confirmed (null = no
   *   team); the server refuses (409) if it changed, e.g. a team made in another tab.
   *   Leave it out to skip that check.
   * @param expectedDisband - Whether the confirmation warned that accepting disbands the
   *   user's current team; the server refuses (409) if that is no longer true, or became
   *   true. Leave it out to skip that check.
   */
  async acceptInvite(
    inviteId: string,
    expectedRole?: InviteRole,
    expectedTeamId?: string | null,
    expectedDisband?: boolean
  ): Promise<AcceptInviteResponse> {
    const body: AcceptInviteRequest = {};
    if (expectedRole) body.expected_role = expectedRole;
    if (expectedTeamId !== undefined) body.expected_team_id = expectedTeamId;
    if (expectedDisband !== undefined) body.expected_disband = expectedDisband;
    const { data } = await apiClient.post<AcceptInviteResponse>(
      `/api/teams/invites/${encodeURIComponent(inviteId)}/accept`,
      Object.keys(body).length > 0 ? body : undefined
    );
    return data;
  },

  /** Decline an invite addressed to the caller. */
  async declineInvite(inviteId: string): Promise<void> {
    await apiClient.post(`/api/teams/invites/${encodeURIComponent(inviteId)}/decline`);
  },

  /** Change a member's role (owner/admin only). */
  async changeRole(userId: string, role: TeamRole): Promise<TeamInfo> {
    const { data } = await apiClient.patch<TeamInfo>(`/api/teams/members/${userId}`, { role });
    return data;
  },

  /** Remove a member, or leave the team yourself. */
  async removeMember(userId: string): Promise<void> {
    await apiClient.delete(`/api/teams/members/${userId}`);
  },

  /** Transfer ownership to another member (owner only). */
  async transferOwnership(userId: string): Promise<void> {
    await apiClient.post('/api/teams/transfer', { user_id: userId });
  },

  /** Disband the team (owner only) — resources revert to their creators. */
  async deleteTeam(): Promise<void> {
    await apiClient.delete('/api/teams');
  },

  /** Move the caller's own team-less resources into their team. */
  async adoptResources(): Promise<{ moved: number }> {
    const { data } = await apiClient.post<{ status: string; moved: number }>(
      '/api/teams/adopt-resources'
    );
    return data;
  },
};
