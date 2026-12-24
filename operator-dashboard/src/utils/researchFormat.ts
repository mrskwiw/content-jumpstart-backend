/**
 * Display helpers shared by the research and media pages.
 */

/**
 * Formats a duration in (possibly fractional) seconds as `42s`, `18m 51s` or `1h 2m`.
 *
 * @param seconds - Duration in seconds; missing, zero, negative or non-finite gives an em dash.
 */
export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds) || seconds <= 0) {
    return '—';
  }
  const total = Math.round(seconds);
  if (total < 60) return `${total}s`;
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  if (hours > 0) return `${hours}h ${minutes}m`;
  return `${minutes}m ${total % 60}s`;
}

const ACRONYMS = new Set(['seo', 'icp', 'api', 'url', 'ai', 'cta']);

/**
 * Turns a raw enum or key into readable words.
 *
 * - Strings that already contain whitespace are returned unchanged (labels such as
 *   "SEO Keyword Research" keep their capitalisation).
 * - snake_case (`competitive_analysis`) becomes Title Case ("Competitive Analysis").
 * - camelCase (`marketShare`) is split at its word boundaries and becomes sentence
 *   case ("Market share"); known acronyms stay upper-case in both forms.
 *
 * @param value - Raw enum string; empty/undefined gives an empty string.
 */
export function humanizeEnum(value: string | null | undefined): string {
  if (!value) return '';
  if (/\s/.test(value)) return value;
  const isSnake = value.includes('_');
  const words = value
    .replace(/([a-z0-9])([A-Z])/g, '$1_$2')
    .split('_')
    .filter((w) => w.length > 0)
    .map((w) => w.toLowerCase());
  return words
    .map((w, i) => {
      if (ACRONYMS.has(w)) return w.toUpperCase();
      if (!isSnake && i > 0) return w;
      return w.charAt(0).toUpperCase() + w.slice(1);
    })
    .join(' ');
}

/** Shown for any job error that is not one of the known cases; never provider or server text. */
export const GENERIC_JOB_ERROR =
  'This job failed. Try again, or contact support if it keeps failing.';

/**
 * Turns a raw media-job error into something a user can act on. Known cases (provider not
 * set up, timeouts, rate limits, credits, interrupted submissions, an earlier failed
 * stage) get a plain-language message; anything else gets {@link GENERIC_JOB_ERROR}. Raw
 * provider or server text is never returned.
 *
 * @param message - The job's `error_message`.
 * @returns The user-facing message, or `null` when there is no error.
 */
export function friendlyJobError(message: string | null | undefined): string | null {
  if (!message) return null;
  if (
    /\b[A-Z][A-Z0-9]*(_[A-Z0-9]+)+\b.*\bnot set\b/.test(message) ||
    /isn't configured|not implemented yet|MEDIA_DRY_RUN/i.test(message)
  ) {
    return "This media provider isn't set up on this workspace yet. Contact your administrator.";
  }
  if (/^Upstream stage .* failed/i.test(message)) {
    return "An earlier step failed, so this step didn't run.";
  }
  if (/Submission was interrupted/i.test(message)) {
    return "This job was interrupted before it finished and wasn't retried, to avoid a duplicate charge. Start it again if you still need it.";
  }
  if (/timed? ?out|timeout/i.test(message)) {
    return 'This step took too long and was stopped. Try again.';
  }
  if (/rate.?limit|too many requests|\b429\b/i.test(message)) {
    return 'The media provider is busy right now. Try again in a few minutes.';
  }
  if (/insufficient|not enough credits|budget/i.test(message)) {
    return "There weren't enough credits to run this step.";
  }
  if (/cancell?ed/i.test(message)) {
    return 'This job was canceled.';
  }
  if (/storage/i.test(message)) {
    return "The generated file couldn't be saved yet. This will be retried automatically.";
  }
  return GENERIC_JOB_ERROR;
}
