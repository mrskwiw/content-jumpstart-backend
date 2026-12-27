import { useEffect, useRef, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import { formatDateTime, getPreferredTimeZone } from '@/utils/preferences';
import { Button } from '@/components/ui/Button';
import { Badge, BadgeProps } from '@/components/ui/Badge';
import { Input } from '@/components/ui/Input';
import { Textarea } from '@/components/ui/Textarea';
import { distributionApi, ScheduledPost, ScheduleUpdate } from '@/api/distribution';
import { getApiErrorMessage } from '@/utils/apiError';
import { charCount, DEFAULT_MAX_CHARS, isPastLocalTime, localInputToIso, toLocalInput } from './queueInput';
import { outcomeUnknownText, publishFailureText } from './platformLabels';

const STATUS_VARIANT: Record<string, BadgeProps['variant']> = {
  draft: 'default',
  pending: 'secondary',
  posting: 'warning',
  posted: 'success',
  failed: 'danger',
  canceled: 'default',
};

/** True for the placeholder host older dry-run publishes recorded (it never resolves in a browser). */
function isDryRunUrl(url: string): boolean {
  try {
    return new URL(url).hostname === 'stub.local';
  } catch {
    return false;
  }
}

/** Statuses a post can still be cancelled from (mirrors the server's CANCELABLE_STATUSES). */
const CANCELABLE = new Set(['pending', 'draft', 'failed']);

/** Statuses "Publish now" accepts (mirrors the server's _CLAIMABLE_STATUSES). */
const PUBLISHABLE = new Set(['pending', 'failed']);

interface QueueRowProps {
  post: ScheduledPost;
  /** Per-platform character limits from the server; a missing platform uses the default. */
  limits: Record<string, number>;
  /** Platforms a draft can be moved to. */
  platformOptions: string[];
  platformLabel: (platform: string) => string;
  /**
   * Publish now. A confirmed retry of a post that may already be live passes
   * `acknowledgeUnknown` and the attempt the user saw when the prompt opened (BUGS #354).
   */
  onPublish: (confirmed?: { acknowledgeUnknown: boolean; expectedRetryCount: number }) => void;
  /** This row's "Publish now" request is in flight. */
  publishing: boolean;
  /** The message from a failed "Publish now" for this row. */
  publishError: string | null;
  /** This row is the target of a notification deep link: scroll to it and mark it. */
  highlighted?: boolean;
}

type Mode = 'view' | 'edit' | 'confirmCancel' | 'confirmRetry';

/**
 * One queued post, with its actions: publish now ("Try again" on a failed post, BUGS #351),
 * edit / reschedule (pending and draft),
 * queue a draft, and cancel. Every action is disabled while its request is in flight.
 */
export function QueueRow({
  post,
  limits,
  platformOptions,
  platformLabel,
  onPublish,
  publishing,
  publishError,
  highlighted = false,
}: QueueRowProps) {
  const qc = useQueryClient();
  const rowRef = useRef<HTMLLIElement>(null);

  // Bring a deep-linked row into view once it is on screen.
  useEffect(() => {
    if (highlighted) rowRef.current?.scrollIntoView({ block: 'center' });
  }, [highlighted]);
  const [mode, setMode] = useState<Mode>('view');
  const [queueIt, setQueueIt] = useState(false);
  const [content, setContent] = useState(post.content);
  const [platform, setPlatform] = useState(post.platform);
  const [when, setWhen] = useState(toLocalInput(post.scheduled_for));
  const [askPast, setAskPast] = useState(false);
  // Synchronous guards: a mutation's isPending flips a tick after the click.
  const saving = useRef(false);
  const cancelling = useRef(false);
  // Focus follows the inline cancel confirmation: into it (on the safe "Keep it" choice)
  // when it opens, and back to the "Cancel post" trigger when the user backs out.
  const cancelTriggerRef = useRef<HTMLButtonElement>(null);
  const keepItRef = useRef<HTMLButtonElement>(null);
  const dontPublishRef = useRef<HTMLButtonElement>(null);
  // A failed post that may already be live: retrying could post it twice.
  const mayBeLive = post.status === 'failed' && post.outcome_unknown === true;
  // The attempt the user is confirming: taken when the prompt opens, never from a refetch.
  const [confirmingAttempt, setConfirmingAttempt] = useState<number | null>(null);
  // Another attempt ran while the prompt was open, or the post is no longer a maybe-live
  // failure (another tab published it): their platform check no longer covers it, so the
  // prompt is shown as closed (the row is back to its normal view).
  const shownMode: Mode =
    mode === 'confirmRetry' && (!mayBeLive || confirmingAttempt !== post.retry_count)
      ? 'view'
      : mode;
  const confirmingBefore = useRef(false);
  const backedOut = useRef(false);

  const refresh = () => qc.invalidateQueries({ queryKey: ['queue'] });

  useEffect(() => {
    if (shownMode === 'confirmRetry') dontPublishRef.current?.focus();
    const confirming = mode === 'confirmCancel';
    if (confirming) keepItRef.current?.focus();
    else if (confirmingBefore.current && backedOut.current) cancelTriggerRef.current?.focus();
    if (!confirming) backedOut.current = false;
    confirmingBefore.current = confirming;
  }, [mode, shownMode]);

  /** Closes the confirmation without cancelling and sends focus back to the trigger. */
  const keepPost = () => {
    backedOut.current = true;
    setMode('view');
  };

  const cancel = useMutation({
    mutationFn: () => distributionApi.cancelScheduled(post.id),
    onSuccess: () => {
      toast.success('Post cancelled. It will not be published.');
      setMode('view');
      void refresh();
    },
    // A 409 means it went out (or was cancelled) meanwhile; reload so the row says so.
    onError: () => void refresh(),
    onSettled: () => {
      cancelling.current = false;
    },
  });

  const save = useMutation({
    mutationFn: (body: ScheduleUpdate) => distributionApi.updateScheduled(post.id, body),
    onSuccess: (updated) => {
      // A draft moving into the queue is "queued"; saving edits to an existing post is "updated".
      toast.success(post.status === 'draft' && updated.status === 'pending' ? 'Post queued' : 'Post updated');
      setMode('view');
      setAskPast(false);
      void refresh();
    },
    onError: () => void refresh(),
    onSettled: () => {
      saving.current = false;
    },
  });

  const limit = limits[platform] ?? DEFAULT_MAX_CHARS;
  const count = charCount(content);
  const overLimit = count > limit;
  const isDraft = post.status === 'draft';
  const editable = post.status === 'pending' || isDraft;

  const startEdit = (queue: boolean) => {
    setContent(post.content);
    setPlatform(post.platform);
    setWhen(toLocalInput(post.scheduled_for));
    setQueueIt(queue);
    setAskPast(false);
    save.reset();
    setMode('edit');
  };

  const submit = (allowPast: boolean) => {
    if (saving.current) return;
    const body: ScheduleUpdate = {};
    if (content !== post.content) body.content = content;
    if (platform !== post.platform) body.platform = platform;
    if (when && when !== toLocalInput(post.scheduled_for)) {
      // The field is wall-clock time in the preferred zone, the zone the row displays.
      const iso = localInputToIso(when);
      if (iso) body.scheduled_for = iso;
    }
    if (queueIt) body.queue = true;
    if (allowPast) body.allow_past = true;
    saving.current = true;
    save.mutate(body);
  };

  const onSave = () => {
    const willBePending = queueIt || post.status === 'pending';
    if (willBePending && !askPast && isPastLocalTime(when)) {
      setAskPast(true);
      return;
    }
    submit(askPast);
  };

  return (
    <li
      ref={rowRef}
      data-highlighted={highlighted ? 'true' : 'false'}
      className={
        highlighted
          ? 'rounded-md bg-primary-50 px-2 py-3 ring-2 ring-primary-400 dark:bg-primary-900/20 dark:ring-primary-500'
          : 'py-3'
      }
    >
      <div className="flex items-start justify-between gap-4">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <Badge variant={STATUS_VARIANT[post.status] ?? 'default'}>{post.status}</Badge>
            <span className="text-xs font-medium uppercase text-slate-500">{post.platform}</span>
            {isDraft ? (
              <span className="text-xs text-slate-500">Not scheduled</span>
            ) : post.status === 'posted' && post.posted_at ? (
              // A published post shows when it went out, not the (maybe future) time it was booked for.
              <span className="text-xs text-slate-400">Posted {formatDateTime(post.posted_at)}</span>
            ) : (
              <span className="text-xs text-slate-400">{formatDateTime(post.scheduled_for)}</span>
            )}
            {post.will_disclose && <Badge variant="default">AI-labelled</Badge>}
          </div>
          <p className="mt-1 whitespace-pre-wrap break-words [overflow-wrap:anywhere] text-sm text-slate-700 dark:text-slate-300">
            {post.content}
          </p>
          {post.status === 'failed' && (
            <p className="mt-1 text-xs text-red-600 dark:text-red-400">
              {mayBeLive ? outcomeUnknownText(post.platform) : publishFailureText(post.platform)}
            </p>
          )}
          {publishError && (
            <p role="alert" className="mt-1 text-xs text-red-600 dark:text-red-400">
              {publishError}
            </p>
          )}
          {cancel.isError && (
            <p role="alert" className="mt-1 text-xs text-red-600 dark:text-red-400">
              {getApiErrorMessage(cancel.error)}
            </p>
          )}
          {post.platform_url && isDryRunUrl(post.platform_url) && (
            <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
              Dry run: nothing was published, so there is no live post to open.
            </p>
          )}
          {post.platform_url && !isDryRunUrl(post.platform_url) && (
            <a
              href={post.platform_url}
              target="_blank"
              rel="noreferrer"
              className="mt-1 inline-block text-xs text-blue-600 hover:underline dark:text-blue-400"
            >
              View published post →
            </a>
          )}
        </div>
        {shownMode === 'view' && (
          <div className="flex shrink-0 flex-wrap justify-end gap-2">
            {PUBLISHABLE.has(post.status) && (
              <Button
                size="sm"
                variant="secondary"
                disabled={publishing}
                loading={publishing}
                onClick={
                  mayBeLive
                    ? () => {
                        setConfirmingAttempt(post.retry_count);
                        setMode('confirmRetry');
                      }
                    : () => onPublish()
                }
              >
                {post.status === 'failed' ? 'Try again' : 'Publish now'}
              </Button>
            )}
            {isDraft && (
              <Button size="sm" onClick={() => startEdit(true)}>
                Add to queue
              </Button>
            )}
            {editable && (
              <Button size="sm" variant="outline" onClick={() => startEdit(false)}>
                Edit
              </Button>
            )}
            {CANCELABLE.has(post.status) && (
              <Button
                ref={cancelTriggerRef}
                size="sm"
                variant="ghost"
                onClick={() => setMode('confirmCancel')}
              >
                Cancel post
              </Button>
            )}
          </div>
        )}
      </div>

      {shownMode === 'confirmCancel' && (
        <div
          role="alert"
          onKeyDown={(e) => {
            if (e.key === 'Escape') keepPost();
          }}
          className="mt-2 flex items-center gap-2 rounded-md border border-amber-300 bg-amber-50 p-2 text-sm text-amber-900 dark:border-amber-700 dark:bg-amber-900/20 dark:text-amber-100"
        >
          <span className="flex-1">Cancel this post? It will not be published.</span>
          <Button
            size="sm"
            variant="danger"
            loading={cancel.isPending}
            onClick={() => {
              if (cancelling.current) return;
              cancelling.current = true;
              cancel.mutate();
            }}
          >
            Yes, cancel it
          </Button>
          <Button ref={keepItRef} size="sm" variant="secondary" onClick={keepPost}>
            Keep it
          </Button>
        </div>
      )}

      {shownMode === 'confirmRetry' && (
        <div
          role="alert"
          onKeyDown={(e) => {
            if (e.key === 'Escape') setMode('view');
          }}
          className="mt-2 flex items-center gap-2 rounded-md border border-amber-300 bg-amber-50 p-2 text-sm text-amber-900 dark:border-amber-700 dark:bg-amber-900/20 dark:text-amber-100"
        >
          <span className="flex-1">
            Did you check {platformLabel(post.platform)}? If the post is already there, publishing
            again posts it twice.
          </span>
          <Button
            size="sm"
            variant="danger"
            loading={publishing}
            onClick={() => {
              setMode('view');
              if (confirmingAttempt === null) return;
              onPublish({ acknowledgeUnknown: true, expectedRetryCount: confirmingAttempt });
            }}
          >
            Publish again
          </Button>
          <Button ref={dontPublishRef} size="sm" variant="secondary" onClick={() => setMode('view')}>
            Don&apos;t publish
          </Button>
        </div>
      )}

      {shownMode === 'edit' && (
        <form
          className="mt-3 space-y-3 rounded-md border border-neutral-200 p-3 dark:border-neutral-700"
          aria-label={`Edit post ${post.id}`}
          onSubmit={(e) => {
            e.preventDefault();
            onSave();
          }}
        >
          {isDraft && (
            <label className="block text-sm">
              <span className="mb-1 block font-medium text-slate-700 dark:text-slate-300">
                Platform
              </span>
              <select
                className="w-full rounded-md border border-neutral-300 bg-white px-3 py-2 text-sm dark:border-neutral-600 dark:bg-neutral-900"
                value={platform}
                onChange={(e) => setPlatform(e.target.value)}
              >
                {[...new Set([post.platform, ...platformOptions])].map((p) => (
                  <option key={p} value={p}>
                    {platformLabel(p)}
                  </option>
                ))}
              </select>
            </label>
          )}
          <label className="block text-sm">
            <span className="mb-1 block font-medium text-slate-700 dark:text-slate-300">
              Scheduled for{' '}
              <span className="font-normal text-slate-400">({getPreferredTimeZone()})</span>
            </span>
            <Input
              type="datetime-local"
              value={when}
              onChange={(e) => {
                setWhen(e.target.value);
                setAskPast(false);
              }}
            />
          </label>
          <label className="block text-sm">
            <span className="mb-1 block font-medium text-slate-700 dark:text-slate-300">
              Content
            </span>
            <Textarea
              rows={4}
              value={content}
              onChange={(e) => setContent(e.target.value)}
              aria-invalid={overLimit || undefined}
            />
          </label>
          <p
            aria-live="polite"
            className={`text-xs ${overLimit ? 'text-red-600 dark:text-red-400' : 'text-slate-500'}`}
          >
            {count} / {limit} characters
          </p>
          {askPast && (
            <div
              role="alert"
              className="rounded-md border border-amber-300 bg-amber-50 p-2 text-sm text-amber-900 dark:border-amber-700 dark:bg-amber-900/20 dark:text-amber-100"
            >
              <p>That time has passed, so the post will publish within a minute.</p>
              <div className="mt-2 flex gap-2">
                <Button type="button" size="sm" onClick={() => submit(true)}>
                  Publish it now
                </Button>
                <Button type="button" size="sm" variant="secondary" onClick={() => setAskPast(false)}>
                  Change time
                </Button>
              </div>
            </div>
          )}
          {save.isError && (
            <p role="alert" className="text-sm text-red-600 dark:text-red-400">
              {getApiErrorMessage(save.error)}
            </p>
          )}
          <div className="flex gap-2">
            <Button
              type="submit"
              size="sm"
              loading={save.isPending}
              disabled={overLimit || content.trim().length === 0 || askPast}
            >
              {queueIt ? 'Add to queue' : 'Save changes'}
            </Button>
            <Button type="button" size="sm" variant="secondary" onClick={() => setMode('view')}>
              Discard
            </Button>
          </div>
        </form>
      )}
    </li>
  );
}
