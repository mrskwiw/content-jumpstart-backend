import { useEffect, useMemo, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ImageIcon, Loader2 } from 'lucide-react';
import { Button } from '@/components/ui/Button';
import { Textarea } from '@/components/ui/Textarea';
import { QueryErrorState } from '@/components/ui/QueryErrorState';
import { newIdempotencyKey } from '@/utils/idempotency';
import { creditsApi } from '@/api/credits';
import { postsApi } from '@/api/posts';
import { CREDITS_PER_IMAGE_PROMPT } from '@/config/pricing';
import {
  mediaApi,
  TERMINAL_JOB_STATUSES,
  type PostVisualStatus,
  type VisualItem,
  type VisualJob,
} from '@/api/media';

/** The slice of a post the composer needs. */
export interface ComposerPost {
  id: string;
  content: string;
  targetPlatform?: string | null;
  /** MEDIA-WIZARD-02: an image post (its caption may be empty). */
  isImagePost?: boolean;
  /** The post's current image alt text (shown once an image is chosen). */
  imageAltText?: string | null;
}

export interface VisualComposerProps {
  /** Posts that can get an image. All are preselected unless `preselectedIds` says otherwise. */
  posts: ComposerPost[];
  preselectedIds?: string[];
  /** Posts that must get an image (image posts): always selected, their checkbox locked. */
  requiredIds?: string[];
  /** Called after an image is chosen as a post's visual. */
  onChosen?: (postId: string, assetId: string) => void;
}

type ApiError = { response?: { status?: number; data?: { detail?: string } }; message?: string };

/**
 * Readable message for a failed request: the server's detail when there is one.
 *
 * @param e - The thrown error
 * @returns A sentence to show the user
 */
function errorText(e: unknown): string {
  const err = e as ApiError;
  const detail = err?.response?.data?.detail;
  if (err?.response?.status === 402) {
    return `Not enough credits, or over the media budget${detail ? `: ${detail}` : '.'}`;
  }
  return detail ?? 'Something went wrong. Try again.';
}

/** First line of a post, shortened, for labels. */
function snippet(text: string, max = 70): string {
  const first = (text ?? '').trim().split('\n')[0] ?? '';
  return first.length > max ? `${first.slice(0, max - 1)}…` : first;
}

/** A post's label: its first line, or a name for an image post with no caption yet. */
function labelOf(post: ComposerPost | undefined, max = 70): string {
  const text = snippet(post?.content ?? '', max);
  if (text) return text;
  return post?.isImagePost ? 'Image post (no caption yet)' : '';
}

/** Alt text limit (the X limit; the server rejects more with a 422). */
const ALT_MAX = 1000;

/**
 * The alt text in a serialized post, whichever key casing the server used.
 *
 * @param post - The post JSON returned by the visual or alt-text endpoints
 * @returns The alt text, or undefined when the response carries none
 */
function altOf(post: Record<string, unknown> | null | undefined): string | undefined {
  const v = post?.imageAltText ?? post?.image_alt_text;
  return typeof v === 'string' ? v : undefined;
}

const isPending = (j: VisualJob) =>
  !(TERMINAL_JOB_STATUSES as readonly string[]).includes(j.status);

/**
 * MEDIA-WIZARD-01: make images for posts and choose one per post.
 *
 * Flow: pick posts → write prompts (editable, no credits) → see the cost against the
 * balance → generate (charged; images render in the background) → choose an image per
 * post, or regenerate. When this workspace can't generate images it shows "Coming soon"
 * and never calls the generators.
 *
 * @param props - Posts to work on, optional preselection, and a choice callback
 */
export function VisualComposer({ posts, preselectedIds, requiredIds, onChosen }: VisualComposerProps) {
  const qc = useQueryClient();
  const postIds = useMemo(() => posts.map((p) => p.id), [posts]);
  const required = useMemo(() => new Set(requiredIds ?? []), [requiredIds]);
  // A lone post is always selected: there is no checkbox to select it with. Required
  // posts (image posts) are always selected too.
  const [selected, setSelected] = useState<Set<string>>(
    () => new Set([...(posts.length === 1 ? postIds : (preselectedIds ?? postIds)), ...(requiredIds ?? [])]),
  );
  // Per post: the prompt of a regeneration whose outcome is unknown, so a retry
  // resends exactly it (its key comes from requestKeys, by the exact items).
  const regenPending = useRef<Record<string, string>>({});
  // Posts with a regeneration in progress. The ref guards synchronously against a
  // double click; the state only drives the disabled button.
  const regenBusyRef = useRef<Set<string>>(new Set());
  const [regenBusy, setRegenBusy] = useState<Set<string>>(new Set());
  const [prompts, setPrompts] = useState<Record<string, string> | null>(null);
  // One idempotency key per distinct request (its exact items), kept for the whole
  // session until that request succeeds. Any retry of a request whose outcome is
  // unknown, even after trying others in between, reuses its key so the server
  // replays it; a new request gets a new key (Codex reviews of 1bc21d0, e747e07).
  const requestKeys = useRef<Map<string, string>>(new Map());
  // Keyed by action as well: a Regenerate is a new image even with the same prompt
  // as a Generate, so the two never share a key (Codex review of 8bc4465).
  const keyFor = (action: 'generate' | 'regenerate', items: VisualItem[]): string => {
    const signature = `${action}:${JSON.stringify(items)}`;
    let key = requestKeys.current.get(signature);
    if (!key) {
      key = newIdempotencyKey(); // one per confirm, reused on its retries
      requestKeys.current.set(signature, key);
    }
    return key;
  };
  const [error, setError] = useState<string | null>(null);
  // Alt text the server told us about (from a choice or a save), by post; wins over the
  // prop. `chosenNow` holds posts whose image was just chosen, before the status refetch.
  const [altServer, setAltServer] = useState<Record<string, string>>({});
  const [chosenNow, setChosenNow] = useState<Set<string>>(new Set());

  const pipelines = useQuery({ queryKey: ['media', 'pipelines'], queryFn: mediaApi.pipelines });
  const imagesAvailable = pipelines.data?.availability?.gen_image?.available === true;
  const imageCredits = pipelines.data?.image_credits ?? 10;

  const balance = useQuery({
    queryKey: ['credits', 'balance'],
    queryFn: () => creditsApi.getBalance(),
    enabled: imagesAvailable,
  });

  const status = useQuery({
    queryKey: ['media', 'visuals', postIds],
    queryFn: () => mediaApi.visualStatus(postIds),
    enabled: imagesAvailable && postIds.length > 0,
    refetchInterval: (q) =>
      (q.state.data as PostVisualStatus[] | undefined)?.some((p) => p.jobs.some(isPending))
        ? 4000
        : false,
  });

  const promptOrder = postIds.filter((id) => prompts && id in prompts);
  const count = promptOrder.length;
  const credits = count * imageCredits;
  const available = balance.data?.balance;
  const tooPoor = available !== undefined && available < credits;

  const writeMut = useMutation({
    mutationFn: (ids: string[]) => mediaApi.visualPrompts(ids),
    onMutate: () => setError(null),
    onSuccess: (items) => {
      setPrompts(Object.fromEntries(items.map((i) => [i.post_id, i.prompt])));
    },
    onError: (e) => setError(errorText(e)),
  });

  const createMut = useMutation({
    mutationFn: ({ items, key }: { items: VisualItem[]; key: string }) =>
      mediaApi.createVisuals(items, key),
    onMutate: () => setError(null),
    onSuccess: (_r, vars) => {
      // A request that succeeded is resolved: sending the same items again later is
      // a deliberate new purchase, so it gets a new key.
      for (const [sig, k] of requestKeys.current) {
        if (k === vars.key) requestKeys.current.delete(sig);
      }
      qc.invalidateQueries({ queryKey: ['media', 'visuals'] });
      qc.invalidateQueries({ queryKey: ['credits', 'balance'] });
    },
    onError: (e) => setError(errorText(e)),
  });

  const chooseMut = useMutation({
    mutationFn: ({ postId, assetId }: { postId: string; assetId: string }) =>
      mediaApi.setPostVisual(postId, assetId),
    onMutate: () => setError(null),
    onSuccess: (post, { postId, assetId }) => {
      const alt = altOf(post);
      if (alt !== undefined) setAltServer((prev) => ({ ...prev, [postId]: alt }));
      setChosenNow((prev) => new Set(prev).add(postId));
      qc.invalidateQueries({ queryKey: ['media', 'visuals'] });
      qc.invalidateQueries({ queryKey: ['posts'] });
      onChosen?.(postId, assetId);
    },
    onError: (e) => setError(errorText(e)),
  });

  const regenerate = async (postId: string) => {
    if (regenBusyRef.current.has(postId)) return;
    regenBusyRef.current.add(postId);
    setRegenBusy(new Set(regenBusyRef.current));
    try {
      const edited = prompts?.[postId]?.trim();
      let prompt = edited || regenPending.current[postId];
      if (!prompt) {
        const [fresh] = await mediaApi.visualPrompts([postId]);
        prompt = fresh?.prompt?.trim();
      }
      if (!prompt) return;
      regenPending.current[postId] = prompt;
      const items = [{ post_id: postId, prompt }];
      await createMut.mutateAsync({ items, key: keyFor('regenerate', items) });
      delete regenPending.current[postId];
    } catch (e) {
      setError(errorText(e));
    } finally {
      regenBusyRef.current.delete(postId);
      setRegenBusy(new Set(regenBusyRef.current));
    }
  };

  if (pipelines.isLoading) {
    return <p className="text-sm text-neutral-500">Checking image generation…</p>;
  }

  // A failed check is not "coming soon": say it failed and let the user retry (Bug #341).
  if (pipelines.isError && !pipelines.data) {
    return (
      <QueryErrorState
        title="Couldn't check image generation"
        error={pipelines.error}
        onRetry={() => void pipelines.refetch()}
        retrying={pipelines.isFetching}
      />
    );
  }

  if (!imagesAvailable) {
    return (
      <div className="flex items-start gap-3 rounded-md border border-neutral-200 bg-neutral-50 p-4 text-sm dark:border-neutral-700 dark:bg-neutral-900">
        <ImageIcon className="mt-0.5 h-5 w-5 shrink-0 text-neutral-400" />
        <div>
          <p className="font-medium text-neutral-800 dark:text-neutral-200">Images: coming soon</p>
          <p className="mt-1 text-neutral-600 dark:text-neutral-400">
            {pipelines.data?.availability?.gen_image?.reason ??
              'Image generation is not set up on this workspace yet.'}
          </p>
        </div>
      </div>
    );
  }

  const statusById = new Map((status.data ?? []).map((s) => [s.post_id, s]));
  const postById = new Map(posts.map((p) => [p.id, p]));
  // Posts with generated images, or a chosen visual even without jobs (alt text applies to it).
  const galleryPosts = (status.data ?? []).filter(
    (s) => s.jobs.length > 0 || !!s.media_asset_id || chosenNow.has(s.post_id),
  );

  return (
    <div className="space-y-5">
      {error && (
        <div role="alert" className="rounded-md border border-red-300 bg-red-50 p-3 text-sm text-red-800 dark:border-red-800 dark:bg-red-950 dark:text-red-200">
          {error}
        </div>
      )}

      {prompts === null ? (
        <section className="space-y-3">
          {posts.length > 1 && (
            <ul className="max-h-64 space-y-1 overflow-y-auto rounded-md border border-neutral-200 p-2 dark:border-neutral-700">
              {posts.map((p) => (
                <li key={p.id}>
                  <label className="flex items-start gap-2 text-sm text-neutral-700 dark:text-neutral-300">
                    <input
                      type="checkbox"
                      className="mt-0.5"
                      checked={selected.has(p.id) || required.has(p.id)}
                      disabled={required.has(p.id)}
                      onChange={(e) => {
                        const next = new Set(selected);
                        if (e.target.checked) next.add(p.id);
                        else next.delete(p.id);
                        setSelected(next);
                      }}
                    />
                    <span>{labelOf(p)}</span>
                  </label>
                </li>
              ))}
            </ul>
          )}
          <Button
            onClick={() => writeMut.mutate(postIds.filter((id) => selected.has(id) || required.has(id)))}
            loading={writeMut.isPending}
            disabled={selected.size === 0}
          >
            Write image prompts
          </Button>
          <p className="text-xs text-neutral-500">
            {CREDITS_PER_IMAGE_PROMPT === 0
              ? "Writing prompts is free. You'll see the cost before anything is generated."
              : `Writing prompts costs ${CREDITS_PER_IMAGE_PROMPT} credits per post. You'll see the image cost before anything is generated.`}
          </p>
        </section>
      ) : (
        <section className="space-y-3">
          {promptOrder.map((id) => (
            <div key={id} className="space-y-1">
              <p className="text-xs font-medium text-neutral-600 dark:text-neutral-400">
                {labelOf(postById.get(id))}
              </p>
              <Textarea
                aria-label={`Image prompt for: ${labelOf(postById.get(id), 40)}`}
                rows={3}
                value={prompts[id]}
                onChange={(e) => setPrompts({ ...prompts, [id]: e.target.value })}
              />
            </div>
          ))}
          <div className="flex flex-wrap items-center gap-3">
            <p className="text-sm text-neutral-700 dark:text-neutral-300">
              {count} {count === 1 ? 'image' : 'images'} · {credits} credits
              {available !== undefined && (
                <span className="text-neutral-500"> (you have {available})</span>
              )}
            </p>
            {tooPoor && <p className="text-sm text-red-600 dark:text-red-400">Not enough credits.</p>}
          </div>
          <div className="flex gap-2">
            <Button
              onClick={() => {
                const items = promptOrder.map((id) => ({ post_id: id, prompt: prompts[id].trim() }));
                createMut.mutate({ items, key: keyFor('generate', items) });
              }}
              loading={createMut.isPending}
              disabled={count === 0 || tooPoor || promptOrder.some((id) => !prompts[id].trim())}
            >
              Generate {count} {count === 1 ? 'image' : 'images'}
            </Button>
            <Button variant="secondary" onClick={() => setPrompts(null)}>
              Back
            </Button>
          </div>
        </section>
      )}

      {galleryPosts.length > 0 && (
        <section aria-label="Images" className="space-y-4">
          {galleryPosts.map((s) => (
            <div key={s.post_id} className="space-y-2">
              <div className="flex items-center justify-between gap-2">
                <p className="text-xs font-medium text-neutral-600 dark:text-neutral-400">
                  {labelOf(postById.get(s.post_id))}
                </p>
                <Button
                  size="xs"
                  variant="outline"
                  onClick={() => regenerate(s.post_id)}
                  disabled={createMut.isPending || regenBusy.has(s.post_id)}
                >
                  Regenerate
                </Button>
              </div>
              <div className="flex flex-wrap gap-3">
                {s.jobs.map((j) => (
                  <JobTile
                    key={j.id}
                    job={j}
                    chosen={!!j.asset_id && statusById.get(s.post_id)?.media_asset_id === j.asset_id}
                    choosing={chooseMut.isPending}
                    onChoose={() =>
                      j.asset_id && chooseMut.mutate({ postId: s.post_id, assetId: j.asset_id })
                    }
                  />
                ))}
              </div>
              {(statusById.get(s.post_id)?.media_asset_id || chosenNow.has(s.post_id)) && (
                <AltTextField
                  key={s.post_id}
                  postId={s.post_id}
                  saved={altServer[s.post_id] ?? postById.get(s.post_id)?.imageAltText ?? ''}
                  onSaved={(text) => {
                    setAltServer((prev) => ({ ...prev, [s.post_id]: text }));
                    // Keep the callers' post lists current so a reopened editor is not stale.
                    qc.invalidateQueries({ queryKey: ['posts'] });
                  }}
                />
              )}
            </div>
          ))}
        </section>
      )}
    </div>
  );
}

interface AltTextFieldProps {
  postId: string;
  /** The alt text as last known to the server. */
  saved: string;
  onSaved: (text: string) => void;
}

/**
 * Editable alt text for a post's chosen image. Saves on blur (only when changed) and
 * shows "Saved" or the server's error.
 *
 * @param props - The post, its last-known alt text, and a callback after a save
 */
function AltTextField({ postId, saved, onSaved }: AltTextFieldProps) {
  const [draft, setDraft] = useState<string | null>(null);
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);
  const value = draft ?? saved;

  // Latest props/state for the unmount flush, and the value last sent (no double save).
  const latest = useRef({ draft, saved, postId, onSaved });
  useEffect(() => {
    latest.current = { draft, saved, postId, onSaved };
  });
  const sent = useRef<string | null>(null);
  const mounted = useRef(true);

  const save = async () => {
    if (draft === null || draft === saved || draft === sent.current) return;
    sent.current = draft;
    try {
      const post = await postsApi.updateAltText(postId, draft);
      onSaved(post?.imageAltText ?? draft);
      if (mounted.current) {
        setDraft(null);
        setNote({ ok: true, text: 'Saved' });
      }
    } catch (e) {
      sent.current = null;
      if (mounted.current) setNote({ ok: false, text: errorText(e) });
    }
  };

  // Closing the dialog unmounts the field without a blur: save a pending edit then.
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      const { draft: d, saved: s, postId: id, onSaved: done } = latest.current;
      if (d === null || d === s || d === sent.current) return;
      sent.current = d;
      postsApi
        .updateAltText(id, d)
        .then((post) => done(post?.imageAltText ?? d))
        .catch((e: unknown) => {
          // The dialog is gone, so there is nowhere to show it; never swallow it.
          console.error(`Failed to save alt text for post ${id} on close:`, e);
        });
    };
  }, []);

  return (
    <div className="space-y-1">
      <label className="block text-xs font-medium text-neutral-600 dark:text-neutral-400">
        Alt text (describes the image for screen readers)
        <Textarea
          rows={2}
          maxLength={ALT_MAX}
          value={value}
          onChange={(e) => {
            setDraft(e.target.value.slice(0, ALT_MAX));
            setNote(null);
          }}
          onBlur={save}
          className="mt-1 bg-white dark:bg-neutral-900"
        />
      </label>
      {note && (
        <p
          role={note.ok ? 'status' : 'alert'}
          className={`text-xs ${note.ok ? 'text-green-700 dark:text-green-400' : 'text-red-600 dark:text-red-400'}`}
        >
          {note.text}
        </p>
      )}
    </div>
  );
}

interface JobTileProps {
  job: VisualJob;
  chosen: boolean;
  choosing: boolean;
  onChoose: () => void;
}

/** One generated image (or its rendering / failed state). */
function JobTile({ job, chosen, choosing, onChoose }: JobTileProps) {
  const [broken, setBroken] = useState(false);
  const box = 'flex h-32 w-32 flex-col items-center justify-center rounded-md border text-xs';
  if (job.status === 'failed' || job.status === 'canceled') {
    return (
      <div className={`${box} border-red-200 bg-red-50 p-2 text-center text-red-700 dark:border-red-900 dark:bg-red-950 dark:text-red-300`} title={job.error ?? undefined}>
        Couldn't make this image{job.status === 'failed' ? '. Your credits were refunded.' : ' (canceled).'}
      </div>
    );
  }
  if (job.status !== 'done') {
    return (
      <div className={`${box} border-neutral-200 text-neutral-500 dark:border-neutral-700`}>
        <Loader2 className="mb-1 h-4 w-4 animate-spin" />
        Rendering…
      </div>
    );
  }
  return (
    <div className="w-32 space-y-1">
      {job.thumbnail_url && !broken ? (
        <img
          src={job.thumbnail_url}
          alt="Generated image"
          onError={() => setBroken(true)}
          className={`h-32 w-32 rounded-md border object-cover ${chosen ? 'border-primary-500 ring-2 ring-primary-500' : 'border-neutral-200 dark:border-neutral-700'}`}
        />
      ) : (
        <div className={`${box} border-neutral-200 text-neutral-500 dark:border-neutral-700`}>Preview unavailable</div>
      )}
      {chosen ? (
        <p className="text-center text-xs font-medium text-primary-600 dark:text-primary-400">Chosen</p>
      ) : (
        <Button size="xs" variant="secondary" className="w-full" onClick={onChoose} disabled={choosing}>
          Use this image
        </Button>
      )}
    </div>
  );
}
