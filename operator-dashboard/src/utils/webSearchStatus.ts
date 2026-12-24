/**
 * Display helpers for the instance's web-search keys (#345, Task 23).
 *
 * Kept out of `@/api/settings` so tests that mock the API module still get them.
 */

import type { WebSearchKeySource } from '@/api/settings';

/** A key saved by an admin in the app (as opposed to the deploy environment). */
export const KEY_SAVED_IN_APP: WebSearchKeySource = 'app';

/**
 * Human label for a web-search key's status.
 *
 * @param configured - Whether the key is configured
 * @param source - Where it comes from, when configured
 * @returns "Not configured", or "Configured — saved in app" / "Configured — deploy environment"
 */
export function webSearchKeyStatus(configured: boolean, source?: WebSearchKeySource | null): string {
  if (!configured) return 'Not configured';
  if (source === 'environment') return 'Configured — deploy environment';
  if (source === 'app') return 'Configured — saved in app';
  return 'Configured';
}

/** Shown to non-admins wherever web-search keys would be edited. */
export const WEB_SEARCH_ADMIN_ONLY = 'Only an admin can change web search keys';
