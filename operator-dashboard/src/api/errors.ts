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
