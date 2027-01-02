/**
 * What the browser remembers between a top-up checkout and its credits arriving
 * (BUGS #371). The control plane grants the credits a little after Stripe sends the
 * buyer back, and until then a zero-credit workspace answers 402, which moves the buyer
 * to /subscribe. The record therefore outlives both the success URL and that redirect.
 */

const KEY = 'cj.topup.return';

/** How long after returning from a paid checkout the credits are waited for. */
export const TOPUP_CONFIRM_FOR_MS = 120_000;

/** How long after that an unconfirmed payment is still remembered (e.g. across a refresh). */
export const TOPUP_KEEP_FOR_MS = 60 * 60_000;

/** A paid checkout whose credits may still be on their way. */
export interface TopupReturn {
  /** The workspace balance before paying, or null if it wasn't known. */
  baseline: number | null;
  /** When (epoch ms) to stop waiting and say the payment is still processing. */
  until: number;
}

/**
 * Remember that a top-up checkout is starting.
 *
 * @param balanceBefore - The workspace's credit balance now, if known
 */
export function rememberTopupCheckout(balanceBefore: number | undefined): void {
  try {
    window.sessionStorage.setItem(KEY, JSON.stringify({ baseline: balanceBefore ?? null }));
  } catch {
    // Storage blocked: the balance still refreshes, just without a "confirming" note.
  }
}

/** Forget the checkout: its credits arrived, or it was cancelled. */
export function clearTopupReturn(): void {
  try {
    window.sessionStorage.removeItem(KEY);
  } catch {
    // Storage blocked: nothing was remembered either.
  }
}

/**
 * The paid top-up the buyer has just come back from, if its credits are not confirmed yet.
 * The first read on the success URL starts the clock; later reads work on any page.
 *
 * @param now - Current time (epoch ms)
 * @returns The pending return, or null if there is none or its time is up
 */
export function readTopupReturn(now: number = Date.now()): TopupReturn | null {
  try {
    const raw = window.sessionStorage.getItem(KEY);
    if (raw === null) return null;
    const record = JSON.parse(raw) as { baseline?: unknown; until?: unknown };
    const baseline = typeof record.baseline === 'number' ? record.baseline : null;
    const outcome = new URLSearchParams(window.location.search).get('checkout');
    if (outcome === 'cancelled') {
      clearTopupReturn();
      return null;
    }
    if (typeof record.until !== 'number') {
      if (outcome !== 'success') return null;
      const started = { baseline, until: now + TOPUP_CONFIRM_FOR_MS };
      window.sessionStorage.setItem(KEY, JSON.stringify(started));
      return started;
    }
    if (now >= record.until + TOPUP_KEEP_FOR_MS) {
      clearTopupReturn();
      return null;
    }
    return { baseline, until: record.until };
  } catch {
    return null;
  }
}
