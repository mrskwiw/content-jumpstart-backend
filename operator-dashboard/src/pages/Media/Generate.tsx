import { useEffect, useMemo, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, useNavigate } from 'react-router-dom';
import { toast } from 'sonner';
import { AlertCircle } from 'lucide-react';
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/Card';
import { Button } from '@/components/ui/Button';
import { Input } from '@/components/ui/Input';
import { Textarea } from '@/components/ui/Textarea';
import { QueryErrorState } from '@/components/ui/QueryErrorState';
import { mediaApi, Estimate, GenerateBody } from '@/api/media';
import { newIdempotencyKey } from '@/utils/idempotency';
import { getApiErrorMessage, getErrorStatus } from '@/utils/apiError';

// MEDIA-WIZARD-01 step 9: which types this instance can run comes from the server
// (GET /api/media/pipelines → availability), per type. Unavailable types stay listed
// so the roadmap is visible, but are disabled and labelled "Coming soon"; the server
// refuses them on confirm anyway.
// Pipelines that generate from a prompt/script vs. standalone ops on an existing asset.
const PIPELINES = [
  { id: 'talking_head', label: 'Talking-head video (HeyGen)' },
  { id: 'cinematic', label: 'Cinematic b-roll (Kling + stitch)' },
  { id: 'audio_only', label: 'Voiceover only (TTS)' },
] as const;
const AUDIO_OPS = [
  { id: 'audio_clean', label: 'Clean / de-noise (Voice Isolator)' },
  { id: 'audio_master', label: 'Loudness master (Auphonic)' },
  { id: 'dub', label: 'Dub / translate (ElevenLabs)' },
] as const;

// Image (Flux) is deliberately NOT in the type list above (Bug #303): it can never be
// estimated or started from this page (the server refuses it here), so offering it only
// produced a dead "Estimate cost" button. Images are made from posts in Content Review.
const IMAGE_TYPE = 'gen_image';
/** Used until the server reports its own limit (GET /api/media/pipelines `max_script_chars`). */
const DEFAULT_MAX_SCRIPT = 5000;

const usd = (cents: number) => `$${(cents / 100).toFixed(2)}`;


/** Inline required-field message, referenced by the field's aria-describedby. */
function FieldError({ id, message }: { id: string; message?: string }) {
  if (!message) return null;
  return (
    <span id={`${id}-error`} className="mt-1 block text-xs text-rose-600 dark:text-rose-400">
      {message}
    </span>
  );
}

export default function MediaGenerate() {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const pipelines = useQuery({ queryKey: ['media', 'pipelines'], queryFn: mediaApi.pipelines });
  // "Coming soon" is only for what the API says is unavailable; a failed load is an error (Bug #341).
  const loadFailed = pipelines.isError && !pipelines.data;
  const availability = pipelines.data?.availability ?? {};
  const dryRun = pipelines.data?.dry_run === true;
  const maxScript = pipelines.data?.max_script_chars ?? DEFAULT_MAX_SCRIPT;
  const isAvailable = (id: string) => availability[id]?.available === true;
  // Images are charged per image and made from posts (VisualComposer → POST
  // /api/media/visuals); the server refuses them here, so they're never selectable.
  const imagesFromPosts = isAvailable(IMAGE_TYPE);
  const isSelectable = (id: string) => id !== IMAGE_TYPE && isAvailable(id);
  const SCRIPT_ID = 'media-script';
  const SCENES_ID = 'media-scenes';
  const SOURCE_ID = 'media-source-asset';
  const allTypes = [...PIPELINES, ...AUDIO_OPS];
  const firstAvailable = allTypes.find((t) => isSelectable(t.id))?.id ?? null;
  const anyAvailable = firstAvailable !== null;
  const unavailable = allTypes.filter((t) => !isAvailable(t.id) && availability[t.id]);

  const [choice, setChoice] = useState<string>('talking_head');
  // Once availability loads, move off a type this instance can't run.
  useEffect(() => {
    if (firstAvailable && !isSelectable(choice)) setChoice(firstAvailable);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [firstAvailable]);
  const [script, setScript] = useState('');
  const [scenes, setScenes] = useState('');
  const [sourceAssetId, setSourceAssetId] = useState('');
  const [targetLang, setTargetLang] = useState('es');
  const [estimate, setEstimate] = useState<Estimate | null>(null);
  // Bug #303: required-field errors are shown on screen (inline + a summary by the button),
  // not swallowed by a disabled button. Set on a submit attempt, cleared as the user fixes them.
  const [submitted, setSubmitted] = useState(false);
  const formRef = useRef<HTMLFormElement>(null);
  const estimateRef = useRef<HTMLDivElement>(null);

  // Bug #305: once an estimate arrives, move focus to it so keyboard / screen-reader
  // users land on the cost and the Confirm button instead of being left on "Estimate".
  useEffect(() => {
    if (estimate) estimateRef.current?.focus();
  }, [estimate]);

  const isAudioOp = AUDIO_OPS.some((o) => o.id === choice);

  const body = useMemo<GenerateBody>(() => {
    const spec: Record<string, unknown> = {};
    if (choice === 'cinematic') {
      spec.scenes = scenes.split('\n').map((s) => s.trim()).filter(Boolean);
      if (script.trim()) spec.script = script.trim();
    } else if (isAudioOp) {
      spec.source_asset_id = sourceAssetId.trim();
      if (choice === 'dub') spec.target_lang = targetLang.trim();
    } else {
      spec.script = script.trim();
    }
    return isAudioOp ? { kind: choice, spec, confirm: false } : { pipeline: choice, spec, confirm: false };
  }, [choice, script, scenes, sourceAssetId, targetLang, isAudioOp]);

  const estimateMut = useMutation({
    mutationFn: () => mediaApi.generate({ ...body, confirm: false }),
    onSuccess: (r) => {
      confirmKey.current = null;
      setEstimate(r.estimate);
    },
    onError: (e: unknown) => toast.error(getApiErrorMessage(e, 'Estimate failed')),
  });

  // One idempotency key per confirmed estimate (#308): a double click or a retry resends the
  // same key, so the server starts one run. A new estimate is a new decision, so a new key.
  const confirmKey = useRef<string | null>(null);
  // Set synchronously on click: React Query's isPending flips a tick later, which is long
  // enough for a fast double click to send two requests.
  const confirmInFlight = useRef(false);

  // Editing the request after the estimate makes it a different request: a different key.
  useEffect(() => {
    confirmKey.current = null;
  }, [body]);

  const confirmMut = useMutation({
    mutationFn: () => {
      confirmKey.current ??= newIdempotencyKey();
      return mediaApi.generate({ ...body, confirm: true, idempotency_key: confirmKey.current });
    },
    onSettled: () => {
      confirmInFlight.current = false;
    },
    onSuccess: (r) => {
      qc.invalidateQueries({ queryKey: ['media', 'jobs'] });
      qc.invalidateQueries({ queryKey: ['credits'] }); // the run may have spent credits
      toast.success('Media job started');
      confirmKey.current = null;
      setEstimate(null);
      if (r.root_job?.pipeline_run_id) navigate(`/dashboard/media/jobs?run=${r.root_job.pipeline_run_id}`);
      else navigate('/dashboard/media/jobs');
    },
    onError: (e: unknown) => {
      const detail = getApiErrorMessage(e, 'Submit failed');
      toast.error(getErrorStatus(e) === 402 ? `Over budget: ${detail}` : detail);
    },
  });

  /** Required-field problems for the current type, in on-screen order. */
  const fieldErrors = useMemo(() => {
    const errs: { id: string; message: string }[] = [];
    if (choice === 'cinematic' && scenes.trim().length === 0) {
      errs.push({ id: SCENES_ID, message: 'At least one scene is required' });
    } else if (isAudioOp && sourceAssetId.trim().length === 0) {
      errs.push({ id: SOURCE_ID, message: 'Source asset id is required' });
    } else if (!isAudioOp && choice !== 'cinematic' && script.trim().length === 0) {
      errs.push({ id: SCRIPT_ID, message: 'Script is required' });
    }
    if (!isAudioOp && script.trim().length > maxScript && !errs.some((e) => e.id === SCRIPT_ID)) {
      errs.push({
        id: SCRIPT_ID,
        message: `Script is too long (${script.trim().length.toLocaleString()} characters). The limit is ${maxScript.toLocaleString()}.`,
      });
    }
    return errs;
  }, [choice, isAudioOp, scenes, sourceAssetId, script, maxScript, SCENES_ID, SOURCE_ID, SCRIPT_ID]);

  const errorFor = (id: string) => (submitted ? fieldErrors.find((e) => e.id === id)?.message : undefined);
  /** aria wiring for a field: invalid flag + a pointer to its inline message. */
  const a11y = (id: string) => ({
    id,
    variant: errorFor(id) ? ('error' as const) : undefined,
    'aria-invalid': errorFor(id) ? (true as const) : undefined,
    'aria-describedby': errorFor(id) ? `${id}-error` : undefined,
  });

  /** Validates, then either focuses the first invalid field or requests the estimate. */
  const handleSubmit = () => {
    setSubmitted(true);
    if (fieldErrors.length > 0) {
      formRef.current?.querySelector<HTMLElement>(`#${fieldErrors[0].id}`)?.focus();
      return;
    }
    estimateMut.mutate();
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-slate-900 dark:text-slate-100">Generate media</h1>
        <p className="text-sm text-slate-600 dark:text-slate-400">
          Turn a script or prompt into finished audio/video. Review the cost estimate, then confirm to
          start — renders run in the background on the Jobs page.
        </p>
      </div>

      {dryRun && (
        <div
          role="status"
          className="flex items-start gap-3 rounded-md border border-sky-300 bg-sky-50 p-4 text-sm text-sky-900 dark:border-sky-700 dark:bg-sky-950 dark:text-sky-200"
        >
          <AlertCircle className="mt-0.5 h-5 w-5 shrink-0" />
          <div>
            <p className="font-medium">Dry-run mode</p>
            <p className="mt-1 text-sky-800 dark:text-sky-300">
              Providers are stubbed on this workspace: jobs produce placeholder output, nothing is
              billed, and no credits are used.
            </p>
          </div>
        </div>
      )}

      {!pipelines.isLoading && !loadFailed && !anyAvailable && !imagesFromPosts && (
        <div className="flex items-start gap-3 rounded-md border border-amber-300 bg-amber-50 p-4 text-sm text-amber-900 dark:border-amber-700 dark:bg-amber-950 dark:text-amber-200">
          <AlertCircle className="mt-0.5 h-5 w-5 shrink-0" />
          <div>
            <p className="font-medium">Media generation is coming soon</p>
            <p className="mt-1 text-amber-800 dark:text-amber-300">
              Image, video, and voiceover generation aren't set up on this workspace yet. Existing
              jobs are still visible on the <span className="font-medium">Jobs</span> page.
            </p>
          </div>
        </div>
      )}

      {loadFailed ? (
        <QueryErrorState
          title="Couldn't load media generation options"
          error={pipelines.error}
          onRetry={() => void pipelines.refetch()}
          retrying={pipelines.isFetching}
        />
      ) : (
      <Card>
        <CardHeader>
          <CardTitle>What to make</CardTitle>
        </CardHeader>
        <CardContent>
          <form
            ref={formRef}
            noValidate
            className="space-y-4"
            onSubmit={(e) => {
              e.preventDefault();
              handleSubmit();
            }}
          >
            <fieldset disabled={!anyAvailable} className="space-y-4 disabled:opacity-60">
            <label className="block text-sm">
              <span className="mb-1 block font-medium text-slate-700 dark:text-slate-300">Type</span>
              <select
                className="w-full rounded-md border border-neutral-300 bg-white px-3 py-2 text-sm dark:border-neutral-600 dark:bg-neutral-900"
                value={choice}
                onChange={(e) => {
                  setChoice(e.target.value);
                  setEstimate(null);
                  setSubmitted(false);
                }}
              >
                <optgroup label="Generate">
                  {PIPELINES.map((p) => (
                    <option key={p.id} value={p.id} disabled={!isSelectable(p.id)}>
                      {isAvailable(p.id) ? p.label : `${p.label} — Coming soon`}
                    </option>
                  ))}
                </optgroup>
                <optgroup label="Process an existing audio asset">
                  {AUDIO_OPS.map((o) => (
                    <option key={o.id} value={o.id} disabled={!isSelectable(o.id)}>
                      {isAvailable(o.id) ? o.label : `${o.label} — Coming soon`}
                    </option>
                  ))}
                </optgroup>
              </select>
            </label>
            {imagesFromPosts && (
              <p className="text-xs text-slate-600 dark:text-slate-400">
                Images (Flux) aren't made on this page: they're created from a post. Use{' '}
                <span className="font-medium">Add visual</span> in{' '}
                <Link to="/dashboard/content-review" className="font-medium underline">
                  Content Review
                </Link>
                , or the Visuals step of the content wizard.
              </p>
            )}
            {unavailable.length > 0 && (
              <ul className="space-y-0.5 text-xs text-slate-500 dark:text-slate-400">
                {unavailable.map((t) => (
                  <li key={t.id}>
                    <span className="font-medium">{t.label}:</span>{' '}
                    {availability[t.id]?.reason ?? 'Coming soon'}
                  </li>
                ))}
              </ul>
            )}

            {choice === 'cinematic' && (
              <div>
              <label className="block text-sm">
                <span className="mb-1 block font-medium text-slate-700 dark:text-slate-300">
                  Scenes (one prompt per line — each becomes a clip)
                </span>
                <Textarea
                  {...a11y(SCENES_ID)}
                  rows={4}
                  value={scenes}
                  onChange={(e) => setScenes(e.target.value)}
                  placeholder={'a city skyline at dawn\na coffee being poured, slow motion'}
                />
              </label>
              <FieldError id={SCENES_ID} message={errorFor(SCENES_ID)} />
              </div>
            )}

            {isAudioOp ? (
              <>
                <div>
                <label className="block text-sm">
                  <span className="mb-1 block font-medium text-slate-700 dark:text-slate-300">
                    Source asset id (a media asset you own)
                  </span>
                  <Input
                    {...a11y(SOURCE_ID)}
                    value={sourceAssetId}
                    onChange={(e) => setSourceAssetId(e.target.value)}
                    placeholder="asset id from a previous job"
                  />
                </label>
                <FieldError id={SOURCE_ID} message={errorFor(SOURCE_ID)} />
                </div>
                {choice === 'dub' && (
                  <label className="block text-sm">
                    <span className="mb-1 block font-medium text-slate-700 dark:text-slate-300">
                      Target language
                    </span>
                    <Input value={targetLang} onChange={(e) => setTargetLang(e.target.value)} placeholder="es" />
                  </label>
                )}
              </>
            ) : (
              <div>
              <label className="block text-sm">
                <span className="mb-1 block font-medium text-slate-700 dark:text-slate-300">
                  {choice === 'cinematic' ? 'Voiceover script (optional)' : 'Script'}
                </span>
                <Textarea
                  {...a11y(SCRIPT_ID)}
                  rows={4}
                  value={script}
                  onChange={(e) => setScript(e.target.value)}
                  placeholder="What should it say?"
                />
              </label>
              <p
                className={`mt-1 text-xs ${script.length > maxScript ? 'text-red-600' : 'text-slate-500'}`}
              >
                {script.length.toLocaleString()} / {maxScript.toLocaleString()}
              </p>
              <FieldError id={SCRIPT_ID} message={errorFor(SCRIPT_ID)} />
              </div>
            )}

            {submitted && fieldErrors.length > 0 && (
              <div
                role="alert"
                className="rounded-md border border-rose-300 bg-rose-50 p-3 text-sm text-rose-800 dark:border-rose-700 dark:bg-rose-950 dark:text-rose-200"
              >
                <p className="font-medium">Fix the following before estimating the cost:</p>
                <ul className="mt-1 list-disc pl-5">
                  {fieldErrors.map((e) => (
                    <li key={e.id}>{e.message}</li>
                  ))}
                </ul>
              </div>
            )}

            <Button type="submit" loading={estimateMut.isPending} disabled={!isSelectable(choice)}>
              {anyAvailable ? 'Estimate cost' : 'Coming soon'}
            </Button>
            </fieldset>
          </form>
        </CardContent>
      </Card>
      )}

      {estimate && (
        <Card ref={estimateRef} tabIndex={-1} aria-label="Cost estimate" className="outline-none">
          <CardHeader>
            <CardTitle>
              {dryRun ? 'Estimate — dry run, no charge' : `Estimate — ${usd(estimate.total_cost_cents)}`}
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-3">
            <ul className="divide-y divide-neutral-200 text-sm dark:divide-neutral-800">
              {estimate.stages.map((s, i) => (
                <li key={i} className="flex justify-between py-1.5">
                  <span className="text-slate-700 dark:text-slate-300">
                    {s.kind} <span className="text-slate-400">· {s.provider}</span>
                  </span>
                  {!dryRun && <span className="tabular-nums text-slate-500">{usd(s.cost_cents)}</span>}
                </li>
              ))}
            </ul>
            {dryRun && (
              <p className="text-sm font-medium text-slate-700 dark:text-slate-300">Credit cost: 0 credits</p>
            )}
            <p className="text-xs text-slate-500">
              {dryRun
                ? 'Dry run: no provider is called, so nothing is billed.'
                : 'Estimated maximum; actual spend is billed per provider and shown on each job.'}
            </p>
            <div className="flex gap-2">
              <Button
                loading={confirmMut.isPending}
                onClick={() => {
                  if (confirmInFlight.current) return;
                  confirmInFlight.current = true;
                  confirmMut.mutate();
                }}
              >
                {dryRun ? 'Confirm & start (dry run)' : <>Confirm &amp; start ({usd(estimate.total_cost_cents)})</>}
              </Button>
              <Button variant="secondary" onClick={() => setEstimate(null)}>
                Cancel
              </Button>
            </div>
          </CardContent>
        </Card>
      )}

    </div>
  );
}
