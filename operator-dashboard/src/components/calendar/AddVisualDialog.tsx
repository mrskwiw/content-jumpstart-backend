import { useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Button } from '@/components/ui/Button';
import { VisualComposer } from '@/components/media/VisualComposer';
import { distributionApi, type ScheduledPost } from '@/api/distribution';

export interface AddVisualDialogProps {
  scheduledPost: ScheduledPost;
  open: boolean;
  onClose: () => void;
}

type Outcome = { kind: 'ok' | 'error'; text: string };

/**
 * The server's error sentence for a failed attach, else a generic one.
 *
 * @param e - The thrown error
 * @returns A sentence to show the user
 */
function attachErrorText(e: unknown): string {
  const detail = (e as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  return typeof detail === 'string' && detail ? detail : 'Could not attach the image. Try again.';
}

/**
 * Calendar "Add visual": the shared image picker for one scheduled post. A chosen image is
 * attached to the scheduled post; the dialog stays open (so alt text can be edited) until Done.
 *
 * @param props - The scheduled post, open state, and close handler
 */
export function AddVisualDialog({ scheduledPost: sp, open, onClose }: AddVisualDialogProps) {
  const queryClient = useQueryClient();
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const postId = sp.post_id;

  const handleChosen = async (_postId: string, assetId: string): Promise<void> => {
    try {
      await distributionApi.attachMedia(sp.id, assetId);
      setOutcome({ kind: 'ok', text: 'Image attached. It will publish with the post.' });
      await queryClient.invalidateQueries({ queryKey: ['distribution', 'queue'] });
    } catch (e) {
      setOutcome({ kind: 'error', text: attachErrorText(e) });
    }
  };

  if (!postId) return null;

  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Add visual</DialogTitle>
        </DialogHeader>
        <VisualComposer
          posts={[{ id: postId, content: sp.content, targetPlatform: sp.platform }]}
          requiredIds={[postId]}
          onChosen={(pid, aid) => {
            void handleChosen(pid, aid);
          }}
        />
        {outcome && (
          <p
            role={outcome.kind === 'error' ? 'alert' : 'status'}
            className={
              outcome.kind === 'error'
                ? 'text-sm text-red-600 dark:text-red-400'
                : 'text-sm text-green-700 dark:text-green-400'
            }
          >
            {outcome.text}
          </p>
        )}
        <DialogFooter>
          <Button variant="secondary" onClick={onClose}>
            Done
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
