import { useState } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { Mail } from 'lucide-react';
import { toast } from 'sonner';
import { TEAM_KEYS, teamsApi } from '@/api/teams';
import { AccessibleOverlay, OverlayTitle } from '@/components/ui/AccessibleOverlay';
import { getApiErrorMessage, getErrorStatus } from '@/utils/apiError';
import { shouldRetryQuery } from '@/providers/queryClient';
import type { MyTeamInvite } from '@/types/team';
import { acceptConfirmText, disbandNotice, formatInviteDate } from './inviteText';

/** Props for {@link YourInvitations}. */
export interface YourInvitationsProps {
  /** Name of the team the user is on now, or null when solo (changes the confirm copy). */
  currentTeamName: string | null;
  /**
   * Id of the team the user is on now, or null when solo. Sent with Accept so the server
   * refuses if the user's team changed after the dialog was shown (e.g. in another tab).
   */
  currentTeamId: string | null;
  /** True when the user owns their current team (no "you'll lose access" sentence). */
  ownsCurrentTeam?: boolean;
  /** True when the user is the only member (and owner) of their team: accepting deletes it. */
  currentTeamDisbands?: boolean;
}

/** The user's team as the confirmation showed it; Accept submits exactly these terms. */
interface TeamTerms {
  id: string | null;
  name: string | null;
  owns: boolean;
  disbands: boolean;
}

/** Whether two snapshots of the user's team differ in anything the dialog shows or sends. */
function termsDiffer(a: TeamTerms, b: TeamTerms): boolean {
  return a.id !== b.id || a.name !== b.name || a.owns !== b.owns || a.disbands !== b.disbands;
}

/**
 * "Your invitations" (BUGS #320): every invite addressed to the signed-in user, with
 * Accept (confirmed in a dialog, since it moves them between teams) and Decline.
 * A refusal such as a 409 is shown inside the dialog; an ambiguous failure is also
 * toasted. A failed load shows an alert with Retry. Renders nothing while empty.
 *
 * @param props - The user's current team (name, id, ownership, whether it disbands)
 * @returns The section, the load-error alert, or null when there are no invitations
 */
export default function YourInvitations({
  currentTeamName,
  currentTeamId,
  ownsCurrentTeam = false,
  currentTeamDisbands = false,
}: YourInvitationsProps) {
  const queryClient = useQueryClient();
  const [confirming, setConfirming] = useState<MyTeamInvite | null>(null);
  // The team terms the open dialog showed. A background refresh never changes what an
  // Accept click authorises: if the live team differs, Accept waits for a review.
  const [shownTerms, setShownTerms] = useState<TeamTerms | null>(null);
  const liveTerms: TeamTerms = {
    id: currentTeamId,
    name: currentTeamName,
    owns: ownsCurrentTeam,
    disbands: currentTeamDisbands,
  };
  const [acceptError, setAcceptError] = useState<string | null>(null);

  const { data, isError, refetch, isFetching } = useQuery({
    queryKey: TEAM_KEYS.myInvites,
    queryFn: () => teamsApi.listMyInvites(),
    retry: shouldRetryQuery,
  });

  /** Refresh everything a decline can change (invites, badge). */
  const refreshTeam = () => queryClient.invalidateQueries({ queryKey: ['team'] });

  /**
   * After a team switch every cached client/project/post list may belong to the old
   * team, so drop it all (cancel in-flight reads, reset to empty and refetch what's
   * on screen) instead of letting former-team rows render from cache.
   */
  const resetAfterSwitch = async () => {
    await queryClient.cancelQueries();
    await queryClient.resetQueries();
  };

  const accept = useMutation({
    // The team id and disband flag are the ones the dialog showed, so the server can
    // refuse (409) if accepting would now delete a team the user wasn't warned about.
    mutationFn: ({ invite, terms }: { invite: MyTeamInvite; terms: TeamTerms }) =>
      teamsApi.acceptInvite(invite.id, invite.role, terms.id, terms.disbands),
    onSuccess: (_res, { invite }) => {
      setConfirming(null);
      setAcceptError(null);
      void resetAfterSwitch();
      toast.success(`You joined ${invite.team_name}`);
    },
    onError: (err: unknown) => {
      const message = getApiErrorMessage(err, 'Failed to accept the invitation');
      setAcceptError(message);
      const status = getErrorStatus(err);
      if (status === undefined || status >= 500) {
        // Ambiguous: the switch may have committed before the response was lost, so
        // treat it like a switch and drop every membership-scoped cache. The reset can
        // unmount the dialog (and its inline error), so toast the message too.
        toast.error(message);
        void resetAfterSwitch();
      } else {
        // A definite refusal: refresh the team domain (the invite may have changed).
        void queryClient.invalidateQueries({ queryKey: ['team'] });
      }
    },
  });

  const decline = useMutation({
    mutationFn: (invite: MyTeamInvite) => teamsApi.declineInvite(invite.id),
    onSuccess: (_res, invite) => {
      void refreshTeam();
      toast.success(`Declined the invitation to ${invite.team_name}`);
    },
    onError: (err: unknown) =>
      toast.error(getApiErrorMessage(err, 'Failed to decline the invitation')),
  });

  /** Close the confirm dialog and forget any error it showed. */
  const closeConfirm = () => {
    setConfirming(null);
    setShownTerms(null);
    setAcceptError(null);
  };

  const invites = data?.invites ?? [];
  // The dialog stays bound to the terms the user opened. If a refresh shows different
  // terms, Accept is disabled until they review them; if the invite is gone, it stays off.
  const fresh = confirming ? invites.find((i) => i.id === confirming.id) : undefined;
  const gone = confirming !== null && data !== undefined && fresh === undefined;
  const changed = confirming !== null && fresh !== undefined && fresh.role !== confirming.role;
  const teamChanged = shownTerms !== null && termsDiffer(shownTerms, liveTerms);
  // An unnamed team still gets the leave/delete copy, under a generic name.
  const shownTeamName = shownTerms?.id ? shownTerms.name || 'your current team' : null;

  // Never present a failed load as "no invitations": say so and offer a retry.
  const errorAlert = isError ? (
    <div
      role="alert"
      className="flex items-center justify-between rounded-lg border border-red-200 bg-red-50/40 p-4 text-sm text-red-700 dark:border-red-900/40 dark:bg-red-950/20 dark:text-red-300"
    >
      <span>Couldn't load your invitations.</span>
      <button
        type="button"
        onClick={() => void refetch()}
        disabled={isFetching}
        aria-label="Retry loading your invitations"
        className="rounded-md border border-red-300 px-3 py-1 text-xs hover:bg-red-100 disabled:opacity-50 dark:border-red-800 dark:hover:bg-red-900/30"
      >
        Retry
      </button>
    </div>
  ) : null;
  if (invites.length === 0 && !confirming) return errorAlert;

  return (
    <section
      aria-labelledby="your-invitations-heading"
      className="rounded-lg border border-primary-200 bg-primary-50/40 p-4 dark:border-primary-900/40 dark:bg-primary-950/20"
    >
      <h2
        id="your-invitations-heading"
        className="mb-3 flex items-center gap-1.5 text-sm font-semibold text-neutral-900 dark:text-neutral-100"
      >
        <Mail className="h-4 w-4" aria-hidden="true" /> Your invitations
      </h2>
      {errorAlert && <div className="mb-3">{errorAlert}</div>}
      <ul className="space-y-2">
        {invites.map((inv) => (
          <li
            key={inv.id}
            className="flex flex-wrap items-center justify-between gap-2 rounded-md bg-white p-3 dark:bg-neutral-900"
          >
            <div className="text-sm">
              <div className="font-medium text-neutral-900 dark:text-neutral-100">
                {inv.team_name}
              </div>
              <div className="text-xs text-neutral-500 dark:text-neutral-400">
                {inv.invited_by ? `${inv.invited_by} invited you` : 'You were invited'} as{' '}
                {inv.role}
                {' · expires '}
                {formatInviteDate(inv.expires_at)}
              </div>
            </div>
            <div className="flex gap-2">
              <button
                type="button"
                onClick={() => {
                  setAcceptError(null);
                  setConfirming(inv);
                  setShownTerms(liveTerms);
                }}
                aria-label={`Accept invite to ${inv.team_name}`}
                className="rounded-md bg-primary-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-primary-700"
              >
                Accept
              </button>
              <button
                type="button"
                onClick={() => decline.mutate(inv)}
                disabled={decline.isPending}
                aria-label={`Decline invite to ${inv.team_name}`}
                className="rounded-md border border-neutral-300 px-3 py-1.5 text-xs text-neutral-700 hover:bg-neutral-50 disabled:opacity-50 dark:border-neutral-600 dark:text-neutral-200 dark:hover:bg-neutral-800"
              >
                Decline
              </button>
            </div>
          </li>
        ))}
      </ul>

      <AccessibleOverlay
        open={confirming !== null}
        onClose={closeConfirm}
        className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
      >
        {confirming && (
          <div className="w-full max-w-md rounded-lg bg-white p-6 shadow-xl dark:bg-neutral-900">
            <OverlayTitle className="text-base font-semibold text-neutral-900 dark:text-neutral-100">
              Join {confirming.team_name}?
            </OverlayTitle>
            <p className="mt-2 text-sm text-neutral-600 dark:text-neutral-300">
              {acceptConfirmText(confirming, shownTeamName, shownTerms?.owns ?? false)}
            </p>
            {shownTerms?.disbands && (
              <p className="mt-2 text-sm font-medium text-amber-700 dark:text-amber-400">
                {disbandNotice(shownTeamName ?? 'your current team')}
              </p>
            )}
            {teamChanged && (
              <div className="mt-3 flex flex-wrap items-center gap-2">
                <p role="status" className="text-sm text-amber-700 dark:text-amber-400">
                  Your team changed since you opened this invitation.
                </p>
                <button
                  type="button"
                  onClick={() => {
                    setAcceptError(null);
                    setShownTerms(liveTerms);
                  }}
                  className="text-sm font-medium text-primary-700 underline dark:text-primary-300"
                >
                  Review the change
                </button>
              </div>
            )}
            {changed && fresh && (
              <div className="mt-3 flex flex-wrap items-center gap-2">
                <p role="status" className="text-sm text-amber-700 dark:text-amber-400">
                  This invitation changed: the role is now {fresh.role}.
                </p>
                <button
                  type="button"
                  onClick={() => {
                    setAcceptError(null);
                    setConfirming(fresh);
                  }}
                  className="text-sm font-medium text-primary-700 underline dark:text-primary-300"
                >
                  Review updated invitation
                </button>
              </div>
            )}
            {gone && (
              <p role="status" className="mt-3 text-sm text-amber-700 dark:text-amber-400">
                This invitation is no longer available.
              </p>
            )}
            {acceptError && (
              <p role="alert" className="mt-3 text-sm text-red-600 dark:text-red-400">
                {acceptError}
              </p>
            )}
            <div className="mt-5 flex justify-end gap-2">
              <button
                type="button"
                onClick={closeConfirm}
                className="rounded-md border border-neutral-300 px-3 py-2 text-sm text-neutral-700 hover:bg-neutral-50 dark:border-neutral-600 dark:text-neutral-200 dark:hover:bg-neutral-800"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={() => {
                  if (shownTerms) accept.mutate({ invite: confirming, terms: shownTerms });
                }}
                disabled={accept.isPending || changed || gone || teamChanged || !shownTerms}
                className="rounded-md bg-primary-600 px-3 py-2 text-sm font-medium text-white hover:bg-primary-700 disabled:opacity-50"
              >
                {shownTerms?.id === null ? 'Accept and join' : 'Accept and switch teams'}
              </button>
            </div>
          </div>
        )}
      </AccessibleOverlay>
    </section>
  );
}
