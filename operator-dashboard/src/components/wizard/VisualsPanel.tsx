import { Card, CardContent } from '@/components/ui/Card';
import { Button } from '@/components/ui/Button';
import { VisualComposer, type ComposerPost } from '@/components/media/VisualComposer';
import type { PostDraft } from '@/types/domain';

export interface VisualsPanelProps {
  posts: PostDraft[];
  /** Go to Export without making images. */
  onSkip: () => void;
  /** Go to Export; images keep rendering in the background. */
  onContinue: () => void;
}

/** True for the [ERROR:…] stubs the generator saves when every QA retry failed. */
function isPlaceholder(p: PostDraft): boolean {
  const flagged = (p as PostDraft & { isPlaceholder?: boolean | null }).isPlaceholder === true;
  return flagged || (p.content ?? '').trim().startsWith('[ERROR');
}

/**
 * MEDIA-WIZARD-01 step 7: the optional Visuals step between Quality Gate and Export.
 *
 * All the logic lives in VisualComposer; this only picks the posts (approved ones
 * preselected, placeholders left out) and offers Skip / Continue.
 *
 * @param props - The project's posts and the two ways forward
 */
export function VisualsPanel({ posts, onSkip, onContinue }: VisualsPanelProps) {
  const usable = posts.filter((p) => !isPlaceholder(p));
  const composerPosts: ComposerPost[] = usable.map((p) => ({
    id: p.id,
    content: p.content,
    targetPlatform: p.targetPlatform ?? null,
  }));
  const preselectedIds = usable.filter((p) => p.status === 'approved').map((p) => p.id);

  return (
    <div className="space-y-4">
      <Card>
        <CardContent className="space-y-4 p-6">
          <div>
            <h2 className="text-lg font-semibold text-neutral-900 dark:text-neutral-100">
              Visuals <span className="text-sm font-normal text-neutral-500">(optional)</span>
            </h2>
            <p className="text-sm text-neutral-600 dark:text-neutral-400">
              Make an image for each post from its text and the client's brand. Images render in
              the background, so you can continue to Export at any time.
            </p>
          </div>
          <VisualComposer posts={composerPosts} preselectedIds={preselectedIds} />
        </CardContent>
      </Card>
      <div className="flex justify-end gap-2">
        <Button variant="secondary" onClick={onSkip}>
          Skip visuals
        </Button>
        <Button onClick={onContinue}>Continue to Export</Button>
      </div>
    </div>
  );
}
