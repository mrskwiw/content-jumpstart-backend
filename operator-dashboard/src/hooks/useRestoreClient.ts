import { useMutation, useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import { clientsApi } from '@/api/clients';
import { getHttpStatus } from '@/api/errors';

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
    onSuccess: () => {
      for (const key of ['clients', 'projects', 'posts', 'deliverables', 'research-results']) {
        void queryClient.invalidateQueries({ queryKey: [key] });
      }
      toast.success('Client restored');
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
