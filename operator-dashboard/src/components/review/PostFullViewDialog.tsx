import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter } from '@/components/ui/dialog';
import { Button } from '@/components/ui/Button';
import { ImagePostBadge } from '@/components/media/ImagePostBadge';
import { displayContent } from '@/utils/postFormat';

/** The parts of a post the full view shows. */
export interface FullViewPost {
  content: string;
  postFormat?: string | null;
  clientName?: string;
  projectName?: string;
  platform?: string;
  wordCount?: number;
}

interface PostFullViewDialogProps {
  /** The post to show; nothing renders while null. */
  post: FullViewPost | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

/**
 * Read-only dialog with a post's complete text (the review cards clamp it to a few lines).
 *
 * @param props - The post, open state and open-state callback.
 * @returns The dialog, or null while closed or without a post.
 */
export function PostFullViewDialog({ post, open, onOpenChange }: PostFullViewDialogProps) {
  if (!post) return null;
  const context = [post.clientName, post.projectName].filter(Boolean).join(' → ');
  const meta = [post.platform ?? 'linkedin', post.wordCount !== undefined ? `${post.wordCount} words` : null]
    .filter(Boolean)
    .join(' · ');

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Full post</DialogTitle>
          <DialogDescription>
            {context ? `${context} · ${meta}` : meta}
          </DialogDescription>
        </DialogHeader>
        <div className="max-h-[60vh] overflow-y-auto rounded-md border border-neutral-200 dark:border-neutral-700 p-3">
          <ImagePostBadge postFormat={post.postFormat} />
          <p className="whitespace-pre-wrap text-sm text-neutral-900 dark:text-neutral-100">{displayContent(post)}</p>
        </div>
        <DialogFooter>
          <Button variant="secondary" onClick={() => onOpenChange(false)}>
            Close
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
