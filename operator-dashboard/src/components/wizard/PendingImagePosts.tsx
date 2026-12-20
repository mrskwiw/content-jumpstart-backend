import { useState } from "react";
import { AlertTriangle } from "lucide-react";
import { Button } from "@/components/ui/Button";
import { mediaApi } from "@/api/media";
import { getApiErrorMessage } from "@/utils/apiError";
import {
  clearImagePostsRequest,
  pendingImagePostsRequests,
  type StoredImagePostsRequest,
} from "@/utils/imagePostsRequest";

type DuplicateError = {
  response?: { status?: number; data?: { duplicate_of?: string } };
};

/**
 * Whether the server refused the resend because an identical batch already exists.
 *
 * @param e - The thrown error
 * @returns True for a 409 that names the batch it duplicates
 */
function isAlreadyMade(e: unknown): boolean {
  const err = e as DuplicateError | null;
  return err?.response?.status === 409 && !!err.response?.data?.duplicate_of;
}

export interface PendingImagePostsProps {
  projectId: string;
  /** Called after the image posts exist (so the caller can reload its posts). */
  onDone: () => void;
}

/**
 * MEDIA-WIZARD-02: offers to finish an image-posts request whose outcome is unknown,
 * e.g. after a reload while it was in flight (Codex review of cbf2fe8).
 *
 * Sending it again with its original key is safe: the server replays a batch it
 * already made, so nothing is written or charged twice.
 *
 * @param props - The project and a completion callback
 */
export function PendingImagePosts({
  projectId,
  onDone,
}: PendingImagePostsProps) {
  // One request at a time; each is finished or dismissed on its own.
  const [pending, setPending] = useState<StoredImagePostsRequest | null>(
    () => pendingImagePostsRequests(projectId)[0] ?? null,
  );
  const next = () =>
    setPending(pendingImagePostsRequests(projectId)[0] ?? null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // The notice is about a request that is already resolved, so it is its own status
  // element, never part of the banner for the next unfinished request (BUGS #294).
  const noticeEl = notice ? (
    <div
      role="status"
      className="rounded-md border border-neutral-200 bg-white p-3 text-sm text-neutral-700 dark:border-neutral-700 dark:bg-neutral-900 dark:text-neutral-200"
    >
      {notice}
    </div>
  ) : null;

  if (!pending) return noticeEl;

  const finish = async () => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await mediaApi.createImagePosts(
        pending.input,
        pending.key,
        pending.allowDuplicate === true,
      );
      clearImagePostsRequest(pending.input, pending.key);
      next();
      onDone();
    } catch (e) {
      if (isAlreadyMade(e)) {
        // Another key made (or is making) this batch, and that key keeps its own
        // record; resending this one later could reclaim it and charge again (final
        // review). Forget it and say so.
        clearImagePostsRequest(pending.input, pending.key);
        setNotice(
          "Another request already made these image posts, or is making them now.",
        );
        next();
        onDone();
        return;
      }
      setError(getApiErrorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  const n = pending.input.count;
  return (
    <div className="space-y-2">
      {noticeEl}
      <div
        role="status"
        className="flex flex-wrap items-center gap-3 rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900 dark:border-amber-700 dark:bg-amber-900/20 dark:text-amber-100"
      >
        <AlertTriangle className="h-4 w-4 shrink-0" />
        <span className="flex-1">
          {n} image {n === 1 ? "post" : "posts"} may not have been created.
          Finishing is safe: posts that already exist aren't made or charged
          again.
          {error && (
            <span className="mt-1 block text-red-700 dark:text-red-300">
              {error}
            </span>
          )}
        </span>
        <Button size="sm" onClick={finish} loading={busy}>
          Finish image posts
        </Button>
        <Button
          size="sm"
          variant="secondary"
          onClick={() => {
            clearImagePostsRequest(pending.input, pending.key);
            next();
          }}
        >
          Dismiss
        </Button>
      </div>
    </div>
  );
}
