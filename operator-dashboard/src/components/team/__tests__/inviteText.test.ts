import { acceptConfirmText, formatInviteDate } from '@/components/team/inviteText';
import type { MyTeamInvite } from '@/types/team';

const INVITE: MyTeamInvite = {
  id: 'tinv-1',
  team_name: 'Globex',
  role: 'viewer',
  invited_by: 'Hank',
  expires_at: '2026-12-30T10:00:00Z',
};

describe('formatInviteDate (M8: date, time and zone)', () => {
  it('shows the date, the time and the zone abbreviation', () => {
    expect(formatInviteDate('2026-12-30T10:00:00Z', 'en-US', 'America/Chicago')).toBe(
      'Dec 30, 2026, 4:00 AM CST'
    );
    expect(formatInviteDate('2026-12-30T10:00:00Z', 'en-US', 'UTC')).toBe(
      'Dec 30, 2026, 10:00 AM UTC'
    );
  });

  it('uses the viewer’s zone by default and still names it', () => {
    expect(formatInviteDate('2026-12-30T10:00:00Z')).toMatch(/\d{1,2}:\d{2}.*[A-Z]{2,}|GMT/);
  });

  it('returns the raw value when it does not parse', () => {
    expect(formatInviteDate('not-a-date')).toBe('not-a-date');
  });
});

describe('acceptConfirmText (M5: losing access to a team you do not own)', () => {
  it('warns a non-owner that they lose access to the team’s clients and projects', () => {
    expect(acceptConfirmText(INVITE, 'Acme', false)).toBe(
      "You'll leave Acme and join Globex as viewer. You'll lose access to Acme's clients and projects. Your existing private work stays private."
    );
  });

  it('does not add the sentence for the team’s owner', () => {
    expect(acceptConfirmText(INVITE, 'Acme', true)).toBe(
      "You'll leave Acme and join Globex as viewer. Your existing private work stays private."
    );
  });

  it('does not add it when the user is on no team', () => {
    expect(acceptConfirmText(INVITE, null, false)).toBe(
      "You'll join Globex as viewer. Your existing private work stays private."
    );
  });
});
