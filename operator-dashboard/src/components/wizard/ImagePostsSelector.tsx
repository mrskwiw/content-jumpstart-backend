import { useEffect } from 'react';
import { useQuery } from '@tanstack/react-query';
import { ImageIcon } from 'lucide-react';
import { mediaApi } from '@/api/media';
import {
  CREDITS_PER_IMAGE_CAPTION,
  CREDITS_PER_IMAGE_DEFAULT,
  MAX_IMAGE_POSTS,
} from '@/config/pricing';

/** How many image posts to make, and whether Claude writes their captions. */
export interface ImagePostsChoice {
  count: number;
  captions: boolean;
}

export interface ImagePostsSelectorProps {
  value: ImagePostsChoice;
  onChange: (next: ImagePostsChoice) => void;
}

/**
 * Clamp a typed count to 0..MAX_IMAGE_POSTS; anything unreadable is 0.
 *
 * @param raw - The input's value
 * @returns A whole number in range
 */
function clampCount(raw: string): number {
  const n = Math.floor(Number(raw));
  if (!Number.isFinite(n) || n < 0) return 0;
  return Math.min(n, MAX_IMAGE_POSTS);
}

/**
 * MEDIA-WIZARD-02: the "Image posts" card on the templates page.
 *
 * Image posts are a post type whose content is an image. Captions are optional and
 * cost the microblog rate each; the images are made (and charged) in the Visuals
 * step. When this workspace can't make images, the card says "coming soon" and
 * holds the count at 0.
 *
 * @param props - The current choice and a change callback
 */
export function ImagePostsSelector({ value, onChange }: ImagePostsSelectorProps) {
  const pipelines = useQuery({ queryKey: ['media', 'pipelines'], queryFn: mediaApi.pipelines });
  const availability = pipelines.data?.availability?.gen_image;
  const unavailable = pipelines.isSuccess && availability?.available !== true;
  const imageCredits = pipelines.data?.image_credits ?? CREDITS_PER_IMAGE_DEFAULT;

  // A count chosen before (e.g. restored from a saved wizard) can't stand when
  // images aren't available here.
  useEffect(() => {
    if (unavailable && value.count !== 0) onChange({ ...value, count: 0 });
  }, [unavailable, value, onChange]);

  const box =
    'rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-4';

  if (unavailable) {
    return (
      <section aria-label="Image posts" className={`${box} flex items-start gap-3 text-sm`}>
        <ImageIcon className="mt-0.5 h-5 w-5 shrink-0 text-neutral-400" />
        <div>
          <p className="font-medium text-neutral-800 dark:text-neutral-200">Image posts: coming soon</p>
          <p className="mt-1 text-neutral-600 dark:text-neutral-400">
            {availability?.reason ?? 'Image generation is not set up on this workspace yet.'}
          </p>
        </div>
      </section>
    );
  }

  const { count, captions } = value;
  return (
    <section aria-label="Image posts" className={`${box} space-y-3`}>
      <div className="flex items-start gap-3">
        <ImageIcon className="mt-0.5 h-5 w-5 shrink-0 text-primary-600 dark:text-primary-400" />
        <div className="flex-1">
          <h3 className="text-sm font-semibold text-neutral-900 dark:text-neutral-100">Image posts</h3>
          <p className="text-xs text-neutral-600 dark:text-neutral-400">
            Posts whose content is an image, for Instagram, Pinterest and other visual feeds. You
            choose each image in the Visuals step.
          </p>
        </div>
        <label className="flex items-center gap-2 text-sm text-neutral-700 dark:text-neutral-300">
          <span className="sr-only">Image posts</span>
          <input
            type="number"
            min={0}
            max={MAX_IMAGE_POSTS}
            value={count}
            disabled={pipelines.isLoading}
            onChange={(e) => onChange({ count: clampCount(e.target.value), captions })}
            className="w-20 rounded-md border border-neutral-300 px-2 py-1 text-right dark:border-neutral-600 dark:bg-neutral-800"
          />
        </label>
      </div>
      <label className="flex items-center gap-2 text-sm text-neutral-700 dark:text-neutral-300">
        <input
          type="checkbox"
          checked={captions}
          onChange={(e) => onChange({ count, captions: e.target.checked })}
        />
        Write captions with AI (+{CREDITS_PER_IMAGE_CAPTION} credits each)
      </label>
      {count > 0 && (
        <div className="space-y-0.5 text-xs text-neutral-600 dark:text-neutral-400">
          <p>
            {captions
              ? `Captions: ${count} × ${CREDITS_PER_IMAGE_CAPTION} = ${count * CREDITS_PER_IMAGE_CAPTION} credits now`
              : 'No caption charge: captions start empty and you can write them in Content Review.'}
          </p>
          <p>
            Images: {count} × {imageCredits} = {count * imageCredits} credits, charged when you make
            them in Visuals
          </p>
        </div>
      )}
    </section>
  );
}
