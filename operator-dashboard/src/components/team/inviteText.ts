import type { MyTeamInvite } from '@/types/team';

/**
 * Format an ISO timestamp as a short local date for invite lists.
 *
 * @param iso - ISO-8601 timestamp from the API (aware UTC)
 * @returns A locale date string, or the raw value if it doesn't parse
 */
export function formatInviteDate(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleDateString();
}

/**
 * Build the accept-confirmation sentence the spec prescribes (BUGS #320).
 *
 * @param invite - The invite being accepted
 * @param currentTeamName - The user's current team, or null when solo
 * @returns The confirmation copy
 */
export function acceptConfirmText(invite: MyTeamInvite, currentTeamName: string | null): string {
  const join = `join ${invite.team_name} as ${invite.role}.`;
  const lead = currentTeamName ? `You'll leave ${currentTeamName} and ${join}` : `You'll ${join}`;
  return `${lead} Your existing private work stays private.`;
}

/**
 * Extra warning for a sole owner: accepting disbands the team they're leaving.
 *
 * @param currentTeamName - The team that will be deleted
 * @returns The warning sentence
 */
export function disbandNotice(currentTeamName: string): string {
  return `You're the only member of ${currentTeamName}, so it will be deleted and its pending invites cancelled.`;
}
