import { authApi } from './auth';

/**
 * One-time upgrade of a pre-cookie session (AUTH-COOKIES spec §8.4).
 *
 * Remove 7 days after the AUTH-COOKIES deploy (the refresh-token lifetime); by then
 * no stored legacy token can still be valid. Tracked in `TODO.md`.
 */

/** Outcome of {@link upgradeLegacySession}. */
export type LegacyUpgradeResult = 'upgraded' | 'none' | 'failed';

const LEGACY_ACCESS_KEY = 'access_token';
const LEGACY_REFRESH_KEY = 'refresh_token';

/**
 * Drop the pre-cookie token keys from `localStorage`. The one place the legacy key
 * names live, so the rest of the app never mentions them.
 */
export function clearLegacyTokens(): void {
  localStorage.removeItem(LEGACY_ACCESS_KEY);
  localStorage.removeItem(LEGACY_REFRESH_KEY);
}

/**
 * Swap a legacy `localStorage` refresh token for session cookies, once.
 *
 * Sends the stored token in the refresh body; the server answers 204 and sets the
 * cookies. Both legacy keys are removed whatever the result, so a dead token is
 * never retried on the next load (Review Focus 2). A failure is not an error here:
 * the caller's `/me` check then finds no session and shows the login page.
 *
 * @returns `"upgraded"` when the cookies were set, `"failed"` when the server
 *   refused the token, `"none"` when no legacy refresh token was stored
 */
export async function upgradeLegacySession(): Promise<LegacyUpgradeResult> {
  const refreshToken = localStorage.getItem(LEGACY_REFRESH_KEY);
  if (refreshToken === null || refreshToken === '') {
    clearLegacyTokens();
    return 'none';
  }

  try {
    await authApi.refresh(refreshToken);
    return 'upgraded';
  } catch (error: unknown) {
    console.warn('Legacy session upgrade failed; signing in again is required', error);
    return 'failed';
  } finally {
    clearLegacyTokens();
  }
}
