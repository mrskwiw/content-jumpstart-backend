import { stripeApi } from '@/api/stripe';

/**
 * Version of the Terms/Refund copy the buyer is accepting at checkout. Bump when
 * the legal pages' "Last updated" date changes so consent records stay meaningful.
 */
export const LEGAL_CONSENT_VERSION = '2026-07-27';

/**
 * Where Stripe sends the buyer back to, built from the current origin.
 *
 * @param cancelPath - In-app path to return to when the buyer cancels
 * @returns The `success_url` / `cancel_url` pair the checkout endpoint requires
 */
export function checkoutReturnUrls(cancelPath: string): { success_url: string; cancel_url: string } {
  const origin = window.location.origin;
  return {
    success_url: `${origin}/payment-success?session_id={CHECKOUT_SESSION_ID}`,
    cancel_url: `${origin}${cancelPath}`,
  };
}

/**
 * The ONE checkout helper shared by /subscribe and Settings -> Credits (Bug #315):
 * creates a Stripe Checkout session for a credit package and returns its URL.
 * Throws the underlying API error so callers can show it with `getApiErrorMessage`.
 *
 * @param packageId - Credit package to buy
 * @param cancelPath - In-app path to return to on cancel
 * @returns The hosted checkout URL to navigate to
 */
export async function createCreditCheckout(packageId: string, cancelPath: string): Promise<string> {
  const session = await stripeApi.createCheckoutSession({
    package_id: packageId,
    ...checkoutReturnUrls(cancelPath),
    accepted_terms: true,
    consent_version: LEGAL_CONSENT_VERSION,
  });
  return session.checkout_url;
}

/** sessionStorage key for the balance a buyer had when a top-up checkout began. */
const TOPUP_BASELINE_KEY = 'cj.topup.balance-before';

/**
 * Start a fixed-size credit top-up through the control plane (BUGS #371) and return
 * the Stripe Checkout URL. The control plane sets the return URLs (this workspace's
 * Credits tab with `checkout=success|cancelled`). Throws the API error on failure.
 *
 * The balance before paying is remembered for the return trip: the credits are added
 * a little after Stripe redirects back, and the Credits tab compares against it to
 * tell when they have landed (see {@link takeTopupBaseline}).
 *
 * @param credits - One of the sizes from `/api/stripe/topup-options`
 * @param balanceBefore - The workspace's credit balance now, if known
 * @returns The hosted checkout URL to navigate to
 */
export async function createCreditTopup(credits: number, balanceBefore?: number): Promise<string> {
  const session = await stripeApi.createTopup({
    credits,
    accepted_terms: true,
    consent_version: LEGAL_CONSENT_VERSION,
  });
  try {
    if (balanceBefore === undefined) window.sessionStorage.removeItem(TOPUP_BASELINE_KEY);
    else window.sessionStorage.setItem(TOPUP_BASELINE_KEY, String(balanceBefore));
  } catch {
    // Storage blocked: the Credits tab still refreshes, it just can't tell when the
    // credits arrive, so it shows no "confirming" note.
  }
  return session.checkout_url;
}

/**
 * The balance remembered by {@link createCreditTopup}, read once and cleared.
 *
 * @returns The balance before the top-up checkout, or null if none was recorded
 */
export function takeTopupBaseline(): number | null {
  try {
    const raw = window.sessionStorage.getItem(TOPUP_BASELINE_KEY);
    window.sessionStorage.removeItem(TOPUP_BASELINE_KEY);
    const n = raw === null ? NaN : Number(raw);
    return Number.isFinite(n) ? n : null;
  } catch {
    return null;
  }
}

/**
 * Billing-portal URL for the signed-in account. Throws the API error on failure.
 *
 * @param returnPath - In-app path the portal's "return" link points to
 * @returns The Stripe billing-portal URL
 */
export async function createBillingPortalUrl(returnPath: string): Promise<string> {
  return stripeApi.getBillingPortalUrl(`${window.location.origin}${returnPath}`);
}
