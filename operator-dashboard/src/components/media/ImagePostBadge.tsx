import { ImageIcon } from 'lucide-react';

/**
 * A small "Image post" badge, shown only for image posts (MEDIA-WIZARD-02).
 *
 * @param props - The post's format
 */
export function ImagePostBadge({ postFormat }: { postFormat?: string | null }) {
  if (postFormat !== 'image') return null;
  return (
    <span className="inline-flex items-center gap-1 rounded-full bg-violet-100 px-2 py-0.5 text-xs font-medium text-violet-800 dark:bg-violet-900/30 dark:text-violet-200">
      <ImageIcon className="h-3 w-3" aria-hidden="true" />
      Image post
    </span>
  );
}
