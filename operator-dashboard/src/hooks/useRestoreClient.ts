import { useMutation, useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import { clientsApi, type RestoreClientOutcome } from '@/api/clients';
import { getHttpStatus } from '@/api/errors';

/**
 * The success toast for a restore: names the scheduled posts that were re-queued and
 * those that stay cancelled because their time passed while archived (BUGS #343).
 *
 * @param outcome - The restore's scheduled-post counts (absent from older servers).
 * @returns The toast text.
 */
export function restoreMessage(outcome: RestoreClientOutcome | undefined): string {
  const parts = ['Client restored.'];
  if (outcome && outcome.scheduledPostsRequeued > 0) {
    parts.push(`${outcome.scheduledPostsRequeued} scheduled post(s) are queued again.`);
  }
  if (outcome && outcome.scheduledPostsNotRequeued > 0) {
    parts.push(
      `${outcome.scheduledPostsNotRequeued} scheduled post(s) passed their time while archived and stay cancelled.`,
    );
  }
  return parts.length === 1 ? 'Client restored' : parts.join(' ');
}

/**
 * Mutation that restores an archived client (and its projects), refreshes every
 * cache the restore affects, and maps 403 / 409 / other failures to a user message.
 *
 * @returns A react-query mutation taking the client id.
 */
export function useRestoreClient() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (clientId: string) => clientsApi.unarchive(clientId),
    onSuccess: (outcome: RestoreClientOutcome | undefined) => {
      for (const key of [
        'clients',
        'projects',
        'posts',
        'deliverables',
        'research-results',
        'queue',
        'distribution',
      ]) {
        void queryClient.invalidateQueries({ queryKey: [key] });
      }
      toast.success(restoreMessage(outcome));
    },
    onError: (error: unknown) => {
      const status = getHttpStatus(error);
      toast.error(
        status === 403
          ? "You don't have permission to restore this client."
          : status === 409
            ? 'This client can no longer be restored: its recovery window has passed.'
            : 'Failed to restore client',
      );
    },
  });
}
