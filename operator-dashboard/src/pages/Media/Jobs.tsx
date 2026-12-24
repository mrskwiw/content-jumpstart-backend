import { useMemo, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useSearchParams } from 'react-router-dom';
import { toast } from 'sonner';
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/Card';
import { Button } from '@/components/ui/Button';
import { QueryErrorState } from '@/components/ui/QueryErrorState';
import { Badge, BadgeProps } from '@/components/ui/Badge';
import { mediaApi, MediaJob } from '@/api/media';
import { distributionApi } from '@/api/distribution';
import { friendlyJobError, humanizeEnum } from '@/utils/researchFormat';
import { newIdempotencyKey } from '@/utils/idempotency';
import { getApiErrorMessage } from '@/utils/apiError';
import { ConfirmDialog } from '@/components/ui/ConfirmDialog';
import { useSingleFlight } from '@/hooks/useSingleFlight';
import { failureMessage } from '@/utils/mutationError';
import { formatDateTime } from '@/utils/preferences';

const STATUS: Record<string, BadgeProps['variant']> = {
  queued: 'secondary',
  processing: 'warning',
  awaiting_dependency: 'default',
  done: 'success',
  failed: 'danger',
  canceled: 'default',
};
// `submitting` is the brief claim while a stage is handed to its provider: still in flight.
const ACTIVE = new Set(['queued', 'submitting', 'processing', 'awaiting_dependency']);
/** Plain-language names for stage kinds whose raw enum reads badly when title-cased. */
const KIND_LABELS: Record<string, string> = {
  tts: 'Voiceover',
  gen_clip: 'Video clip',
  gen_image: 'Image',
  avatar_video: 'Talking head video',
  audio_clean: 'Audio clean-up',
  audio_master: 'Audio master',
  lipsync: 'Lip sync',
  dub: 'Dubbing',
  assemble: 'Final assembly',
};

/**
 * Sentence-case label for a stage status, e.g. `awaiting_dependency` -> `Awaiting dependency`.
 *
 * @param status - Raw job status.
 */
function statusLabel(status: string): string {
  const text = status.replace(/_/g, ' ');
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/**
 * Human label for a stage kind.
 *
 * @param kind - Raw stage kind.
 */
function kindLabel(kind: string): string {
  return KIND_LABELS[kind] ?? humanizeEnum(kind);
}

const usd = (c: number) => `$${(c / 100).toFixed(2)}`;

/**
 * The run-level failure to show once a run has settled (issue-006).
 *
 * @param stages - The run's stages, in stage order.
 * @returns The first failed stage when no stage is still active and at least one failed;
 *   otherwise `undefined` (the run is still going, or it finished without a failure).
 */
function runFailure(stages: MediaJob[]): MediaJob | undefined {
  if (stages.some((s) => ACTIVE.has(s.status))) return undefined;
  return stages.find((s) => s.status === 'failed');
}

export default function MediaJobs() {
  const qc = useQueryClient();
  const [params] = useSearchParams();
  const runFilter = params.get('run') || undefined;

  const jobs = useQuery({
    queryKey: ['media', 'jobs', runFilter],
    queryFn: () => mediaApi.jobs(runFilter ? { run_id: runFilter } : undefined),
    // Poll while anything is still rendering.
    refetchInterval: (q) =>
      (q.state.data ?? []).some((j: MediaJob) => ACTIVE.has(j.status)) ? 4000 : false,
  });

  // A dry-run workspace stores no files, so a finished stage has nothing to download (issue-040).
  const pipelines = useQuery({ queryKey: ['media', 'pipelines'], queryFn: mediaApi.pipelines });
  const dryRun = pipelines.data?.dry_run === true;

  const cancelRun = useMutation({
    mutationFn: (runId: string) => mediaApi.cancelRun(runId),
    onSuccess: () => {
      toast.success('Run cancelled. Stages that already finished keep their results.');
      return qc.invalidateQueries({ queryKey: ['media', 'jobs'] });
    },
    onError: (e: unknown) => toast.error(failureMessage("Couldn't cancel the run", e)),
  });
  // Cancelling is not undoable: ask first (a styled dialog), then send once.
  const [cancelTarget, setCancelTarget] = useState<string | null>(null);
  const cancelConfirmed = useSingleFlight(async () => {
    const runId = cancelTarget;
    if (!runId) return;
    setCancelTarget(null);
    await cancelRun.mutateAsync(runId);
  });

  const download = useMutation({
    mutationFn: (assetId: string) => mediaApi.assetUrl(assetId),
    onSuccess: (url) => window.open(url, '_blank', 'noopener'),
    // A dry-run workspace has no file to open: show the server's explanation, not a generic error.
    onError: (e: unknown) => toast.error(getApiErrorMessage(e, 'Could not get the asset URL')),
  });

  // Same guard as the queue button: a mutation's isPending flips a tick after the click, so a
  // double click is stopped here, and the server also refuses a second retry of a running run.
  const retrying = useRef(new Set<string>());
  const retryRun = useMutation({
    mutationFn: (runId: string) => mediaApi.retryRun(runId),
    onSuccess: () => {
      toast.success('Retrying the failed stages.');
      return qc.invalidateQueries({ queryKey: ['media', 'jobs'] });
    },
    onError: (e: unknown) => toast.error(getApiErrorMessage(e, 'Could not retry this run')),
    onSettled: (_d, _e, runId) => {
      retrying.current.delete(runId);
    },
  });

  // One key per asset (BUGS #308): a double click or a retry on the same asset resends it,
  // so the queue gets one draft. `queueing` is set synchronously because a mutation's
  // isPending flips a tick after the click.
  const queueKeys = useRef(new Map<string, string>());
  // Frozen with the key: the server hashes scheduled_for, so a retry must resend the time.
  const queueStamps = useRef(new Map<string, string>());
  const queueing = useRef(new Set<string>());

  const sendToQueue = useMutation({
    // Save a DRAFT holding a DURABLE reference (media-asset://<id>); the publisher signs a
    // fresh URL at publish time, so a scheduled post never carries an expired link. A draft
    // is never published by the scheduler: the user sets the platform and time in the queue.
    mutationFn: (assetId: string) => {
      const key = queueKeys.current.get(assetId) ?? newIdempotencyKey();
      queueKeys.current.set(assetId, key);
      const stamp = queueStamps.current.get(assetId) ?? new Date().toISOString();
      queueStamps.current.set(assetId, stamp);
      return distributionApi.schedule({
        platform: 'stub',
        content: 'Media from generation pipeline',
        scheduled_for: stamp,
        media_url: `media-asset://${assetId}`,
        draft: true,
        idempotency_key: key,
      });
    },
    onSuccess: (_created, assetId) => {
      queueKeys.current.delete(assetId);
      queueStamps.current.delete(assetId);
      toast.success(
        'Saved as a draft in the publishing queue. It will not publish until you choose a platform and time there.',
      );
      void qc.invalidateQueries({ queryKey: ['queue'] });
    },
    onError: (e: unknown) => toast.error(getApiErrorMessage(e, 'Could not add to the queue')),
    onSettled: (_data, _err, assetId) => {
      queueing.current.delete(assetId);
    },
  });

  // Group stages by pipeline run, newest first.
  const runs = useMemo(() => {
    const byRun = new Map<string, MediaJob[]>();
    for (const j of jobs.data ?? []) {
      const key = j.pipeline_run_id ?? j.id;
      (byRun.get(key) ?? byRun.set(key, []).get(key)!).push(j);
    }
    const newest = (stages: MediaJob[]) =>
      Math.max(...stages.map((s) => (s.created_at ? Date.parse(s.created_at) || 0 : 0)));
    return [...byRun.entries()]
      .map(([runId, stages]) => ({
        runId,
        stages: stages.sort((a, b) => a.stage_index - b.stage_index),
      }))
      .sort((a, b) => newest(b.stages) - newest(a.stages));
  }, [jobs.data]);

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-slate-900 dark:text-slate-100">Media jobs</h1>
        <p className="text-sm text-slate-600 dark:text-slate-400">
          Live status of your renders. Finished assets can be downloaded or sent to the publishing queue.
        </p>
      </div>

      {jobs.isLoading ? (
        <p className="text-sm text-slate-500">Loading…</p>
      ) : jobs.isError && !jobs.data ? (
        <QueryErrorState
          title="Couldn't load your media jobs"
          error={jobs.error}
          onRetry={() => void jobs.refetch()}
          retrying={jobs.isFetching}
        />
      ) : runs.length === 0 ? (
        <p className="text-sm text-slate-500">
          No media jobs yet. Start one on the <span className="font-medium">Generate</span> page.
        </p>
      ) : (
        runs.map(({ runId, stages }) => {
          const pipeline = humanizeEnum(stages[0]?.pipeline ?? 'pipeline');
          const anyActive = stages.some((s) => ACTIVE.has(s.status));
          const canRetry = !anyActive && stages.some((s) => s.status === 'failed' || s.status === 'canceled');
          const failure = runFailure(stages);
          const totalCents = stages.reduce((sum, s) => sum + (s.cost_cents ?? 0), 0);
          return (
            <Card key={runId}>
              <CardHeader className="flex flex-row items-center justify-between">
                <CardTitle className="text-base">
                  {pipeline}{' '}
                  <span className="text-xs font-normal text-slate-400">
                    · {stages.length} stage{stages.length > 1 ? 's' : ''} · {usd(totalCents)}
                  </span>
                </CardTitle>
                {canRetry && (
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={() => {
                      if (retrying.current.has(runId)) return;
                      retrying.current.add(runId);
                      retryRun.mutate(runId);
                    }}
                  >
                    Retry
                  </Button>
                )}
                {anyActive && (
                  <Button
                    size="sm"
                    variant="secondary"
                    loading={cancelRun.isPending}
                    onClick={() => setCancelTarget(runId)}
                  >
                    Cancel run
                  </Button>
                )}
              </CardHeader>
              <CardContent>
                {failure && (
                  <div
                    data-testid={`run-status-${runId}`}
                    className="mb-3 flex items-start gap-2 rounded-md bg-red-50 p-2.5 dark:bg-red-950/40"
                  >
                    <Badge variant="danger">Failed</Badge>
                    <p className="min-w-0 text-sm text-red-700 dark:text-red-300">
                      {failure.error_message
                        ? friendlyJobError(failure.error_message)
                        : 'A stage failed, so this run stopped.'}
                    </p>
                  </div>
                )}
                <ul className="divide-y divide-neutral-200 dark:divide-neutral-800">
                  {stages.map((s) => (
                    <li key={s.id} className="flex items-center justify-between gap-4 py-2.5">
                      <div className="min-w-0">
                        <div className="flex items-center gap-2">
                          <Badge variant={STATUS[s.status] ?? 'default'}>{statusLabel(s.status)}</Badge>
                          <span className="text-sm text-slate-700 dark:text-slate-300">{kindLabel(s.kind)}</span>
                          <span className="text-xs text-slate-400">· {s.provider}</span>
                          {s.created_at && (
                            <span className="text-xs text-slate-400">
                              · Created {formatDateTime(s.created_at)}
                            </span>
                          )}
                        </div>
                        {s.error_message && (
                          <p className="mt-1 truncate text-xs text-red-600 dark:text-red-400">
                            {friendlyJobError(s.error_message)}
                          </p>
                        )}
                      </div>
                      {s.status === 'done' && s.output_asset_id && (
                        <div className="flex shrink-0 gap-2">
                          {!dryRun && (
                            <Button
                              size="sm"
                              variant="secondary"
                              onClick={() => download.mutate(s.output_asset_id!)}
                            >
                              Download
                            </Button>
                          )}
                          <Button
                            size="sm"
                            disabled={sendToQueue.isPending && sendToQueue.variables === s.output_asset_id}
                            onClick={() => {
                              const assetId = s.output_asset_id!;
                              if (queueing.current.has(assetId)) return;
                              queueing.current.add(assetId);
                              sendToQueue.mutate(assetId);
                            }}
                          >
                            Send to queue
                          </Button>
                        </div>
                      )}
                    </li>
                  ))}
                </ul>
              </CardContent>
            </Card>
          );
        })
      )}
      <ConfirmDialog
        open={cancelTarget !== null}
        title="Cancel this run?"
        description="Stages that are still waiting or rendering will stop. Stages that already finished keep their results."
        confirmLabel="Cancel run"
        cancelLabel="Keep running"
        destructive
        onConfirm={cancelConfirmed}
        onCancel={() => setCancelTarget(null)}
      />
    </div>
  );
}
