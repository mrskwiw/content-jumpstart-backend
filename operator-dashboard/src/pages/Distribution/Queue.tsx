import { useState } from 'react';
import { formatDateTime } from '@/utils/preferences';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/Card';
import { Button } from '@/components/ui/Button';
import { Badge, BadgeProps } from '@/components/ui/Badge';
import { Input } from '@/components/ui/Input';
import { Textarea } from '@/components/ui/Textarea';
import { distributionApi, ScheduledPost } from '@/api/distribution';
import { clientsApi } from '@/api/clients';
import { getApiErrorMessage } from '@/utils/apiError';

const STATUS_VARIANT: Record<string, BadgeProps['variant']> = {
  pending: 'secondary',
  posting: 'warning',
  posted: 'success',
  failed: 'danger',
  canceled: 'default',
};

export default function Queue() {
  const qc = useQueryClient();
  const creds = useQuery({ queryKey: ['credentials'], queryFn: distributionApi.listCredentials });
  const queue = useQuery({ queryKey: ['queue'], queryFn: () => distributionApi.queue() });
  const clients = useQuery({ queryKey: ['clients'], queryFn: () => clientsApi.list() });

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

  const schedule = useMutation({
    mutationFn: () =>
      distributionApi.schedule({
        platform,
        content,
        scheduled_for: new Date(scheduledFor || Date.now()).toISOString(),
        media_url: mediaUrl || undefined,
        client_id: clientId || undefined,
        ai_generated: aiGenerated,
      }),
    onSuccess: (created) => {
      setScheduleWarnings(created.warnings ?? []);
      setContent('');
      setMediaUrl('');
      // Reset the client too (like content/mediaUrl): a sticky selection would silently
      // misattribute the next post to the previous client. Re-select per post.
      setClientId('');
      setAiGenerated(true); // back to the safe default for the next post
      qc.invalidateQueries({ queryKey: ['queue'] });
    },
  });

  const publishNow = useMutation({
    mutationFn: (id: string) => distributionApi.publishNow(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['queue'] }),
    // A 409 PublishConflict ("Already publishing", "Outcome unknown - check <platform>")
    // changes server state; refresh so the row reflects it, and show the detail on the row.
    onError: () => qc.invalidateQueries({ queryKey: ['queue'] }),
  });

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
              schedule.mutate();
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
                  Scheduled for
                </span>
                <Input
                  type="datetime-local"
                  value={scheduledFor}
                  onChange={(e) => setScheduledFor(e.target.value)}
                />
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
              />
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
              />
            </label>
            <Button type="submit" loading={schedule.isPending} disabled={!content}>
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
          ) : (queue.data ?? []).length === 0 ? (
            <p className="text-sm text-slate-500">Nothing queued yet.</p>
          ) : (
            <ul className="divide-y divide-neutral-200 dark:divide-neutral-800">
              {(queue.data ?? []).map((post) => (
                <QueueRow
                  key={post.id}
                  post={post}
                  onPublish={() => publishNow.mutate(post.id)}
                  publishError={
                    publishNow.isError && publishNow.variables === post.id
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

/**
 * One queued post. `publishError` is the message from a failed "Publish now" for this row.
 */
function QueueRow({
  post,
  onPublish,
  publishError,
}: {
  post: ScheduledPost;
  onPublish: () => void;
  publishError: string | null;
}) {
  return (
    <li className="flex items-start justify-between gap-4 py-3">
      <div className="min-w-0">
        <div className="flex items-center gap-2">
          <Badge variant={STATUS_VARIANT[post.status] ?? 'default'}>{post.status}</Badge>
          <span className="text-xs font-medium uppercase text-slate-500">{post.platform}</span>
          <span className="text-xs text-slate-400">
            {formatDateTime(post.scheduled_for)}
          </span>
          {post.will_disclose && <Badge variant="default">AI-labelled</Badge>}
        </div>
        <p className="mt-1 truncate text-sm text-slate-700 dark:text-slate-300">{post.content}</p>
        {post.error_message && (
          <p className="mt-1 text-xs text-red-600 dark:text-red-400">{post.error_message}</p>
        )}
        {publishError && (
          <p role="alert" className="mt-1 text-xs text-red-600 dark:text-red-400">
            {publishError}
          </p>
        )}
        {post.platform_url && (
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
      {post.status === 'pending' && (
        <Button size="sm" variant="secondary" onClick={onPublish}>
          Publish now
        </Button>
      )}
    </li>
  );
}
