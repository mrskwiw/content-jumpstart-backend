import { getHttpStatus } from '@/api/errors';

/** Backend limit for a project name (characters). */
export const PROJECT_NAME_MAX = 255;

/**
 * Builds the name for a cloned project.
 *
 * @param name - The source project's name.
 * @returns `Copy of <name>`, truncated to the 255-character name limit.
 */
export function cloneName(name: string): string {
  return `Copy of ${name}`.slice(0, PROJECT_NAME_MAX);
}

/**
 * Maps a failed project action to a friendly toast message (never a raw exception string).
 *
 * @param error - Anything thrown by the API call.
 * @param fallback - Message for errors without a more specific mapping.
 * @returns A user-facing message.
 */
export function projectActionError(error: unknown, fallback: string): string {
  const status = getHttpStatus(error);
  if (status === 429) return 'Too many requests — try again shortly';
  if (status === 403) return 'You do not have permission to do that.';
  if (status === 404) return 'This project no longer exists. Refresh the page.';
  if (status === 422) return 'Some values were not accepted. Check the form and try again.';
  return fallback;
}
