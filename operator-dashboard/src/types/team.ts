// Team collaboration types (COLLAB-01) — mirror the /api/teams backend contract.

export type TeamRole = 'owner' | 'admin' | 'editor' | 'viewer';

export interface TeamMemberInfo {
  user_id: string;
  email: string;
  full_name: string | null;
  role: TeamRole;
}

export interface TeamInfo {
  team_id: string;
  name: string;
  my_role: TeamRole;
  members: TeamMemberInfo[];
}

/** GET /api/teams/me — the caller's team, or `team: null` when they are solo. */
export interface MyTeamResponse {
  team: TeamInfo | null;
}

/** A role an invite can grant (never owner). */
export type InviteRole = Exclude<TeamRole, 'owner'>;

/**
 * A pending team invite as the team's managers see it (BUGS #320). Only what a
 * manager typed — nothing about whether the address has an account.
 */
export interface TeamInvite {
  id: string;
  email: string;
  role: InviteRole;
  status: string;
  invited_by: string | null;
  created_at: string;
  expires_at: string;
}

/** POST /api/teams/invites — the same answer for every valid invite. */
export interface InviteCreatedResponse {
  status: 'invited';
  invite: TeamInvite;
}

/** GET /api/teams/invites — the caller's team's pending, unexpired invites. */
export interface TeamInviteList {
  invites: TeamInvite[];
}

/** An invite addressed to the caller (GET /api/teams/invites/mine). */
export interface MyTeamInvite {
  id: string;
  team_name: string;
  role: InviteRole;
  invited_by: string | null;
  expires_at: string;
}

/** GET /api/teams/invites/mine */
export interface MyTeamInviteList {
  invites: MyTeamInvite[];
}

/** Optional body of POST /api/teams/invites/{id}/accept: the terms the user confirmed. */
export interface AcceptInviteRequest {
  expected_role?: InviteRole;
  /** The team the user was on when they confirmed; null = no team. Omit to skip the check. */
  expected_team_id?: string | null;
  /** Whether the confirmation warned that accepting disbands the current team. */
  expected_disband?: boolean;
}

/** POST /api/teams/invites/{id}/accept */
export interface AcceptInviteResponse {
  status: string;
  team_id: string;
  role: InviteRole;
}
