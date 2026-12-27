import { useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';
import { useSearchParams } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/Card';
import { Button } from '@/components/ui/Button';
import { Input } from '@/components/ui/Input';
import { Textarea } from '@/components/ui/Textarea';
import { distributionApi, type ScheduledPost } from '@/api/distribution';
import { clientsApi } from '@/api/clients';
import { getApiErrorMessage } from '@/utils/apiError';
import { failureMessage } from '@/utils/mutationError';
import { newIdempotencyKey } from '@/utils/idempotency';
import { QueryErrorState } from '@/components/ui/QueryErrorState';
import { usePreferences } from '@/hooks/usePreferences';
import { getPreferredTimeZone } from '@/utils/preferences';
import { QueueRow } from './QueueRow';
import {
  charCount,
  DEFAULT_MAX_CHARS,
  isMediaUrlTooLong,
  isPastLocalTime,
  isValidMediaUrl,
  MAX_MEDIA_URL_CHARS,
  localInputToIso,
} from './queueInput';
import { publishFailureText } from './platformLabels';

/**
 * Toasts what a publish-now call actually did, from the returned post.
 *
 * @param post - The scheduled post the publish endpoint returned.
 */
function publishOutcomeToast(post: ScheduledPost): void {
  if (post.status === 'posted') {
    toast.success('Published. The post shows as posted below.');
  } else if (post.status === 'failed') {
    toast.error(publishFailureText(post.platform));
  } else {
    toast.info('Publishing has not finished yet. Check the queue for the final status before retrying.');
  }
}

export default function Queue() {
  const qc = useQueryClient();
  // Notification deep link (?post=<id>): scroll to and highlight that row. An id that is
  // not in the list is ignored, so the page just shows the plain queue.
  const [searchParams] = useSearchParams();
  const highlightId = searchParams.get('post');
  const creds = useQuery({ queryKey: ['credentials'], queryFn: distributionApi.listCredentials });
  const queue = useQuery({ queryKey: ['queue'], queryFn: () => distributionApi.queue() });
  const clients = useQuery({ queryKey: ['clients'], queryFn: () => clientsApi.list() });
  // Per-platform character limits (BUGS #309); the form falls back to the default ceiling
  // until they load or if they can't be fetched, and the server enforces them either way.
  const platformInfo = useQuery({
    queryKey: ['distribution', 'platform-info'],
    queryFn: () => distributionApi.platformInfo(),
  });
  const limits = platformInfo.data?.limits ?? {};
  // Times are entered and shown in the saved Preferences zone; re-render when it changes.
  usePreferences();
  const timeZone = getPreferredTimeZone();

  const [platform, setPlatform] = useState('stub');
  const [content, setContent] = useState('');
  const [scheduledFor, setScheduledFor] = useState('');
  const [mediaUrl, setMediaUrl] = useState('');
  // Optional per-client attribution (MULTICLIENT-01): tags the scheduled post with a
  // client so it rolls up in per-client analytics; empty = account-level / unattributed.
  const [clientId, setClientId] = useState('');
  // COMPLIANCE-01: free-text posts declare whether they are AI-generated. Pre-ticked —
  // the scheduler unticks it for genuinely human-written text. Ticked posts are published
  // with the platform's AI label (native flag on TikTok/YouTube, a short text label elsewhere).
  const [aiGenerated, setAiGenerated] = useState(true);

  // Server warnings about the post just scheduled (e.g. a visual that couldn't be attached).
  const [scheduleWarnings, setScheduleWarnings] = useState<string[]>([]);

  // BUGS #308: one idempotency key per intended post. A double click or a retry resends the
  // same key, so the server queues it once; any edit to the form is a different post.
  const scheduleKey = useRef<string | null>(null);
  // The timestamp is frozen with the key: the server hashes scheduled_for, so an "as soon as
  // possible" retry must resend the first attempt's time to replay instead of conflicting.
  const scheduleStamp = useRef<string | null>(null);
  // Set synchronously on submit: a mutation's isPending flips a tick later, long enough
  // for a fast double click to send two requests.
  const scheduleInFlight = useRef(false);
  const publishInFlight = useRef(false);
  // The chosen time has passed: ask before publishing it at once (BUGS #309).
  const [askPast, setAskPast] = useState(false);

  useEffect(() => {
    scheduleKey.current = null;
    scheduleStamp.current = null;
  }, [platform, content, scheduledFor, mediaUrl, clientId, aiGenerated]);
  useEffect(() => {
    setAskPast(false);
  }, [scheduledFor]);

  const schedule = useMutation({
    mutationFn: (allowPast: boolean) => {
      scheduleKey.current ??= newIdempotencyKey();
      // The field is wall-clock time in the preferred zone (the zone the rows display).
      scheduleStamp.current ??=
        (scheduledFor ? localInputToIso(scheduledFor) : null) ?? new Date().toISOString();
      return distributionApi.schedule({
        platform,
        content,
        scheduled_for: scheduleStamp.current,
        media_url: mediaUrl.trim() || undefined,
        client_id: clientId || undefined,
        ai_generated: aiGenerated,
        idempotency_key: scheduleKey.current,
        // An empty time means "as soon as possible"; a past time only after the user confirmed.
        allow_past: allowPast || !scheduledFor ? true : undefined,
      });
    },
    onSuccess: (created) => {
      setScheduleWarnings(created.warnings ?? []);
      setContent('');
      setMediaUrl('');
      setScheduledFor('');
      // Reset the client too (like content/mediaUrl): a sticky selection would silently
      // misattribute the next post to the previous client. Re-select per post.
      setClientId('');
      setAiGenerated(true); // back to the safe default for the next post
      setAskPast(false);
      scheduleKey.current = null;
      scheduleStamp.current = null;
      toast.success('Added to the publishing queue');
      qc.invalidateQueries({ queryKey: ['queue'] });
    },
    onError: (error: unknown) => toast.error(failureMessage("Couldn't add the post to the queue", error)),
    onSettled: () => {
      scheduleInFlight.current = false;
    },
  });

  const publishNow = useMutation({
    mutationFn: ({
      id,
      acknowledgeUnknown,
      expectedRetryCount,
    }: {
      id: string;
      acknowledgeUnknown: boolean;
      expectedRetryCount: number;
    }) =>
      // The row's attempt version goes along, so a stale tab or a replayed confirmation
      // gets a 409 instead of a second send (BUGS #354).
      distributionApi.publishNow(
        id,
        acknowledgeUnknown
          ? { acknowledgeUnknown: true, expectedRetryCount }
          : { expectedRetryCount },
      ),
    // The endpoint answers 200 even when the platform send failed (status "failed"), so the
    // toast follows the returned post's status, not the HTTP code.
    onSuccess: (post) => {
      publishOutcomeToast(post);
      return qc.invalidateQueries({ queryKey: ['queue'] });
    },
    // A 409 PublishConflict ("Already publishing", "Outcome unknown - check <platform>")
    // changes server state; refresh so the row reflects it, and show the detail on the row.
    onError: (error: unknown) => {
      toast.error(failureMessage("Couldn't publish the post", error));
      return qc.invalidateQueries({ queryKey: ['queue'] });
    },
    onSettled: () => {
      publishInFlight.current = false;
    },
  });

  const limit = limits[platform] ?? DEFAULT_MAX_CHARS;
  const count = charCount(content);
  const overLimit = count > limit;
  const mediaUrlInvalid = !isValidMediaUrl(mediaUrl);

  /** Sends the post; a duplicate call while one is in flight is ignored. */
  const submit = (allowPast: boolean) => {
    if (scheduleInFlight.current) return;
    scheduleInFlight.current = true;
    schedule.mutate(allowPast);
  };

  // Connected platforms plus the always-available stub (safe demo target).
  const platformOptions = ['stub', ...(creds.data ?? []).map((c) => c.platform)];
  // Bug fix (2026-09-19 QA audit, issue-005): the dropdown used to render the raw
  // internal value "stub" as its own label with no explanation — read as a leaked
  // dev placeholder rather than the intentional safe demo target it is.
  const platformLabel = (p: string) => (p === 'stub' ? 'Demo (test only, no real platform)' : p);

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-slate-900 dark:text-slate-100">
          Publishing queue
        </h1>
        <p className="text-sm text-slate-600 dark:text-slate-400">
          Schedule posts to connected accounts. The scheduler publishes them at their time; you can
          also publish immediately.
        </p>
      </div>

      {queue.isError && (
        <p role="alert" className="text-sm text-red-600 dark:text-red-400">
          Couldn&apos;t load the queue, so posts already scheduled aren&apos;t shown below.
        </p>
      )}

      <Card>
        <CardHeader>
          <CardTitle>Schedule a post</CardTitle>
        </CardHeader>
        <CardContent>
          <form
            className="space-y-3"
            onSubmit={(e) => {
              e.preventDefault();
              setScheduleWarnings([]);
              if (!content.trim() || overLimit || mediaUrlInvalid) return;
              if (!askPast && isPastLocalTime(scheduledFor)) {
                setAskPast(true);
                return;
              }
              submit(askPast);
            }}
          >
            <div className="grid gap-3 sm:grid-cols-2">
              <label className="text-sm">
                <span className="mb-1 block font-medium text-slate-700 dark:text-slate-300">
                  Platform
                </span>
                <select
                  className="w-full rounded-md border border-neutral-300 bg-white px-3 py-2 text-sm dark:border-neutral-600 dark:bg-neutral-900"
                  value={platform}
                  onChange={(e) => setPlatform(e.target.value)}
                >
                  {[...new Set(platformOptions)].map((p) => (
                    <option key={p} value={p}>
                      {platformLabel(p)}
                    </option>
                  ))}
                </select>
              </label>
              <label className="text-sm">
                <span className="mb-1 block font-medium text-slate-700 dark:text-slate-300">
                  Scheduled for{' '}
                  <span className="font-normal text-slate-400">({timeZone})</span>
                </span>
                <Input
                  type="datetime-local"
                  value={scheduledFor}
                  onChange={(e) => setScheduledFor(e.target.value)}
                />
                <span className="mt-1 block text-xs text-slate-500">
                  Leave empty to publish as soon as possible.
                </span>
              </label>
              <label className="text-sm">
                <span className="mb-1 block font-medium text-slate-700 dark:text-slate-300">
                  Client <span className="font-normal text-slate-400">(optional)</span>
                </span>
                <select
                  className="w-full rounded-md border border-neutral-300 bg-white px-3 py-2 text-sm dark:border-neutral-600 dark:bg-neutral-900"
                  value={clientId}
                  onChange={(e) => setClientId(e.target.value)}
                >
                  <option value="">No client (account-level)</option>
                  {(clients.data ?? []).map((c) => (
                    <option key={c.id} value={c.id}>
                      {c.name}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            <label className="block text-sm">
              <span className="mb-1 block font-medium text-slate-700 dark:text-slate-300">
                Content
              </span>
              <Textarea
                rows={4}
                value={content}
                onChange={(e) => setContent(e.target.value)}
                placeholder="What do you want to post?"
                required
                aria-invalid={overLimit || undefined}
                aria-describedby="queue-content-count"
              />
              <span
                id="queue-content-count"
                aria-live="polite"
                className={`mt-1 block text-xs ${
                  overLimit ? 'text-red-600 dark:text-red-400' : 'text-slate-500'
                }`}
              >
                {count} / {limit} characters
              </span>
            </label>
            <label className="flex items-start gap-2 text-sm">
              <input
                type="checkbox"
                className="mt-0.5"
                checked={aiGenerated}
                onChange={(e) => setAiGenerated(e.target.checked)}
              />
              <span>
                <span className="font-medium text-slate-700 dark:text-slate-300">AI-generated</span>
                <span className="block text-xs text-slate-500">
                  Published with the platform&apos;s AI label. Untick only if you wrote this
                  text yourself.
                </span>
              </span>
            </label>
            <label className="block text-sm">
              <span className="mb-1 block font-medium text-slate-700 dark:text-slate-300">
                Media URL (required for Instagram / TikTok / YouTube)
              </span>
              <Input
                value={mediaUrl}
                onChange={(e) => setMediaUrl(e.target.value)}
                placeholder="https://…"
                aria-invalid={mediaUrlInvalid || undefined}
                aria-describedby={mediaUrlInvalid ? 'queue-media-error' : undefined}
              />
              {mediaUrlInvalid && (
                <span id="queue-media-error" className="mt-1 block text-xs text-red-600 dark:text-red-400">
                  {isMediaUrlTooLong(mediaUrl)
                    ? `That link is too long (limit ${MAX_MEDIA_URL_CHARS} characters). Use a shorter link.`
                    : 'Enter a link that starts with http:// or https://'}
                </span>
              )}
            </label>
            {askPast && (
              <div
                role="alert"
                className="rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900 dark:border-amber-700 dark:bg-amber-900/20 dark:text-amber-100"
              >
                <p>That time has passed, so the post will publish within a minute.</p>
                <div className="mt-2 flex gap-2">
                  <Button type="button" size="sm" onClick={() => submit(true)}>
                    Publish it now
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    variant="secondary"
                    onClick={() => setAskPast(false)}
                  >
                    Change time
                  </Button>
                </div>
              </div>
            )}
            <Button
              type="submit"
              loading={schedule.isPending}
              disabled={!content.trim() || overLimit || mediaUrlInvalid || askPast}
            >
              Add to queue
            </Button>
            {schedule.isError && (
              <p role="alert" className="text-sm text-red-600 dark:text-red-400">
                {getApiErrorMessage(schedule.error)}
              </p>
            )}
            {scheduleWarnings.length > 0 && (
              <div
                role="status"
                data-testid="schedule-warnings"
                className="rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900 dark:border-amber-700 dark:bg-amber-900/20 dark:text-amber-100"
              >
                {scheduleWarnings.map((w) => (
                  <p key={w}>{w}</p>
                ))}
              </div>
            )}
          </form>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Queue</CardTitle>
        </CardHeader>
        <CardContent>
          {queue.isLoading ? (
            <p className="text-sm text-slate-500">Loading…</p>
          ) : queue.isError ? (
            <QueryErrorState
              title="Couldn't load the queue"
              error={queue.error}
              onRetry={() => void queue.refetch()}
              retrying={queue.isFetching}
            />
          ) : (queue.data ?? []).length === 0 ? (
            <p className="text-sm text-slate-500">Nothing queued yet.</p>
          ) : (
            <ul className="divide-y divide-neutral-200 dark:divide-neutral-800">
              {(queue.data ?? []).map((post) => (
                <QueueRow
                  key={post.id}
                  post={post}
                  highlighted={post.id === highlightId}
                  limits={limits}
                  platformOptions={[...new Set(platformOptions)]}
                  platformLabel={platformLabel}
                  publishing={publishNow.isPending && publishNow.variables?.id === post.id}
                  onPublish={(confirmed) => {
                    if (publishInFlight.current) return;
                    publishInFlight.current = true;
                    publishNow.mutate({
                      id: post.id,
                      acknowledgeUnknown: confirmed?.acknowledgeUnknown ?? false,
                      expectedRetryCount: confirmed?.expectedRetryCount ?? post.retry_count,
                    });
                  }}
                  publishError={
                    publishNow.isError && publishNow.variables?.id === post.id
                      ? getApiErrorMessage(publishNow.error)
                      : null
                  }
                />
              ))}
            </ul>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
