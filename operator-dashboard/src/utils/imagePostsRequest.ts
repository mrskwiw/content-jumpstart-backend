import type { ImagePostsInput } from '@/api/media';

/**
 * MEDIA-WIZARD-02: the wizard's unresolved image-posts requests, kept until each is
 * resolved (Codex reviews of cbf2fe8, 49ce613, 8d98ffd, fc69a45, 2facc78, 184b60e).
 *
 * Every request is stored with its idempotency key BEFORE it is sent, as its own
 * localStorage record. No write ever reads and rewrites a shared value, so tabs can't
 * drop each other's keys; resolving a request removes only the records holding its
 * key. A retry after a lost response, even after a reload or from another tab,
 * therefore sends the original key, and the server replays the batch it already made.
 *
 * Within a tab, the key this tab sent for a request always wins (it is the one the
 * server may already have). The tab's copy also covers storage that refuses writes,
 * and a removal that storage refused is remembered so the request doesn't come back.
 */
const PREFIX = 'wizard_image_posts_v2:';

export interface StoredImagePostsRequest {
  input: ImagePostsInput;
  key: string;
  /**
   * The user chose "Create it again" for this exact request: every send of it carries
   * `allow_duplicate`. Absent on a fresh request and on records stored before this
   * field existed, both of which mean false.
   */
  allowDuplicate?: boolean;
}

/** Requests this tab sent and hasn't resolved: project → signature → request. */
const sentHere = new Map<string, Map<string, StoredImagePostsRequest>>();
/** Keys resolved on this page whose stored record couldn't be removed. */
const resolvedKeys = new Set<string>();

/** The exact request, as a stable string. */
function signatureOf(input: ImagePostsInput): string {
  return JSON.stringify({
    projectId: input.projectId,
    count: input.count,
    captions: input.captions,
    topics: input.topics ?? [],
  });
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

/** The project's stored records, as [storage name, request], skipping resolved keys. */
function storedRecords(projectId: string): [string, StoredImagePostsRequest][] {
  const out: [string, StoredImagePostsRequest][] = [];
  try {
    const prefix = `${PREFIX}${projectId}:`;
    for (let i = 0; i < localStorage.length; i += 1) {
      const name = localStorage.key(i);
      if (!name || !name.startsWith(prefix)) continue;
      try {
        const parsed: unknown = JSON.parse(localStorage.getItem(name) ?? '');
        if (isStored(parsed) && !resolvedKeys.has(parsed.key)) out.push([name, parsed]);
      } catch {
        // a corrupt record is ignored
      }
    }
  } catch {
    // storage unreadable: only this tab's copy counts
  }
  return out;
}

/**
 * Every unresolved image-posts request for a project: this tab's, plus any stored by
 * an earlier page load or another tab, one entry per key (Codex review of 2123627).
 *
 * @param projectId - The wizard's project
 * @returns The requests
 */
export function pendingImagePostsRequests(projectId: string): StoredImagePostsRequest[] {
  const mine = sentHere.get(projectId) ?? new Map<string, StoredImagePostsRequest>();
  const out = [...mine.values()];
  const seen = new Set(out.map((r) => r.key));
  for (const [, r] of storedRecords(projectId)) {
    if (seen.has(r.key)) continue; // by key: same-input requests from two tabs both show
    seen.add(r.key);
    out.push(r);
  }
  return out;
}

/**
 * Record a request about to be sent and return it with its key: the key this tab
 * already sent for this exact request, else one stored for it, else a new one.
 *
 * @param input - What will be sent
 * @param allowDuplicate - Mark a newly recorded request as a deliberate repeat, so the
 *   choice is stored with it and survives a reload. Ignored when the request already
 *   exists: an existing record keeps whatever it was stored with.
 * @returns The request and the key to send with it
 */
export function imagePostsRequest(
  input: ImagePostsInput,
  allowDuplicate = false,
): StoredImagePostsRequest {
  const sig = signatureOf(input);
  const mine = sentHere.get(input.projectId) ?? new Map<string, StoredImagePostsRequest>();
  const entry =
    mine.get(sig) ??
    storedRecords(input.projectId).find(([, r]) => signatureOf(r.input) === sig)?.[1] ??
    { input, key: newKey(), ...(allowDuplicate ? { allowDuplicate: true } : {}) };
  mine.set(sig, entry);
  sentHere.set(input.projectId, mine);
  try {
    // Named by the key, not the input: two requests never share a record, even for
    // the same input from two tabs (Codex review of 176bd56).
    localStorage.setItem(`${PREFIX}${input.projectId}:${entry.key}`, JSON.stringify(entry));
  } catch {
    // Storage refused: this tab's copy still protects retries on this page.
  }
  return entry;
}

/**
 * Record a deliberate repeat of a request under a brand-new key, always.
 *
 * Unlike {@link imagePostsRequest} this never adopts a key already stored for the same
 * input: another tab's record for it would make "Create it again" replay that tab's
 * batch instead of making a new one (BUGS #294). Other tabs' records are left alone.
 *
 * @param input - What will be sent
 * @returns The request (with `allowDuplicate`) and its new key
 */
export function freshImagePostsRequest(input: ImagePostsInput): StoredImagePostsRequest {
  const entry: StoredImagePostsRequest = { input, key: newKey(), allowDuplicate: true };
  const mine = sentHere.get(input.projectId) ?? new Map<string, StoredImagePostsRequest>();
  mine.set(signatureOf(input), entry);
  sentHere.set(input.projectId, mine);
  try {
    localStorage.setItem(`${PREFIX}${input.projectId}:${entry.key}`, JSON.stringify(entry));
  } catch {
    // Storage refused: this tab's copy still protects retries on this page.
  }
  return entry;
}

/**
 * Forget a request once it has succeeded (or the user dismisses it): every record
 * holding its key. Other requests, including another tab's, are untouched.
 *
 * @param input - The resolved request
 * @param key - Its key; defaults to the key this tab sent for it
 */
export function clearImagePostsRequest(input: ImagePostsInput, key?: string): void {
  const sig = signatureOf(input);
  const mine = sentHere.get(input.projectId);
  const resolved = key ?? mine?.get(sig)?.key;
  // Only this tab's own entry for that key: resolving another tab's same-input
  // request must not drop ours (Codex review of 299c5d3).
  if (mine?.get(sig)?.key === resolved) mine?.delete(sig);
  for (const [name, r] of storedRecords(input.projectId)) {
    const match = resolved ? r.key === resolved : signatureOf(r.input) === sig;
    if (!match) continue;
    try {
      localStorage.removeItem(name);
    } catch {
      resolvedKeys.add(r.key); // couldn't remove it: hide it on this page
    }
  }
}
