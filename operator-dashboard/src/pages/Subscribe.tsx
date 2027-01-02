/**
 * Subscribe — the terminus for an account with no live entitlement.
 *
 * Every gated endpoint answers 402 `account_expired`, and the axios interceptor
 * sends the user here regardless of which request tripped first. So this page must
 * stand on its own: it can only call allowlisted endpoints, and it must always
 * offer a way out (subscribe, export, sign out) rather than becoming a dead end.
 *
 * It deliberately does NOT assume the account is expired — an active user who
 * navigates here directly gets their real state and a link back.
 */
import { useMutation, useQuery } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { useEffect, useState } from 'react';
import apiClient from '@/api/client';
import { retryUpTo } from '@/providers/queryClient';
import { createCreditCheckout, createCreditTopup } from '@/utils/checkout';
import { stripeApi } from '@/api/stripe';
import { clearTopupReturn } from '@/utils/topupReturn';
import { TOPUP_POLL_MS, useTopupReturn } from '@/hooks/useTopupReturn';
import { getApiErrorMessage } from '@/utils/apiError';
// AppProviders wraps the whole router, so useAuth works here even though this page
// sits outside ProtectedRoute.
import { useAuth } from '@/contexts/AuthContext';

interface CreditPackage {
  id: string;
  name: string;
  credits: number;
  price_usd: number;
}

interface PlanOption {
  id: string;
  name: string;
  price_usd_month: number;
  monthly_credits: number;
}

interface AccountStatus {
  state: string;
  gated: boolean;
  gate_reason: 'trial_ended' | 'credits_exhausted' | null;
  spend_blocked: boolean;
  credits_remaining: number;
  trial_ends_at: string | null;
  plan_id: string | null;
  plans: PlanOption[];
}

const SUPPORT_EMAIL = 'hello@content-jumpstart.com';

const money = (n: number) => `$${n.toLocaleString('en-US')}`;

/** Shelf ids for control-plane top-ups, distinct from credit-package ids. */
const TOPUP_ID_PREFIX = 'topup-';

export default function Subscribe() {
  const navigate = useNavigate();
  const { logout, user } = useAuth();
  const [termsAccepted, setTermsAccepted] = useState(false);
  const [buying, setBuying] = useState<string | null>(null);
  const [buyError, setBuyError] = useState<string | null>(null);

  // Back from paying for a top-up (BUGS #371): a zero-credit workspace stays gated, and so
  // lands here, until the control plane adds the credits. Confirm; don't sell again.
  const { topupReturn, waitOver } = useTopupReturn();
  const [buyAgain, setBuyAgain] = useState(false);
  const creditsLanded = (s: AccountStatus | undefined): boolean =>
    topupReturn !== null && s !== undefined &&
    (!s.gated || (topupReturn.baseline !== null && s.credits_remaining > topupReturn.baseline));

  const { data, isLoading, isError } = useQuery<AccountStatus>({
    queryKey: ['account', 'status'],
    queryFn: async () => (await apiClient.get('/api/account/status')).data,
    // This page is the fallback for a broken-entitlement state; retrying a failing
    // status call forever just spins a spinner at someone trying to give us money.
    retry: retryUpTo(1), // Bug #301: never retries a 4xx/429
    refetchInterval: (query) =>
      topupReturn && !waitOver && !creditsLanded(query.state.data) ? TOPUP_POLL_MS : false,
  });
  const landed = creditsLanded(data);
  const awaitingCredits = topupReturn !== null && !landed && !waitOver;
  useEffect(() => {
    if (landed) clearTopupReturn();
  }, [landed]);

  // Both /api/credits and /api/stripe are on the gate's allowlist — deliberately,
  // since gating the endpoints that SELL access would make the lockout permanent.
  const packagesQuery = useQuery<CreditPackage[]>({
    queryKey: ['credits', 'packages'],
    queryFn: async () => (await apiClient.get('/api/credits/packages')).data,
    retry: retryUpTo(1), // Bug #301: never retries a 4xx/429
  });
  // BUGS #371: a workspace the control plane manages can't take its own package
  // checkout (it answers 409); it sells fixed top-ups through the control plane.
  const topupQuery = useQuery({
    queryKey: ['stripe', 'topup-options'],
    queryFn: () => stripeApi.getTopupOptions(),
    retry: retryUpTo(1),
  });
  const topups = topupQuery.data?.enabled ? topupQuery.data : null;
  const packages: CreditPackage[] = topups
    ? topups.amounts.map((n) => ({
        id: `${TOPUP_ID_PREFIX}${n}`,
        name: `${n.toLocaleString('en-US')} credits`,
        credits: n,
        price_usd: n * topups.price_per_credit_usd,
      }))
    : topupQuery.data?.managed
      ? [] // managed but not ready: every package would be refused
      : packagesQuery.data ?? [];

  const [confirmDelete, setConfirmDelete] = useState(false);
  const [deleteConfirmText, setDeleteConfirmText] = useState('');
  const [deletePassword, setDeletePassword] = useState('');
  const [dataError, setDataError] = useState<string | null>(null);

  // Two DISTINCT exports, not one with a flag (they are separate services with
  // different scopes and different auth):
  //   account  — GDPR Art. 15 subject access. The caller's own record plus the
  //              whole content tree they created. Any user.
  //   instance — the entire instance database as one bundle, for migrating off
  //              the platform. Superuser only.
  const download = async (endpoint: string, filename: string) => {
    setDataError(null);
    // Must go through apiClient, not a plain <a href>: these need the bearer
    // token, which a browser navigation would not send.
    const { data: payload } = await apiClient.get(endpoint);
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    a.click();
    URL.revokeObjectURL(url);
  };

  const exportData = useMutation({
    mutationFn: () =>
      download('/api/privacy/account/export', 'content-jumpstart-my-data.json'),
    onError: () => setDataError('Could not prepare your export. Please contact support.'),
  });

  const exportInstance = useMutation({
    mutationFn: () =>
      download('/api/privacy/instance/export', 'content-jumpstart-instance-export.json'),
    onError: () =>
      setDataError('Could not prepare the instance export. Please contact support.'),
  });

  const deleteAccount = useMutation({
    mutationFn: async () => {
      setDataError(null);
      // Re-authenticate with the current password (BUGS #296).
      await apiClient.delete('/api/privacy/account', { data: { password: deletePassword } });
    },
    onSuccess: () => logout(),
    onError: (err: unknown) => {
      // The backend refuses to delete the last active administrator; surface that
      // reason rather than a generic failure.
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      setDataError(detail || 'Could not delete the account. Please contact support.');
    },
  });

  const buyCredits = useMutation({
    mutationFn: async (packageId: string) => {
      setBuying(packageId);
      setBuyError(null);
      // A control-plane top-up (BUGS #371), or the instance's own package checkout
      // (same helper as Settings -> Credits: sends success_url / cancel_url, Bug #315).
      if (packageId.startsWith(TOPUP_ID_PREFIX)) {
        return createCreditTopup(Number(packageId.slice(TOPUP_ID_PREFIX.length)), data?.credits_remaining);
      }
      return createCreditCheckout(packageId, '/subscribe');
    },
    onSuccess: (checkoutUrl) => {
      window.location.href = checkoutUrl;
    },
    onError: (err: unknown) => {
      setBuying(null);
      // Stripe may not be configured on this instance yet. Say why (the server's own
      // message) and offer the manual route rather than leaving a dead button.
      setBuyError(getApiErrorMessage(err, 'Card checkout is not available right now.'));
    },
  });

  const gated = data?.gated ?? true;

  // The two triggers need different words: a trial that ran out of TIME and a
  // lapsed subscription that ran out of CREDITS are not the same situation, and
  // "your subscription has ended" is simply false for the first one.
  const heading =
    data?.gate_reason === 'trial_ended'
      ? 'Your free trial has ended'
      : data?.gate_reason === 'credits_exhausted'
        ? 'You have used all your credits'
        : gated
          ? 'Choose a plan to continue'
          : 'Your subscription';

  const blurb =
    data?.gate_reason === 'trial_ended'
      ? 'Your 30 days are up. Nothing has been charged and nothing has been deleted — choose a plan to pick up exactly where you left off.'
      : data?.gate_reason === 'credits_exhausted'
        ? 'This account has no credits left and no active subscription. Your work is safe and nothing has been deleted — choose a plan or top up to start generating again.'
        : gated
          ? 'This account has no credits left and no active subscription. Your work is safe and nothing has been deleted.'
          : 'Your account is active. You can change your plan here at any time.';

  return (
    <div className="min-h-screen bg-neutral-50 dark:bg-neutral-950 px-4 py-12">
      <div className="mx-auto max-w-4xl">
        <header className="mb-10 text-center">
          <h1 className="text-3xl font-semibold text-neutral-900 dark:text-neutral-50">
            {heading}
          </h1>
          <p className="mt-3 text-neutral-600 dark:text-neutral-400">{blurb}</p>
          {/* Credits outlive a lapsed subscription, so a non-zero balance here is
              worth stating — it is the customer's, and it explains why they still
              had access after the subscription ended. */}
          {!gated && (data?.credits_remaining ?? 0) > 0 && (
            <p className="mt-2 font-mono text-sm text-neutral-500">
              {data!.credits_remaining.toLocaleString('en-US')} credits remaining
            </p>
          )}
          {isError && (
            <p className="mt-3 text-sm text-error-600">
              We could not load your account status. The options below are still correct —
              contact us if anything looks wrong.
            </p>
          )}
        </header>

        {topupReturn && !isLoading && (
          <div
            role="status"
            className="mb-10 rounded-lg border border-primary-200 dark:border-primary-900/40 bg-primary-50 dark:bg-primary-900/10 p-4 text-center text-sm text-primary-800 dark:text-primary-300"
          >
            {awaitingCredits && 'Confirming your payment. This page will update as soon as your credits are added.'}
            {!landed && waitOver && (
              <>
                Your payment is still processing. The credits will be added once Stripe confirms
                it. Refresh this page in a few minutes, and contact support if they haven&apos;t
                arrived within an hour.{' '}
                {!buyAgain && (
                  <button
                    type="button"
                    className="underline"
                    onClick={() => {
                      clearTopupReturn();
                      setBuyAgain(true);
                    }}
                  >
                    Make a separate purchase
                  </button>
                )}
              </>
            )}
            {landed && gated && 'Your credits have been added. Choose a plan to start using them again.'}
            {landed && !gated && (
              <>
                Your credits have been added.{' '}
                <button type="button" className="underline" onClick={() => navigate('/dashboard')}>
                  Go to your dashboard
                </button>
              </>
            )}
          </div>
        )}

        {isLoading ? (
          <p className="text-center text-neutral-500">Loading plans…</p>
        ) : (
          <div className="grid gap-6 md:grid-cols-3">
            {(data?.plans ?? []).map((plan) => (
              <div
                key={plan.id}
                className="rounded-lg border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-neutral-900 p-6 flex flex-col"
              >
                <h2 className="text-lg font-semibold text-neutral-900 dark:text-neutral-50">
                  {plan.name}
                </h2>
                <p className="mt-3 font-mono text-2xl text-neutral-900 dark:text-neutral-50">
                  {money(plan.price_usd_month)}
                  <span className="text-sm text-neutral-500">/mo</span>
                </p>
                <p className="mt-2 text-sm text-neutral-600 dark:text-neutral-400">
                  {plan.monthly_credits.toLocaleString('en-US')} credits per month
                </p>
                <p className="mt-1 text-sm text-neutral-500">Every feature, on every plan.</p>
                <a
                  className="mt-6 inline-flex justify-center rounded bg-primary-500 px-4 py-2 text-white hover:bg-primary-600 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2"
                  href={`mailto:${SUPPORT_EMAIL}?subject=${encodeURIComponent(
                    `Subscribe: ${plan.name}`
                  )}`}
                >
                  Choose {plan.name}
                </a>
              </div>
            ))}
          </div>
        )}

        {/* Honest about the mechanism: there is no automated subscription checkout
            yet, so do not render a button that implies one. */}
        <p className="mt-8 text-center text-sm text-neutral-600 dark:text-neutral-400">
          Subscriptions are set up by hand while we are in early access — normally within one
          business day. Choosing a plan opens an email to {SUPPORT_EMAIL}.
        </p>

        {/* ── Top-up ────────────────────────────────────────────────────────────
            The other way out. Someone gated for an exhausted balance may want
            credits now rather than a subscription, and this path IS automated
            (Stripe Checkout for a credit package), so it gets real buttons.
            Not offered after a trial ends: only a plan reopens it (BUGS #373). */}
        {data?.gate_reason !== 'trial_ended' && (
        <section className="mt-14 border-t border-neutral-200 dark:border-neutral-800 pt-10">
          <h2 className="text-center text-xl font-semibold text-neutral-900 dark:text-neutral-50">
            Or just buy credits
          </h2>
          <p className="mt-2 text-center text-sm text-neutral-600 dark:text-neutral-400">
            A one-off top-up, no subscription. Credits you buy do not expire.
          </p>
          {/* State the rate difference plainly. It is the honest reason to prefer a
              plan, and a customer who finds out later that they overpaid 2x for the
              same credits has a fair complaint. */}
          <p className="mt-2 text-center text-sm text-neutral-500">
            Top-up credits cost <strong>$1 each</strong>. On a plan they are{' '}
            <strong>$0.50</strong> — half the price — so if you expect to keep
            generating, a subscription is the cheaper route.
          </p>

          {(packagesQuery.isLoading || topupQuery.isLoading) && (
            <p className="mt-6 text-center text-neutral-500">Loading credit packages…</p>
          )}

          {/* No packages configured, or the catalogue failed to load: fall back to
              the manual route rather than showing an empty shelf. */}
          {!packagesQuery.isLoading && !topupQuery.isLoading && packages.length === 0 && (
            <p className="mt-6 text-center text-sm text-neutral-600 dark:text-neutral-400">
              <a className="underline" href={`mailto:${SUPPORT_EMAIL}?subject=Buy%20credits`}>
                Email us to buy credits
              </a>
            </p>
          )}

          {packages.length > 0 && (!topupReturn || landed || buyAgain) && (
            <>
              <div className="mt-6 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
                {packages.map((pkg) => (
                  <div
                    key={pkg.id}
                    className="rounded-lg border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-neutral-900 p-5"
                  >
                    <p className="font-medium text-neutral-900 dark:text-neutral-50">{pkg.name}</p>
                    <p className="mt-1 font-mono text-xl text-neutral-900 dark:text-neutral-50">
                      {money(pkg.price_usd)}
                    </p>
                    <p className="mt-1 text-sm text-neutral-600 dark:text-neutral-400">
                      {pkg.credits.toLocaleString('en-US')} credits
                    </p>
                    <button
                      type="button"
                      disabled={!termsAccepted || buying === pkg.id}
                      onClick={() => buyCredits.mutate(pkg.id)}
                      className="mt-4 w-full rounded bg-primary-500 px-3 py-2 text-white hover:bg-primary-600 disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      {buying === pkg.id ? 'Opening checkout…' : `Buy ${pkg.name}`}
                    </button>
                  </div>
                ))}
              </div>

              {/* The backend rejects a purchase without this regardless of the
                  checkbox, so the control here mirrors a real server-side rule. */}
              <label className="mt-5 flex items-start justify-center gap-2 text-sm text-neutral-600 dark:text-neutral-400">
                <input
                  type="checkbox"
                  checked={termsAccepted}
                  onChange={(e) => setTermsAccepted(e.target.checked)}
                  className="mt-1"
                />
                <span>
                  I accept the Terms of Service and Refund Policy.
                </span>
              </label>

              {buyError && (
                <p role="alert" className="mt-4 text-center text-sm text-error-600">
                  {buyError}{' '}
                  <a className="underline" href={`mailto:${SUPPORT_EMAIL}?subject=Buy%20credits`}>
                    Email us instead
                  </a>
                  .
                </p>
              )}
            </>
          )}
        </section>
        )}

        {/* ── Data rights ───────────────────────────────────────────────────────
            Reachable whatever the billing state: withholding someone's data
            because they stopped paying is hostile, and blocking erasure would let
            a billing state override a statutory right. Both endpoints sit on the
            entitlement gate's allowlist for exactly this reason. */}
        <section className="mt-14 border-t border-neutral-200 dark:border-neutral-800 pt-10">
          <h2 className="text-center text-xl font-semibold text-neutral-900 dark:text-neutral-50">
            Your data
          </h2>
          <p className="mt-2 text-center text-sm text-neutral-600 dark:text-neutral-400">
            Available whether or not you subscribe. GDPR Article 15 (access) and
            Article 17 (erasure).
          </p>
          <div className="mt-5 flex flex-wrap items-center justify-center gap-3">
            <button
              type="button"
              onClick={() => exportData.mutate()}
              disabled={exportData.isPending}
              className="rounded border border-neutral-300 dark:border-neutral-700 px-4 py-2 text-sm hover:bg-neutral-100 dark:hover:bg-neutral-800"
            >
              {exportData.isPending ? 'Preparing…' : 'Download my data'}
            </button>
            {/* A separate service with a wider scope and superuser-only auth — the
                bundle you take when migrating off the platform, not the subject-
                access export above. Hidden for non-admins because the endpoint
                would 403 for them. */}
            {user?.isSuperuser && (
              <button
                type="button"
                onClick={() => exportInstance.mutate()}
                disabled={exportInstance.isPending}
                className="rounded border border-neutral-300 dark:border-neutral-700 px-4 py-2 text-sm hover:bg-neutral-100 dark:hover:bg-neutral-800"
              >
                {exportInstance.isPending ? 'Preparing…' : 'Download the full instance'}
              </button>
            )}
            <button
              type="button"
              onClick={() => setConfirmDelete(true)}
              className="rounded border border-error-500 px-4 py-2 text-sm text-error-600 hover:bg-error-50 dark:hover:bg-neutral-800"
            >
              Delete my account
            </button>
          </div>

          {confirmDelete && (
            // Irreversible, so it takes a deliberate typed confirmation rather than
            // a second click that muscle memory can supply.
            <div className="mx-auto mt-5 max-w-md rounded-lg border border-error-500 p-4">
              <p className="text-sm text-neutral-700 dark:text-neutral-300">
                This deactivates your account and revokes every session. For 30 days an
                administrator can restore it if you ask; after that your personal data is
                erased automatically. To have it erased sooner, email{' '}
                <a className="underline" href="mailto:support@content-jumpstart.com">
                  support@content-jumpstart.com
                </a>
                . Clients and projects you created stay with the instance. Type{' '}
                <strong>DELETE</strong> and enter your current password to confirm.
              </p>
              <input
                value={deleteConfirmText}
                onChange={(e) => setDeleteConfirmText(e.target.value)}
                aria-label="Type DELETE to confirm"
                className="mt-3 w-full rounded border border-neutral-300 dark:border-neutral-700 bg-transparent px-3 py-2"
              />
              <input
                type="password"
                value={deletePassword}
                onChange={(e) => setDeletePassword(e.target.value)}
                aria-label="Current password"
                placeholder="Current password"
                autoComplete="current-password"
                className="mt-3 w-full rounded border border-neutral-300 dark:border-neutral-700 bg-transparent px-3 py-2"
              />
              <div className="mt-3 flex gap-2">
                <button
                  type="button"
                  disabled={
                    deleteConfirmText !== 'DELETE' || !deletePassword || deleteAccount.isPending
                  }
                  onClick={() => deleteAccount.mutate()}
                  className="rounded bg-error-600 px-4 py-2 text-sm text-white disabled:opacity-50"
                >
                  {deleteAccount.isPending ? 'Deleting…' : 'Confirm deletion'}
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setConfirmDelete(false);
                    setDeleteConfirmText('');
                    setDeletePassword('');
                  }}
                  className="rounded border border-neutral-300 dark:border-neutral-700 px-4 py-2 text-sm"
                >
                  Cancel
                </button>
              </div>
              {dataError && <p className="mt-3 text-sm text-error-600">{dataError}</p>}
            </div>
          )}
          {!confirmDelete && dataError && (
            <p role="alert" className="mt-4 text-center text-sm text-error-600">{dataError}</p>
          )}
        </section>

        <div className="mt-10 flex flex-wrap items-center justify-center gap-4 text-sm">
          <a className="underline" href="/privacy">
            Privacy policy
          </a>
          {!gated && (
            <button type="button" className="underline" onClick={() => navigate('/dashboard')}>
              Back to dashboard
            </button>
          )}
          <button type="button" className="underline" onClick={() => logout()}>
            Sign out
          </button>
        </div>
      </div>
    </div>
  );
}
