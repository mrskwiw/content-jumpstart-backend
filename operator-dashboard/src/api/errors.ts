/**
 * Extracts the HTTP status code from an axios-style error.
 *
 * @param error - Anything thrown by an API call.
 * @returns The response status, or undefined when the error has none (network error, non-HTTP error).
 */
export function getHttpStatus(error: unknown): number | undefined {
  if (typeof error !== 'object' || error === null || !('response' in error)) return undefined;
  const response = (error as { response?: unknown }).response;
  if (typeof response !== 'object' || response === null || !('status' in response)) return undefined;
  const status = (response as { status?: unknown }).status;
  return typeof status === 'number' ? status : undefined;
}

/** Converts a snake_case API field name to the camelCase name the forms use. */
function toCamelCase(name: string): string {
  return name.replace(/_([a-z])/g, (_, c: string) => c.toUpperCase());
}

/**
 * Extracts per-field validation messages from a FastAPI 422 response.
 *
 * FastAPI reports `detail: [{ loc: ['body', 'email'], msg: '...' }]`. Each entry is keyed
 * by the last `loc` segment in camelCase; the first message per field wins.
 *
 * @param error - Anything thrown by an API call.
 * @returns Field name to message; empty when the error is not a 422 with field detail.
 */
export function getFieldErrors(error: unknown): Record<string, string> {
  if (getHttpStatus(error) !== 422) return {};
  const data = (error as { response?: { data?: unknown } }).response?.data;
  const detail = typeof data === 'object' && data !== null ? (data as { detail?: unknown }).detail : undefined;
  if (!Array.isArray(detail)) return {};
  const result: Record<string, string> = {};
  for (const entry of detail) {
    if (typeof entry !== 'object' || entry === null) continue;
    const { loc, msg } = entry as { loc?: unknown; msg?: unknown };
    if (!Array.isArray(loc) || loc.length === 0 || typeof msg !== 'string') continue;
    const field = toCamelCase(String(loc[loc.length - 1]));
    if (!(field in result)) result[field] = msg.replace(/^Value error, /, '');
  }
  return result;
}

const INVALID_INPUT_MESSAGE = 'That input was invalid. Please check it and try again.';

/**
 * Turns an API error `detail` of any shape into display text, so it can never be rendered
 * as a React child object (React error #31).
 *
 * A string is returned as is. A FastAPI 422 array yields the `msg` of each entry
 * (without pydantic's "Value error, " prefix) joined with "; ". An object yields its
 * `msg` or `message`. Anything else falls back to a generic message.
 *
 * @param detail - The `detail` field of an error response body.
 * @returns A non-empty string safe to render.
 */
export function formatApiError(detail: unknown): string {
  if (typeof detail === 'string') return detail.trim() ? detail : INVALID_INPUT_MESSAGE;
  const clean = (m: string): string => m.replace(/^Value error, /, '');
  if (Array.isArray(detail)) {
    const messages = detail
      .map((entry) => {
        if (typeof entry === 'string') return entry;
        if (typeof entry === 'object' && entry !== null) {
          const { msg } = entry as { msg?: unknown };
          if (typeof msg === 'string') return clean(msg);
        }
        return '';
      })
      .filter((m) => m.length > 0);
    return messages.length > 0 ? messages.join('; ') : INVALID_INPUT_MESSAGE;
  }
  if (typeof detail === 'object' && detail !== null) {
    const { msg, message } = detail as { msg?: unknown; message?: unknown };
    if (typeof msg === 'string' && msg) return clean(msg);
    if (typeof message === 'string' && message) return message;
  }
  return INVALID_INPUT_MESSAGE;
}
