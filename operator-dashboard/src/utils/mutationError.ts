import { getApiErrorMessage } from '@/utils/apiError';
import { getHttpStatus } from '@/api/errors';

const GENERIC = 'Please try again.';

/**
 * The friendly reason a request failed, for a toast.
 *
 * HTTP failures use the server's own message (a 429 says when to retry, e.g. "try again in
 * 30 seconds"); a 5xx or a thrown non-HTTP error becomes generic copy, so raw exception or
 * axios text ("Request failed with status code 500") never reaches the user.
 *
 * @param error - Whatever the request rejected with.
 * @returns A sentence fragment fit for a toast.
 */
export function failureReason(error: unknown): string {
  const status = getHttpStatus(error);
  if (status === undefined) {
    const code = (error as { code?: unknown } | null)?.code;
    return code === 'ERR_NETWORK' ? 'Check your connection and try again.' : GENERIC;
  }
  if (status >= 500) return 'Something went wrong on our side. Please try again.';
  return getApiErrorMessage(error, GENERIC);
}

/**
 * A toast message that says what failed and why.
 *
 * @param what - What the user was trying to do, e.g. `Couldn't refresh metrics`.
 * @param error - Whatever the request rejected with.
 * @returns e.g. `Couldn't refresh metrics. Too many requests. Please try again in 30 seconds.`
 */
export function failureMessage(what: string, error: unknown): string {
  return `${what}. ${failureReason(error)}`;
}
