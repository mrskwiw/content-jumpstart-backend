/**
 * Pure helpers for the ContentReview page (kept out of the component file so React Fast
 * Refresh works — a component module must only export components).
 */
import { postsApi } from '@/api/posts';
import { getHttpStatus } from '@/api/errors';
import { creditsPerPost } from '@/config/pricing';
import { getApiErrorMessage } from '@/utils/apiError';

/** A post as the Content Review page shows it: the list item plus its project/client names. */
export interface PostWithContext {
  id: string;
  content: string;
  projectId: string;
  projectName?: string;
  clientName?: string;
  platform?: string;
  templateId?: string | null;
  wordCount?: number;
  status?: string;
  // Team review/approval state (COLLAB-01): 'pending' | 'approved' | 'rejected', or null when
  // the post was never submitted for review. Comes from the batched posts-list payload.
  approvalStatus?: string | null;
  // MEDIA-WIZARD-02: 'image' for an image post.
  postFormat?: string | null;
  createdAt?: string;
  isEditing?: boolean;
  // MEDIA-WIZARD-01: the chosen visual (a media asset id), or null.
  mediaAssetId?: string | null;
  imageAltText?: string | null;
}

/** The status filter tabs on the Content Review page. */
export type StatusFilter = 'all' | 'pending' | 'approved' | 'flagged' | 'archived';

// A compact badge for a post's team-review state (COLLAB-01), or null when it was never
// submitted for review (so an unreviewed post isn't implied to have been reviewed).
export function approvalBadge(status?: string | null): { label: string; cls: string } | null {
  switch (status) {
    case 'approved':
      return { label: 'Review: approved', cls: 'bg-emerald-100 text-emerald-700 dark:bg-emerald-900/30 dark:text-emerald-300' };
    case 'pending':
      return { label: 'Review: pending', cls: 'bg-amber-100 text-amber-700 dark:bg-amber-900/30 dark:text-amber-300' };
    case 'rejected':
      return { label: 'Review: rejected', cls: 'bg-red-100 text-red-700 dark:bg-red-900/30 dark:text-red-300' };
    default:
      return null;
  }
}

/**
 * Approves posts through `PATCH /api/posts/{id}` with `approve_override` (clears the QA flags
 * and forces status "approved"). The backend requires `content`, so each post's current
 * content is resent unchanged. Posts already `approved` are skipped (no request).
 *
 * @param posts - The posts to approve.
 * @returns How many approvals succeeded and how many failed.
 */
export async function approvePosts(posts: PostWithContext[]): Promise<{ ok: number; failed: number }> {
  const toApprove = posts.filter(post => post.status !== 'approved');
  const results = await Promise.allSettled(
    toApprove.map(post => postsApi.update(post.id, { content: post.content, approve_override: true }))
  );
  const ok = results.filter(r => r.status === 'fulfilled').length;
  return { ok, failed: results.length - ok };
}

/**
 * The toast text for an approval batch.
 *
 * @param result - Counts from {@link approvePosts}.
 * @returns `N approved`, or `N approved, M failed` when any failed.
 */
export function approvalSummary(result: { ok: number; failed: number }): string {
  return result.failed > 0
    ? `${result.ok} approved, ${result.failed} failed`
    : `${result.ok} approved`;
}

/**
 * Groups posts by project — `POST /api/generator/regenerate` takes one project per call.
 * Post ids inside a group are sorted so the request is deterministic.
 *
 * @param posts - The posts to regenerate.
 * @returns Project id → that project's posts.
 */
export function groupByProject(posts: PostWithContext[]): Map<string, PostWithContext[]> {
  const groups = new Map<string, PostWithContext[]>();
  for (const post of posts) {
    groups.set(post.projectId, [...(groups.get(post.projectId) ?? []), post]);
  }
  for (const [projectId, group] of groups) {
    groups.set(projectId, [...group].sort((a, b) => (a.id < b.id ? -1 : a.id > b.id ? 1 : 0)));
  }
  return groups;
}

/**
 * Credits a regeneration will charge, mirroring the backend: each per-project call bills
 * `count × per-post rate`, at the rate of the platform of the post with the lowest id
 * (`_regeneration_platform` + `_generation_credit_cost` in backend/routers/generator.py).
 * The per-post rate comes from `creditsPerPost` in config/pricing.ts — the same source the
 * wizard and the single-post regenerate dialog use.
 *
 * @param posts - The posts to regenerate.
 * @returns The total credits for all per-project calls.
 */
export function regenerationCost(posts: PostWithContext[]): number {
  let total = 0;
  for (const group of groupByProject(posts).values()) {
    total += group.length * creditsPerPost(group[0]?.platform);
  }
  return total;
}

/**
 * Maps a failed review action to a user-facing message. 429 gets the shared rate-limit text;
 * 400/402/409 carry server-written explanations (unsafe content, insufficient credits, a
 * regeneration already running); anything else gets the fallback, never raw error text.
 *
 * @param error - Anything thrown by the API call.
 * @param fallback - Message for errors without a more specific mapping.
 * @returns A user-facing message.
 */
export function reviewActionError(error: unknown, fallback: string): string {
  const status = getHttpStatus(error);
  if (status === 429) return 'Too many requests — try again shortly';
  if (status === 400 || status === 402 || status === 409) return getApiErrorMessage(error, fallback);
  if (status === 403) return 'You do not have permission to do that.';
  if (status === 404) return 'This post no longer exists. Refresh the page.';
  return fallback;
}

/**
 * The toast for a failed regenerate request: what failed AND what is known about the credits.
 *
 * A 4xx is rejected up front (e.g. 402/429), so nothing was charged. Past that the server
 * refunds a failed run itself, but the refund can be uncertain and its error body carries no
 * machine-readable refund outcome, so a refund is never asserted. A 502/504 or a network
 * error may even leave the handler still running with the charge standing.
 *
 * @param error - What the regenerate request rejected with.
 * @param earlierChargesStand - True when another project in the same batch was already regenerated.
 * @returns A user-facing message.
 */
export function regenerateFailureMessage(error: unknown, earlierChargesStand = false): string {
  const status = getHttpStatus(error);
  if (status !== undefined && status >= 400 && status < 500) {
    const reason = reviewActionError(error, 'Could not regenerate the posts.');
    // An earlier project in the same batch was charged and kept: only claim "no charge"
    // when nothing was charged at all.
    return earlierChargesStand ? reason : `${reason.replace(/[.!]?$/, '.')} No credits were charged.`;
  }
  if (status === undefined || status === 502 || status === 504) {
    return "We couldn't confirm whether regeneration finished. Check the post and your credit balance before retrying.";
  }
  return 'Regeneration failed. If credits were charged, check your balance — failed runs are normally refunded.';
}

/**
 * The results-count line above the posts, worded for the active status filter (issue-064).
 *
 * @param count - Posts shown.
 * @param statusFilter - The active status tab.
 * @returns e.g. `Showing 3 approved posts`.
 */
export function resultsCountLabel(count: number, statusFilter: StatusFilter): string {
  const noun = count === 1 ? 'post' : 'posts';
  if (statusFilter === 'all') return `Showing ${count} ${noun} needing review`;
  return `Showing ${count} ${statusFilter} ${noun}`;
}
