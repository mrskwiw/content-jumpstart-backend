import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { ImageIcon } from 'lucide-react';
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Button } from '@/components/ui/Button';
import { VisualComposer } from '@/components/media/VisualComposer';
import { mediaApi } from '@/api/media';

export interface PostVisualButtonProps {
  post: {
    id: string;
    content: string;
    targetPlatform?: string | null;
    mediaAssetId?: string | null;
    imageAltText?: string | null;
  };
}

/**
 * MEDIA-WIZARD-01 step 8: a post card's visual: its thumbnail (when it has one) and an
 * "Add visual" / "Change visual" action that opens the composer for this one post.
 *
 * @param props - The post (id, text, platform, current visual)
 */
export function PostVisualButton({ post }: PostVisualButtonProps) {
  const [open, setOpen] = useState(false);
  const [broken, setBroken] = useState(false);
  const assetId = post.mediaAssetId ?? null;

  const thumb = useQuery({
    queryKey: ['media', 'asset-url', assetId],
    queryFn: () => mediaApi.assetUrl(assetId as string),
    enabled: !!assetId,
    // Signed URLs are short-lived; refetch well before they expire.
    staleTime: 5 * 60 * 1000,
  });

  return (
    <div className="flex items-center gap-2">
      {assetId && thumb.data && !broken && (
        <img
          src={thumb.data}
          alt="Post visual"
          onError={() => setBroken(true)}
          className="h-10 w-10 rounded border border-neutral-200 object-cover dark:border-neutral-700"
        />
      )}
      <button
        type="button"
        onClick={() => setOpen(true)}
        className="inline-flex items-center gap-1 text-xs text-primary-600 hover:text-primary-700 dark:text-primary-400 dark:hover:text-primary-300"
      >
        <ImageIcon className="h-3 w-3" />
        {assetId ? 'Change visual' : 'Add visual'}
      </button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{assetId ? 'Change visual' : 'Add visual'}</DialogTitle>
          </DialogHeader>
          <VisualComposer
            posts={[
              {
                id: post.id,
                content: post.content,
                targetPlatform: post.targetPlatform ?? null,
                imageAltText: post.imageAltText ?? null,
              },
            ]}
          />
          <DialogFooter>
            <Button variant="secondary" onClick={() => setOpen(false)}>
              Done
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
