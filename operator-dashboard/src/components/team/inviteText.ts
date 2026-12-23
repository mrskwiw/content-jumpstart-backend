import type { MyTeamInvite } from '@/types/team';

/** Date, time and zone abbreviation, e.g. "Dec 30, 2026, 4:00 AM CST". */
const INVITE_DATE_FORMAT: Intl.DateTimeFormatOptions = {
  year: 'numeric',
  month: 'short',
  day: 'numeric',
  hour: 'numeric',
  minute: '2-digit',
  timeZoneName: 'short',
};

/**
 * Format an invite timestamp with its date, time and time-zone abbreviation, so an
 * expiry is never ambiguous about which day it ends on (BUGS #320 fix round 1, M8).
 *
 * @param iso - ISO-8601 timestamp from the API (aware UTC)
 * @param locale - BCP 47 locale; defaults to the viewer's
 * @param timeZone - IANA zone; defaults to the viewer's
 * @returns The formatted date, or the raw value if it doesn't parse
 */
export function formatInviteDate(iso: string, locale?: string, timeZone?: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(locale, timeZone ? { ...INVITE_DATE_FORMAT, timeZone } : INVITE_DATE_FORMAT);
}

/**
 * Build the accept-confirmation copy the spec prescribes (BUGS #320).
 *
 * @param invite - The invite being accepted
 * @param currentTeamName - The user's current team, or null when solo
 * @param ownsCurrentTeam - Whether the user owns that team; a member who doesn't is
 *   also told they lose access to its clients and projects
 * @returns The confirmation copy
 */
export function acceptConfirmText(
  invite: MyTeamInvite,
  currentTeamName: string | null,
  ownsCurrentTeam = false
): string {
  const join = `join ${invite.team_name} as ${invite.role}.`;
  const lead = currentTeamName ? `You'll leave ${currentTeamName} and ${join}` : `You'll ${join}`;
  const loss =
    currentTeamName && !ownsCurrentTeam
      ? ` You'll lose access to ${currentTeamName}'s clients and projects.`
      : '';
  return `${lead}${loss} Your existing private work stays private.`;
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
