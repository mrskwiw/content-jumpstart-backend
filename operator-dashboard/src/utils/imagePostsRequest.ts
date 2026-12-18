import type { ImagePostsInput } from '@/api/media';

/**
 * MEDIA-WIZARD-02: the wizard's unresolved image-posts requests, kept until each is
 * resolved (Codex reviews of cbf2fe8, 49ce613, 8d98ffd, fc69a45, 2facc78).
 *
 * Every request is stored with its idempotency key BEFORE it is sent, under its own
 * signature (the exact input), never under one entry per project: two requests, in
 * one tab or two, can't overwrite each other's key. Resolving a request removes only
 * that request. So a retry after a lost response, even after a reload or from another
 * tab, sends the original key and the server replays the batch it already made.
 *
 * Within a tab, the key this tab sent for a signature always wins (it is the one the
 * server may already have). The tab's copy also covers storage that refuses writes.
 */
const PREFIX = 'wizard_image_posts_v2:';

export interface StoredImagePostsRequest {
  input: ImagePostsInput;
  key: string;
}

type Entries = Record<string, StoredImagePostsRequest>;

/** Requests this tab sent and hasn't resolved, by project then signature. */
const sentHere = new Map<string, Entries>();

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

/** The project's stored requests (empty when none or unreadable). */
function readStored(projectId: string): Entries {
  try {
    const raw = localStorage.getItem(PREFIX + projectId);
    if (!raw) return {};
    const parsed = JSON.parse(raw) as unknown;
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {};
    const out: Entries = {};
    for (const [sig, entry] of Object.entries(parsed as Record<string, unknown>)) {
      if (isStored(entry)) out[sig] = entry;
    }
    return out;
  } catch {
    return {};
  }
}

/** Apply one change to the stored set; false when storage refused it. */
function updateStored(projectId: string, change: (entries: Entries) => void): boolean {
  try {
    const entries = readStored(projectId);
    change(entries);
    if (Object.keys(entries).length === 0) localStorage.removeItem(PREFIX + projectId);
    else localStorage.setItem(PREFIX + projectId, JSON.stringify(entries));
    return true;
  } catch {
    return false;
  }
}

/**
 * Every unresolved image-posts request for a project: this tab's, then any stored
 * (by an earlier page load or another tab). This tab's key wins for a shared signature.
 *
 * @param projectId - The wizard's project
 * @returns The requests, oldest first as stored
 */
export function pendingImagePostsRequests(projectId: string): StoredImagePostsRequest[] {
  const merged: Entries = { ...readStored(projectId), ...(sentHere.get(projectId) ?? {}) };
  return Object.values(merged);
}

/**
 * Record a request about to be sent and return it with its key: the key already
 * recorded for this exact request (this tab's first, then storage's), or a new one.
 *
 * @param input - What will be sent
 * @returns The request and the key to send with it
 */
export function imagePostsRequest(input: ImagePostsInput): StoredImagePostsRequest {
  const sig = signatureOf(input);
  const mine = sentHere.get(input.projectId) ?? {};
  const entry = mine[sig] ?? readStored(input.projectId)[sig] ?? { input, key: newKey() };
  sentHere.set(input.projectId, { ...mine, [sig]: entry });
  updateStored(input.projectId, (entries) => {
    entries[sig] = entry;
  });
  return entry;
}

/**
 * Forget one request once it has succeeded (or the user dismisses it). Other
 * requests for the project are untouched.
 *
 * @param input - The resolved request
 */
export function clearImagePostsRequest(input: ImagePostsInput): void {
  const sig = signatureOf(input);
  const mine = { ...(sentHere.get(input.projectId) ?? {}) };
  delete mine[sig];
  sentHere.set(input.projectId, mine);
  updateStored(input.projectId, (entries) => {
    delete entries[sig];
  });
}
