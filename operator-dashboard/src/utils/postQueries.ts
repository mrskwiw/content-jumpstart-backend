import type { QueryClient } from '@tanstack/react-query';

/**
 * Refresh every cached view of a post after it was edited.
 *
 * A post is shown by several independent queries: the shared `['posts']` lists
 * (project Content tab, Content Review, Client Detail, Wizard), the single-post
 * `['post', id]` fetch, and each deliverable's `['deliverable-details', id]`
 * snapshot of its posts. Invalidating only one leaves the others showing the
 * pre-edit text (BUGS #304).
 *
 * @param queryClient - The app's React Query client
 * @returns A promise that settles when the active refetches finish
 */
export function invalidatePostQueries(queryClient: QueryClient): Promise<unknown> {
  return Promise.all([
    queryClient.invalidateQueries({ queryKey: ['posts'] }),
    queryClient.invalidateQueries({ queryKey: ['post'] }),
    queryClient.invalidateQueries({ queryKey: ['deliverable-details'] }),
  ]);
}
