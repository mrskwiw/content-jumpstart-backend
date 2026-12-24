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
