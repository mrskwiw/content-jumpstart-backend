import { useEffect, useState } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import { TEAM_KEYS, teamsApi } from '@/api/teams';
import { getApiErrorMessage, getErrorStatus } from '@/utils/apiError';
import { shouldRetryQuery } from '@/providers/queryClient';
import { formatInviteDate } from './inviteText';

/**
 * The manager's "Pending invites" table (BUGS #320): who was invited, with what
 * role, when it expires, and a Revoke action. Lists only what managers typed —
 * never whether an address has an account (a declined invite looks pending until it
 * expires). Renders nothing while empty.
 *
 * @returns The table, or null when there are no pending invites
 */
export default function PendingInvites() {
  const queryClient = useQueryClient();
  const { data, error, isError, refetch, isFetching, dataUpdatedAt, errorUpdatedAt } = useQuery({
    queryKey: TEAM_KEYS.invites,
    queryFn: () => teamsApi.listInvites(),
    retry: shouldRetryQuery,
  });

  // Refused outright (e.g. the caller was demoted): cached rows must not stay on screen,
  // and the page's idea of the caller's role is stale, so refresh it.
  const status = isError ? getErrorStatus(error) : undefined;
  const refused = status === 401 || status === 403 || status === 404;
  // When the refusal happened. Rows stay hidden until data newer than that arrives, so a
  // later failure of another kind (a 429 on Retry) can't bring the cached rows back.
  // Recorded while rendering (React's "adjust state when a value changes" pattern),
  // not in an effect, so the rows never flash back for one render.
  const [refusedAt, setRefusedAt] = useState<number | null>(null);
  if (refused && (refusedAt === null || errorUpdatedAt > refusedAt)) {
    setRefusedAt(errorUpdatedAt);
  }
  useEffect(() => {
    if (refused) void queryClient.invalidateQueries({ queryKey: TEAM_KEYS.me });
  }, [refused, errorUpdatedAt, queryClient]);
  const hideRows = refused || (refusedAt !== null && dataUpdatedAt <= refusedAt);

  const revoke = useMutation({
    mutationFn: (inviteId: string) => teamsApi.revokeInvite(inviteId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: TEAM_KEYS.invites });
      toast.success('Invite revoked');
    },
    onError: (err: unknown) => toast.error(getApiErrorMessage(err, 'Failed to revoke invite')),
  });

  // Never present a failed load as "no invites": a live invite would look unrevocable.
  // On a failed refresh the last good rows (and their Revoke buttons) stay visible.
  const errorAlert = isError ? (
    <div
      role="alert"
      className="flex items-center justify-between rounded-lg border border-red-200 bg-red-50/40 p-4 text-sm text-red-700 dark:border-red-900/40 dark:bg-red-950/20 dark:text-red-300"
    >
      <span>Couldn't load pending invites.</span>
      <button
        type="button"
        onClick={() => void refetch()}
        disabled={isFetching}
        aria-label="Retry loading pending invites"
        className="rounded-md border border-red-300 px-3 py-1 text-xs hover:bg-red-100 disabled:opacity-50 dark:border-red-800 dark:hover:bg-red-900/30"
      >
        Retry
      </button>
    </div>
  ) : null;

  const invites = hideRows ? [] : (data?.invites ?? []);
  if (invites.length === 0) return errorAlert;

  return (
    <div className="space-y-2">
      {errorAlert}
      <div className="overflow-hidden rounded-lg border border-neutral-200 dark:border-neutral-700">
        <table className="w-full text-sm" aria-label="Pending invites">
          <caption className="bg-neutral-50 px-4 py-2 text-left text-sm font-medium text-neutral-700 dark:bg-neutral-800/50 dark:text-neutral-200">
            Pending invites
          </caption>
          <thead className="bg-neutral-50 text-left text-neutral-500 dark:bg-neutral-800/50 dark:text-neutral-400">
            <tr>
              <th className="px-4 py-2 font-medium">Email</th>
              <th className="px-4 py-2 font-medium">Role</th>
              <th className="px-4 py-2 font-medium">Expires</th>
              <th className="px-4 py-2 text-right font-medium">Actions</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-neutral-200 dark:divide-neutral-700">
            {invites.map((inv) => (
              <tr key={inv.id} className="bg-white dark:bg-neutral-900">
                <td className="px-4 py-3 text-neutral-900 dark:text-neutral-100">{inv.email}</td>
                <td className="px-4 py-3 text-neutral-700 dark:text-neutral-300">{inv.role}</td>
                <td className="px-4 py-3 text-neutral-700 dark:text-neutral-300">
                  {formatInviteDate(inv.expires_at)}
                </td>
                <td className="px-4 py-3 text-right">
                  <button
                    type="button"
                    onClick={() => revoke.mutate(inv.id)}
                    disabled={revoke.isPending}
                    aria-label={`Revoke invite to ${inv.email}`}
                    className="text-xs text-red-600 hover:underline disabled:opacity-50 dark:text-red-400"
                  >
                    Revoke
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
