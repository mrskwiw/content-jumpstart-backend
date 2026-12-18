import type { ImagePostsInput } from '@/api/media';

/**
 * MEDIA-WIZARD-02: the wizard's image-posts request, kept in localStorage until it is
 * resolved (Codex review of cbf2fe8).
 *
 * The request is stored with its idempotency key BEFORE it is sent. If the response
 * is lost (network drop, reload, closed tab), the next attempt sends the same key, so
 * the server replays the batch it already made instead of writing and charging again.
 */
const PREFIX = 'wizard_image_posts_v1:';

// Overrides for projects whose last storage write or removal FAILED (private mode,
// quota): this page's value wins there, so a stale stored entry can't come back
// (null is a cleared request). Everywhere else storage is read live, so a request
// another tab stored is seen too (Codex reviews of 49ce613, 8d98ffd, fc69a45).
const overrides = new Map<string, StoredImagePostsRequest | null>();

export interface StoredImagePostsRequest {
  input: ImagePostsInput;
  key: string;
}

/** A fresh idempotency key (8-64 chars of [A-Za-z0-9_-], as the server requires). */
function newKey(): string {
  const c = globalThis.crypto as Crypto | undefined;
  if (c?.randomUUID) return c.randomUUID();
  return `k${Date.now().toString(36)}${Math.random().toString(36).slice(2, 12)}`;
}

function isStored(v: unknown): v is StoredImagePostsRequest {
  const s = v as Partial<StoredImagePostsRequest> | null;
  return (
    !!s &&
    typeof s.key === 'string' &&
    !!s.input &&
    typeof s.input.projectId === 'string' &&
    typeof s.input.count === 'number'
  );
}

/**
 * The unfinished image-posts request for a project, if any.
 *
 * @param projectId - The wizard's project
 * @returns The stored request, or null (none, or unreadable)
 */
export function pendingImagePostsRequest(projectId: string): StoredImagePostsRequest | null {
  if (overrides.has(projectId)) return overrides.get(projectId) ?? null;
  try {
    const raw = localStorage.getItem(PREFIX + projectId);
    if (!raw) return null;
    const parsed: unknown = JSON.parse(raw);
    return isStored(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

/**
 * Record a request about to be sent and return it with its key: the stored key when
 * the same request is already pending, otherwise a new one.
 *
 * @param input - What will be sent
 * @returns The request and the key to send with it
 */
export function imagePostsRequest(input: ImagePostsInput): StoredImagePostsRequest {
  const pending = pendingImagePostsRequest(input.projectId);
  const entry =
    pending && JSON.stringify(pending.input) === JSON.stringify(input)
      ? pending
      : { input, key: newKey() };
  // Written through every time; on failure this page's copy takes over.
  try {
    localStorage.setItem(PREFIX + input.projectId, JSON.stringify(entry));
    overrides.delete(input.projectId);
  } catch {
    overrides.set(input.projectId, entry);
  }
  return entry;
}

/**
 * Forget a project's request once it has succeeded (or the user dismisses it).
 *
 * @param projectId - The wizard's project
 */
export function clearImagePostsRequest(projectId: string): void {
  try {
    localStorage.removeItem(PREFIX + projectId);
    overrides.delete(projectId);
  } catch {
    overrides.set(projectId, null); // couldn't remove it: hide it on this page
  }
}
