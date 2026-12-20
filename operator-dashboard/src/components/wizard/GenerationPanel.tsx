import { useAutoRefreshInterval } from '@/hooks/usePreferences';
import { useCallback, useEffect, useRef, useState } from 'react';
import { useMutation, useQuery } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { ROUTES } from '@/config/routes';
import { generatorApi } from '@/api/generator';
import { runsApi } from '@/api/runs';
import { creditsApi } from '@/api/credits';
import type { GenerateAllInput, Run } from '@/types/domain';
import { Play, Loader2, Coins, AlertTriangle } from 'lucide-react';
import { getApiErrorMessage } from '@/utils/apiError';
import { TokenUsageDisplay } from '@/components/costs';
import { creditsPerPost, CREDITS_PER_IMAGE_CAPTION } from '@/config/pricing';
import { mediaApi } from '@/api/media';
import type { ImagePostsChoice } from './ImagePostsSelector';
import { clearImagePostsRequest, imagePostsRequest } from '@/utils/imagePostsRequest';

interface Props {
  projectId: string;
  clientId: string;
  templateQuantities?: Record<number, number>;
  customTopics?: string[];  // NEW: topic override for content generation
  targetPlatform?: string;  // NEW: target platform for platform-specific generation
  /** MEDIA-WIZARD-02: image posts to make once the text run (if any) has succeeded. */
  imagePosts?: ImagePostsChoice;
  onStarted?: (run: Run) => void;
}

type ApiError = {
  response?: { status?: number; data?: { detail?: string; duplicate_of?: string } };
  message?: string;
};

/**
 * Whether the server refused the request because an identical batch was just created.
 *
 * @param e - The thrown error
 * @returns True for a 409 that names the batch it duplicates
 */
function isDuplicateBatch(e: unknown): boolean {
  const err = e as ApiError;
  return err?.response?.status === 409 && !!err.response?.data?.duplicate_of;
}

/**
 * A readable message for a failed image-posts request.
 *
 * @param e - The thrown error
 * @returns A sentence to show the user
 */
function imagePostsError(e: unknown): string {
  const err = e as ApiError;
  const detail = err?.response?.data?.detail;
  if (err?.response?.status === 402) {
    return `Not enough credits for the captions${detail ? `: ${detail}` : '.'}`;
  }
  return detail ?? err?.message ?? 'Could not create the image posts.';
}


export function GenerationPanel({ projectId, clientId, templateQuantities, customTopics, targetPlatform, imagePosts, onStarted }: Props) {
  const pollMs = useAutoRefreshInterval(30000);
  const [runId, setRunId] = useState<string | null>(null);
  const [pollingEnabled, setPollingEnabled] = useState(false);
  // timedOut feeds into isTerminal so the safety timeout also releases the button
  const [timedOut, setTimedOut] = useState(false);
  // Ref to prevent onStarted firing multiple times when parent re-renders
  const onStartedCalledRef = useRef(false);
  const onStartedRef = useRef(onStarted);
  useEffect(() => { onStartedRef.current = onStarted; }, [onStarted]);
  // Reset guards when a new run starts. Resetting the timeout flag on a runId
  // change is a deliberate key-change reset (not derived render state), so the
  // setState is intentional here.
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { onStartedCalledRef.current = false; setTimedOut(false); }, [runId]);

  // Fetch credit balance — don't retry on 401/403 (token expired; avoids console spam)
  const { data: creditBalance } = useQuery({
    queryKey: ['credits', 'balance'],
    queryFn: () => creditsApi.getBalance(),
    refetchInterval: pollMs,
    retry: (failureCount, error) => {
      const status = (error as { response?: { status?: number } })?.response?.status;
      if (status === 401 || status === 403) return false;
      return failureCount < 2;
    },
  });

  // Calculate total posts and credit cost. Bug #246/#247: was a flat 20
  // credits/post regardless of platform — now matches the backend's actual
  // (platform-aware) charge via the shared creditsPerPost() helper.
  const totalPosts = templateQuantities ? Object.values(templateQuantities).reduce((sum, qty) => sum + qty, 0) : 0;
  const perPostCredits = creditsPerPost(targetPlatform);
  const imageCount = imagePosts?.count ?? 0;
  const captionCredits = imagePosts?.captions ? imageCount * CREDITS_PER_IMAGE_CAPTION : 0;
  const creditCost = totalPosts * perPostCredits + captionCredits;
  const hasInsufficientCredits = creditBalance ? creditBalance.balance < creditCost : false;

  // MEDIA-WIZARD-02: image posts. The request and its key are stored before sending
  // and kept until it succeeds, so a retry after an unknown outcome (even after a
  // reload) replays instead of charging twice (Codex review of cbf2fe8).
  const imagesStartedRef = useRef(false);
  const [imagePhase, setImagePhase] = useState<'idle' | 'creating' | 'error' | 'duplicate' | 'done'>('idle');
  const [imageError, setImageError] = useState<string | null>(null);
  const navigate = useNavigate();
  // The text run to hand the parent once the image posts exist (null: images only).
  const pendingRunRef = useRef<Run | null>(null);

  /**
   * Send the image-posts request, reusing its stored key. `allow_duplicate` comes only
   * from that stored request (set when the user chose "Create it again" for it), so a
   * different request never inherits it. A 409 naming a duplicate batch opens the
   * choice instead of an error.
   */
  const createImages = useCallback(async () => {
    if (!imagePosts || imagePosts.count <= 0) return;
    const input = {
      projectId,
      count: imagePosts.count,
      captions: imagePosts.captions,
      topics: customTopics ?? [],
    };
    const { key, allowDuplicate } = imagePostsRequest(input);
    setImagePhase('creating');
    setImageError(null);
    try {
      const result = await mediaApi.createImagePosts(input, key, allowDuplicate === true);
      // Built from the response, never fetched: once the posts exist nothing may fail
      // and invite a retry (Codex review of 49ce613).
      const run: Run = pendingRunRef.current ?? {
        id: result.run.id,
        projectId: result.run.project_id,
        isBatch: false,
        startedAt: new Date().toISOString(),
        status: 'succeeded',
      };
      clearImagePostsRequest(input, key);
      setImagePhase('done');
      onStartedCalledRef.current = true;
      onStartedRef.current?.(run);
    } catch (e) {
      if (isDuplicateBatch(e)) {
        // The server's record for this key is now failed: a later resend with it would be
        // reclaimed and could create a second, charged batch. Forget it; "Create it again"
        // records a fresh request of its own (final review).
        clearImagePostsRequest(input, key);
        setImagePhase('duplicate');
        return;
      }
      setImagePhase('error');
      setImageError(imagePostsError(e));
    }
  }, [imagePosts, projectId, customTopics]);

  /**
   * Resend the request as a deliberate repeat under a new idempotency key (the duplicate
   * 409 already dropped the old stored request), recorded with the allow-duplicate choice
   * so a retry or a reload keeps it.
   */
  const createAgain = useCallback(() => {
    if (!imagePosts || imagePosts.count <= 0) return;
    const input = {
      projectId,
      count: imagePosts.count,
      captions: imagePosts.captions,
      topics: customTopics ?? [],
    };
    // The duplicate 409 already forgot this tab's request; an unkeyed clear here would
    // drop another tab's same-input request and lose its key (final review).
    imagePostsRequest(input, true);
    void createImages();
  }, [imagePosts, projectId, customTopics, createImages]);

  const generate = useMutation({
    mutationFn: (input: GenerateAllInput) => generatorApi.generateAll(input),
    onSuccess: (run) => {
      setRunId(run.id);
      setPollingEnabled(true);
    },
    onError: (error) => {
      alert(`Failed to start generation: ${getApiErrorMessage(error)}`);
    },
  });

  // Poll for run status every 2s while pollingEnabled; effect handles stopping
  const { data: runStatus } = useQuery({
    queryKey: ['run-status', runId],
    queryFn: () => (runId ? runsApi.get(runId) : null),
    enabled: pollingEnabled && !!runId,
    refetchInterval: 2000,
    staleTime: 0,
  });

  // Terminal = run reached a final state OR the safety timeout fired.
  // Both paths must set isTerminal so the button is never permanently locked.
  const TERMINAL_STATUSES = ['succeeded', 'partial', 'failed'] as const;
  const isTerminal = timedOut || (TERMINAL_STATUSES as readonly string[]).includes(runStatus?.status ?? '');

  // Safety: stop polling AND release the button after 5 minutes regardless of run state.
  // Setting timedOut (not just pollingEnabled) ensures isGenerating also clears.
  useEffect(() => {
    if (!generate.isSuccess || isTerminal) return;
    const timer = setTimeout(() => { setPollingEnabled(false); setTimedOut(true); }, 5 * 60 * 1000);
    return () => clearTimeout(timer);
  }, [generate.isSuccess, isTerminal]);

  // Handle status changes — use ref for onStarted to avoid effect loop when parent re-renders.
  // isTerminal can be set by a real status OR by the safety timeout; the parent callback
  // must only fire when the run actually reached a terminal state, never on a timeout
  // against a still-running job.
  const hasRealTerminalStatus = (TERMINAL_STATUSES as readonly string[]).includes(runStatus?.status ?? '');
  useEffect(() => {
    if (!isTerminal || onStartedCalledRef.current) return;
    // Legitimately reacting to external query data reaching a terminal status:
    // stop polling the run-status endpoint and notify the parent once.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setPollingEnabled(false);
    if (hasRealTerminalStatus && runStatus) {
      if (runStatus.status !== 'failed' && imageCount > 0) {
        // The text posts are saved; make the image posts before the parent moves on.
        if (!imagesStartedRef.current) {
          imagesStartedRef.current = true;
          pendingRunRef.current = runStatus;
          void createImages();
        }
        return;
      }
      onStartedCalledRef.current = true;
      onStartedRef.current?.(runStatus);
    }
    // If timeout fired on a still-running job, polling stops and button clears
    // but the parent is not notified — the run is still in progress server-side.
  }, [isTerminal, hasRealTerminalStatus, runStatus, imageCount, createImages]);

  // isGenerating: true during mutation AND during the gap before pollingEnabled is set.
  // Using generate.isSuccess bridges the 1-frame race between isPending→false and
  // pollingEnabled→true so the button never flashes back to "Generate All" mid-run.
  const isGenerating =
    generate.isPending || (generate.isSuccess && !isTerminal) || imagePhase === 'creating';
  // Keep button disabled after any terminal state to prevent accidental re-generation
  const textDone = runStatus?.status === 'succeeded' || runStatus?.status === 'partial';
  const isSucceeded = imagePhase === 'done' || (imageCount === 0 && textDone);
  const statusMessage = imagePhase === 'creating'
    ? 'Writing image posts...'
    : runStatus?.status === 'running'
    ? 'Generating posts...'
    : runStatus?.status === 'pending'
    ? 'Queued...'
    : runStatus?.status === 'partial'
    ? 'Partial results ready...'
    : generate.isPending
    ? 'Starting...'
    : isSucceeded
    ? 'Loading results...'
    : null;

  return (
    <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-4 shadow-sm">
      <div className="flex items-center justify-between">
        <div className="flex-1">
          <h3 className="text-sm font-semibold text-neutral-900 dark:text-neutral-100">Generate All</h3>
          <p className="text-xs text-neutral-600 dark:text-neutral-400">
            {statusMessage || 'Run full batch generation for this project.'}
          </p>
          {(totalPosts > 0 || imageCount > 0) && (
            <div className="mt-2 flex items-center gap-3">
              <div className="flex items-center gap-1.5 text-xs">
                <Coins className="h-3.5 w-3.5 text-yellow-600 dark:text-yellow-400" />
                <span className="font-medium text-neutral-900 dark:text-neutral-100">
                  {creditCost.toLocaleString()} credits
                </span>
                {totalPosts > 0 && (
                  <span className="text-neutral-500 dark:text-neutral-400">
                    ({totalPosts} {totalPosts === 1 ? 'post' : 'posts'} × {perPostCredits} credits)
                  </span>
                )}
              </div>
              {creditBalance && (
                <span className={`text-xs ${hasInsufficientCredits ? 'text-red-600 dark:text-red-400' : 'text-neutral-500 dark:text-neutral-400'}`}>
                  Balance: {creditBalance.balance.toLocaleString()} credits
                </span>
              )}
            </div>
          )}
          {imageCount > 0 && (
            <p className="mt-1 text-xs text-neutral-500 dark:text-neutral-400">
              {imageCount} image {imageCount === 1 ? 'post' : 'posts'}
              {imagePosts?.captions ? ` · captions ${imageCount} × ${CREDITS_PER_IMAGE_CAPTION} credits` : ' · no AI captions'}
              . Images are charged in the Visuals step.
            </p>
          )}
          {hasInsufficientCredits && (
            <div className="mt-2 flex items-center gap-1.5 text-xs text-red-600 dark:text-red-400">
              <AlertTriangle className="h-3.5 w-3.5" />
              <span>Insufficient credits. Please purchase more credits to continue.</span>
            </div>
          )}
        </div>
        <button
          disabled={isGenerating || isSucceeded || hasInsufficientCredits || imagePhase === 'error' || imagePhase === 'duplicate' || (totalPosts === 0 && imageCount === 0)}
          onClick={() => {
            if (totalPosts === 0) {
              // Image posts only: nothing for the text pipeline to do.
              imagesStartedRef.current = true;
              void createImages();
              return;
            }
            generate.mutate({
              projectId,
              clientId,
              isBatch: true,
              templateQuantities,
              customTopics,
              targetPlatform,
            });
          }}
          className="inline-flex items-center gap-2 rounded-md bg-blue-600 px-3 py-2 text-sm font-semibold text-white shadow-sm hover:bg-blue-700 dark:hover:bg-blue-800 disabled:opacity-50"
        >
          {isGenerating ? (
            <Loader2 className="h-4 w-4 animate-spin" />
          ) : isSucceeded ? (
            <Loader2 className="h-4 w-4 animate-spin" />
          ) : (
            <Play className="h-4 w-4" />
          )}
          {isGenerating ? statusMessage : isSucceeded ? 'Loading results...' : 'Generate All'}
        </button>
      </div>
      {imagePhase === 'error' && imageError && (
        <div role="alert" className="mt-3 flex items-center justify-between gap-3 rounded-md bg-rose-50 dark:bg-rose-900/20 px-3 py-2 text-sm text-rose-700 dark:text-rose-300">
          <span>{imageError}</span>
          <button
            type="button"
            onClick={() => void createImages()}
            className="shrink-0 rounded-md border border-rose-300 px-2 py-1 text-xs font-semibold hover:bg-rose-100 dark:border-rose-700 dark:hover:bg-rose-900/40"
          >
            Retry image posts
          </button>
        </div>
      )}
      {imagePhase === 'duplicate' && (
        <div role="alert" className="mt-3 flex items-center justify-between gap-3 rounded-md bg-amber-50 dark:bg-amber-900/20 px-3 py-2 text-sm text-amber-800 dark:text-amber-200">
          <span>You just made this batch.</span>
          <div className="flex shrink-0 gap-2">
            <button
              type="button"
              onClick={() => navigate(`${ROUTES.CONTENT_REVIEW}?projectId=${projectId}`)}
              className="rounded-md border border-amber-300 px-2 py-1 text-xs font-semibold hover:bg-amber-100 dark:border-amber-700 dark:hover:bg-amber-900/40"
            >
              Open Content Review
            </button>
            <button
              type="button"
              onClick={createAgain}
              className="rounded-md border border-amber-300 px-2 py-1 text-xs font-semibold hover:bg-amber-100 dark:border-amber-700 dark:hover:bg-amber-900/40"
            >
              Create it again
            </button>
          </div>
        </div>
      )}
      {generate.error && (
        <div className="mt-3 rounded-md bg-rose-50 dark:bg-rose-900/20 px-3 py-2 text-sm text-rose-700 dark:text-rose-300">
          {(generate.error as Error).message || 'Failed to queue generation'}
        </div>
      )}
      {isSucceeded && (
        <div className="mt-3 space-y-3">
          <div className="rounded-md bg-emerald-50 dark:bg-emerald-900/20 px-3 py-2 text-sm text-emerald-700 dark:text-emerald-300">
            Generation complete! Loading quality results...
          </div>
          {runStatus && (runStatus.totalInputTokens || runStatus.totalOutputTokens) && (
            <TokenUsageDisplay
              inputTokens={runStatus.totalInputTokens ?? undefined}
              outputTokens={runStatus.totalOutputTokens ?? undefined}
              cacheCreationTokens={runStatus.totalCacheCreationTokens ?? undefined}
              cacheReadTokens={runStatus.totalCacheReadTokens ?? undefined}
              costUsd={runStatus.totalCostUsd ?? undefined}
              estimatedCostUsd={runStatus.estimatedCostUsd ?? undefined}
              variant="compact"
            />
          )}
        </div>
      )}
    </div>
  );
}
