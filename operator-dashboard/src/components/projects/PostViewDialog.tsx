import { useEffect } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Loader2 } from 'lucide-react';
import { postsApi } from '@/api/posts';
import { PostEditor } from '@/components/deliverables/PostEditor';
import { invalidatePostQueries } from '@/utils/postQueries';

interface PostViewDialogProps {
  /** The post to show; the dialog fetches the full record itself. */
  postId: string;
  /** 1-based position among the posts the caller lists, for the editor header. */
  index: number;
  /** How many posts the caller lists. */
  total: number;
  onClose: () => void;
}

/**
 * Modal viewer/editor for one post, opened from the project Content tab's "View".
 *
 * Reuses the Deliverables `PostEditor`. Saving PATCHes the post and refreshes
 * every cached post view so the Content tab shows the new text immediately.
 *
 * @param props - The post id, its position in the list, and a close callback
 * @returns The dialog element
 */
export function PostViewDialog({ postId, index, total, onClose }: PostViewDialogProps) {
  const queryClient = useQueryClient();

  const { data: post, isError } = useQuery({
    queryKey: ['post', postId],
    queryFn: () => postsApi.get(postId),
    staleTime: 0,
  });

  const save = useMutation({
    mutationFn: ({ content, approveOverride }: { content: string; approveOverride?: boolean }) =>
      postsApi.update(postId, { content, approve_override: approveOverride }),
    onSuccess: async () => {
      await invalidatePostQueries(queryClient);
      onClose();
    },
  });

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [onClose]);

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
      onClick={onClose}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Post"
        className="flex h-[85vh] w-full max-w-3xl flex-col overflow-hidden rounded-lg bg-white shadow-xl dark:bg-neutral-900"
        onClick={(e) => e.stopPropagation()}
      >
        {isError ? (
          <p className="p-6 text-sm text-red-600">Failed to load this post.</p>
        ) : !post ? (
          <div className="flex h-full items-center justify-center">
            <Loader2 className="h-8 w-8 animate-spin text-slate-400" />
          </div>
        ) : (
          <PostEditor
            post={post}
            currentIndex={index}
            totalPosts={total}
            onSave={(content, approveOverride) => save.mutateAsync({ content, approveOverride })}
            onCancel={onClose}
          />
        )}
      </div>
    </div>
  );
}
