/**
 * Maps API error responses to user-readable messages.
 * Provides specific, actionable error messages instead of generic fallbacks.
 */

interface ApiErrorResponse {
  detail?: string | { message?: string; code?: string };
  message?: string;
}

const STATUS_MESSAGES: Record<number, string> = {
  400: 'Invalid request. Please check your input and try again.',
  401: 'Your session has expired. Please log in again.',
  403: 'You do not have permission to perform this action.',
  404: 'The requested resource was not found.',
  409: 'This action conflicts with existing data. Please refresh and try again.',
  422: 'Validation failed. Please check your input values.',
  429: 'Too many requests. Please wait a moment before trying again.',
  500: 'Server error. Please try again or contact support if the issue persists.',
  502: 'Service temporarily unavailable. Please try again in a moment.',
  503: 'Service temporarily unavailable. Please try again in a moment.',
};

interface HttpErrorShape {
  response?: {
    status?: number;
    headers?: Record<string, unknown>;
    data?: { error?: { retry_after?: unknown } };
  };
}

/**
 * Read the HTTP status from an Axios-style error, or `undefined` when there is none.
 */
export function getErrorStatus(error: unknown): number | undefined {
  if (!error || typeof error !== 'object' || !('response' in error)) return undefined;
  const status = (error as HttpErrorShape).response?.status;
  return typeof status === 'number' ? status : undefined;
}

/**
 * True when the server refused the request with 429 Too Many Requests (Bug #301).
 */
export function isRateLimitError(error: unknown): boolean {
  return getErrorStatus(error) === 429;
}

/**
 * Seconds until a rate-limited request may be retried, or `null` when unknown.
 *
 * Prefers the backend's `error.retry_after` body field (always readable) over the
 * `Retry-After` header, which a cross-origin deployment hides from JS unless exposed.
 */
export function getRetryAfterSeconds(error: unknown): number | null {
  if (!isRateLimitError(error)) return null;
  const response = (error as HttpErrorShape).response;
  const fromBody = Number(response?.data?.error?.retry_after);
  if (Number.isFinite(fromBody) && fromBody > 0) return Math.ceil(fromBody);
  const header = response?.headers?.['retry-after'] ?? response?.headers?.['Retry-After'];
  const fromHeader = Number(header);
  if (Number.isFinite(fromHeader) && fromHeader > 0) return Math.ceil(fromHeader);
  return null;
}

/**
 * Render a wait as "N second(s)" under a minute, else rounded-up "N minute(s)".
 */
function formatWait(seconds: number): string {
  if (seconds < 60) return `${seconds} second${seconds === 1 ? '' : 's'}`;
  const minutes = Math.ceil(seconds / 60);
  return `${minutes} minute${minutes === 1 ? '' : 's'}`;
}

/**
 * Extract a human-readable message from an API error.
 * Checks for structured backend error details before falling back to status codes.
 */
export function getApiErrorMessage(error: unknown, fallback = 'An unexpected error occurred.'): string {
  if (!error || typeof error !== 'object') return fallback;

  // Axios-style error with response
  if ('response' in error) {
    const response = (error as { response?: { status?: number; data?: ApiErrorResponse } }).response;
    if (response) {
      const { status, data } = response;

      // Rate limited: say when to retry, from the server's own window (Bug #301).
      if (status === 429) {
        const wait = getRetryAfterSeconds(error);
        return wait !== null
          ? `Too many requests. Please try again in ${formatWait(wait)}.`
          : STATUS_MESSAGES[429];
      }

      // Backend detail string (FastAPI default)
      if (data?.detail) {
        if (typeof data.detail === 'string') return data.detail;
        if (typeof data.detail === 'object' && data.detail.message) return data.detail.message;
      }

      // Backend message string
      if (data?.message) return data.message;

      // Status code fallback
      if (status && STATUS_MESSAGES[status]) return STATUS_MESSAGES[status];
    }
  }

  // Network error
  if ('code' in error && (error as { code: string }).code === 'ERR_NETWORK') {
    return 'Network error. Please check your connection and try again.';
  }

  // Standard Error object
  if (error instanceof Error && error.message && error.message !== 'Network Error') {
    return error.message;
  }

  return fallback;
}
