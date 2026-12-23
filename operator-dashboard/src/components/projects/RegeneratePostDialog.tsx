import { useMutation } from '@tanstack/react-query';
import { toast } from 'sonner';
import { generatorApi } from '@/api/generator';
import { creditsPerPost } from '@/config/pricing';
import { AccessibleOverlay, OverlayTitle } from '@/components/ui/AccessibleOverlay';
import { Button } from '@/components/ui/Button';
import { getApiErrorMessage } from '@/utils/apiError';

interface RegeneratePostDialogProps {
  projectId: string;
  postId: string;
  /** The post's target platform; blog posts cost more than social posts. */
  targetPlatform?: string | null;
  onClose: () => void;
  /** Called after the server accepted the regeneration, so callers can refresh their lists. */
  onRegenerated: () => void;
}

/**
 * Confirmation dialog for regenerating ONE post. Regeneration spends credits, so it only
 * calls the API after the user confirms the stated cost.
 */
export function RegeneratePostDialog({
  projectId,
  postId,
  targetPlatform,
  onClose,
  onRegenerated,
}: RegeneratePostDialogProps) {
  const cost = creditsPerPost(targetPlatform);

  const regen = useMutation({
    mutationFn: () => generatorApi.regenerate({ projectId, postIds: [postId] }),
    onSuccess: (run) => {
      if (run.status === 'running' || run.status === 'pending') {
        toast.info(
          run.errorMessage ||
            'This regeneration is still being confirmed. Check the post again in a few minutes before regenerating it.'
        );
      } else if (run.status === 'failed' || run.status === 'partial') {
        toast.error(
          run.errorMessage || 'The post could not be regenerated. Any credits charged are refunded.'
        );
      } else {
        // The API does not report a per-post delivery count, so don't claim more than
        // "finished": the list refresh shows what actually changed.
        toast.success('Regeneration finished. Review the post to see the new version.');
      }
      onRegenerated();
      onClose();
    },
    onError: (error: unknown) => {
      toast.error(getApiErrorMessage(error, 'Could not regenerate this post'));
    },
  });

  return (
    <AccessibleOverlay
      open
      onClose={onClose}
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
    >
      <div className="w-full max-w-md rounded-lg bg-white p-6 shadow-xl dark:bg-neutral-900">
        <OverlayTitle className="text-lg font-semibold text-neutral-900 dark:text-neutral-100">
          Regenerate this post?
        </OverlayTitle>
        <p className="mt-2 text-sm text-neutral-600 dark:text-neutral-400">
          This replaces the post&apos;s current text with a new version and uses{' '}
          <span className="font-medium">{cost} credits</span>.
        </p>
        <div className="mt-6 flex justify-end gap-2">
          <Button variant="secondary" onClick={onClose} disabled={regen.isPending}>
            Cancel
          </Button>
          <Button variant="primary" loading={regen.isPending} onClick={() => regen.mutate()}>
            Regenerate ({cost} credits)
          </Button>
        </div>
      </div>
    </AccessibleOverlay>
  );
}
