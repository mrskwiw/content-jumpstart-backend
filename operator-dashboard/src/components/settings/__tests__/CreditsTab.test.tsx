/**
 * CreditsTab: Grant Free Credits renders and grants (Bug #313), checkout / portal
 * failures are visible and use the shared helper (Bug #315), history pages (Bug #316).
 */
import { describe, it, expect, jest, beforeEach } from '@jest/globals';
import { act, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders as render } from '@/__tests__/setup/test-utils';
import { CreditsTab } from '../CreditsTab';
import { creditsApi } from '@/api/credits';
import { stripeApi } from '@/api/stripe';
import { adminApi } from '@/api/admin';
import { toast } from 'sonner';

jest.mock('@/api/credits', () => ({
  creditsApi: { getBalance: jest.fn(), getPackages: jest.fn(), getTransactions: jest.fn() },
}));
jest.mock('@/api/stripe', () => ({
  stripeApi: {
    getPayments: jest.fn(), createCheckoutSession: jest.fn(), getBillingPortalUrl: jest.fn(), getConfig: jest.fn(),
    getTopupOptions: jest.fn(), createTopup: jest.fn(),
  },
}));
jest.mock('sonner', () => ({ toast: Object.assign(jest.fn(), { success: jest.fn(), error: jest.fn(), info: jest.fn() }) }));
jest.mock('@/api/admin', () => ({
  adminApi: { listUsers: jest.fn(), grantCredits: jest.fn() },
}));

const credits = creditsApi as jest.Mocked<typeof creditsApi>;
const stripe = stripeApi as jest.Mocked<typeof stripeApi>;
const admin = adminApi as jest.Mocked<typeof adminApi>;

const tx = (i: number) => ({
  id: `t${i}`, user_id: 'u', amount: -1, transaction_type: 'deduction' as const,
  description: `row ${i}`, reference_id: null, reference_type: null, created_at: '2026-12-01T00:00:00Z',
});

describe('CreditsTab', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    credits.getBalance.mockResolvedValue({ balance: 190045, total_purchased: 5, total_used: 1, is_enterprise: false, custom_credit_rate: null });
    credits.getPackages.mockResolvedValue([
      { id: 'p1', name: 'Starter', credits: 100, price_usd: 10, package_type: 'package', is_active: true, rate_per_credit: 0.1, description: null },
    ]);
    credits.getTransactions.mockResolvedValue([]);
    stripe.getPayments.mockResolvedValue([]);
    stripe.getConfig.mockResolvedValue({ enabled: true });
    stripe.getTopupOptions.mockResolvedValue({ enabled: false, managed: false, subscribed: true, amounts: [100, 500, 1000, 2500], price_per_credit_usd: 1 });
    window.history.pushState({}, '', '/dashboard/settings?tab=credits');
    window.sessionStorage.clear();
    admin.listUsers.mockResolvedValue([]);
  });

  it('opens Grant Free Credits with a users list and grants', async () => {
    admin.listUsers.mockResolvedValue([
      { id: 'u1', email: 'a@x.com', fullName: 'A', isActive: true, isSuperuser: false, createdAt: '', updatedAt: null },
    ]);
    admin.grantCredits.mockResolvedValue({ user_email: 'a@x.com', credits_granted: 10, new_balance: 1, reason: 'r', granted_by: 'me' });
    window.alert = jest.fn();
    const user = userEvent.setup();
    render(<CreditsTab isSuperAdmin />);
    await user.click(await screen.findByRole('button', { name: /grant free credits to user/i }));
    expect(await screen.findByRole('dialog')).toBeInTheDocument();
    await user.selectOptions(await screen.findByRole('combobox'), 'u1');
    await user.clear(screen.getByPlaceholderText('1000'));
    await user.type(screen.getByPlaceholderText('1000'), '10');
    await user.type(screen.getByPlaceholderText(/beta tester reward/i), 'thanks');
    await user.click(screen.getByRole('button', { name: /grant 10 credits/i }));
    await waitFor(() => expect(admin.grantCredits).toHaveBeenCalled());
    expect(admin.grantCredits.mock.calls[0][0]).toEqual({ user_id: 'u1', credits: 10, reason: 'thanks' });
  });

  it('does not crash when the users response is not an array', async () => {
    admin.listUsers.mockResolvedValue('<html>' as unknown as Awaited<ReturnType<typeof adminApi.listUsers>>);
    const user = userEvent.setup();
    render(<CreditsTab isSuperAdmin />);
    await user.click(await screen.findByRole('button', { name: /grant free credits to user/i }));
    expect(await screen.findByRole('dialog')).toBeInTheDocument();
  });

  it('shows the server message when checkout fails and sends the return URLs', async () => {
    stripe.createCheckoutSession.mockRejectedValue({
      response: { status: 502, data: { detail: 'Payment service unavailable' } },
    });
    const user = userEvent.setup();
    render(<CreditsTab isSuperAdmin={false} />);
    await user.click(await screen.findByRole('checkbox'));
    await user.click(await screen.findByRole('button', { name: /purchase/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Payment service unavailable');
    const req = stripe.createCheckoutSession.mock.calls[0][0];
    expect(req.success_url).toContain('/payment-success');
    expect(req.cancel_url).toContain('/dashboard/settings?tab=credits');
  });

  it('shows an error when Manage Billing fails', async () => {
    stripe.getBillingPortalUrl.mockRejectedValue({
      response: { status: 502, data: { detail: 'Payment service unavailable' } },
    });
    const user = userEvent.setup();
    render(<CreditsTab isSuperAdmin={false} />);
    await user.click(await screen.findByRole('button', { name: /manage billing/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Payment service unavailable');
  });

  it('pages the transaction history with Load more', async () => {
    const first = Array.from({ length: 50 }, (_, i) => tx(i));
    const second = [tx(50), tx(51)];
    credits.getTransactions.mockResolvedValueOnce(first).mockResolvedValueOnce(second);
    const user = userEvent.setup();
    render(<CreditsTab isSuperAdmin={false} />);
    await user.click(await screen.findByRole('button', { name: /load more/i }));
    expect(await screen.findByText('row 51')).toBeInTheDocument();
    expect(credits.getTransactions).toHaveBeenLastCalledWith(50, 50);
    expect(screen.queryByRole('button', { name: /load more/i })).not.toBeInTheDocument();
  });

  it('shows an error, not "No transactions yet", when the history fails to load (final review F2)', async () => {
    credits.getTransactions.mockRejectedValue({ response: { status: 500, data: { detail: 'down' } } });
    render(<CreditsTab isSuperAdmin={false} />);
    expect(await screen.findByText(/couldn't load your transactions/i)).toBeInTheDocument();
    expect(screen.queryByText(/no transactions yet/i)).not.toBeInTheDocument();
  });

  it('shows errors, not empty states, when balance, packages and payments fail (final review F2)', async () => {
    credits.getBalance.mockRejectedValue(new Error('down'));
    credits.getPackages.mockRejectedValue(new Error('down'));
    stripe.getPayments.mockRejectedValue(new Error('down'));
    render(<CreditsTab isSuperAdmin={false} />);
    expect(await screen.findByText(/couldn't load your credit balance/i)).toBeInTheDocument();
    expect(await screen.findByText(/couldn't load credit packages/i)).toBeInTheDocument();
    expect(await screen.findByText(/couldn't load payment history/i)).toBeInTheDocument();
    expect(screen.queryByText(/loading balance/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/no credit packages available/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/no payment history yet/i)).not.toBeInTheDocument();
  });

  it('shows the 429 message from the rate-limit body when granting fails (final review F3)', async () => {
    admin.listUsers.mockResolvedValue([
      { id: 'u1', email: 'a@x.com', fullName: 'A', isActive: true, isSuperuser: false, createdAt: '', updatedAt: null },
    ]);
    admin.grantCredits.mockRejectedValue({
      response: { status: 429, data: { error: { message: 'Too many grants', retry_after: 60 } } },
    });
    const user = userEvent.setup();
    render(<CreditsTab isSuperAdmin />);
    await user.click(await screen.findByRole('button', { name: /grant free credits to user/i }));
    await user.selectOptions(await screen.findByRole('combobox'), 'u1');
    await user.type(screen.getByPlaceholderText(/beta tester reward/i), 'thanks');
    await user.click(screen.getByRole('button', { name: /grant .* credits/i }));
    // getApiErrorMessage reads the 429 body (with retry_after), not a missing `detail`.
    expect(await screen.findByText(/too many requests/i)).toBeInTheDocument();
    expect(screen.queryByText(/failed to grant credits/i)).not.toBeInTheDocument();
  });
});

describe('CreditsTab: payments off (QA-1223 issue-021)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    credits.getBalance.mockResolvedValue({ balance: 5, total_purchased: 5, total_used: 1, is_enterprise: false, custom_credit_rate: null });
    credits.getPackages.mockResolvedValue([
      { id: 'p1', name: 'Starter', credits: 100, price_usd: 10, package_type: 'package', is_active: true, rate_per_credit: 0.1, description: null },
    ]);
    credits.getTransactions.mockResolvedValue([]);
    stripe.getPayments.mockResolvedValue([]);
  });

  it('disables Purchase and says why when the server reports payments disabled', async () => {
    stripe.getConfig.mockResolvedValue({ enabled: false });
    const user = userEvent.setup();
    render(<CreditsTab isSuperAdmin={false} />);
    expect(await screen.findByText('Payments are not configured on this server')).toBeInTheDocument();
    await user.click(await screen.findByRole('checkbox'));
    expect(screen.getByRole('button', { name: /purchase/i })).toBeDisabled();
  });

  it('leaves Purchase available when payments are enabled', async () => {
    stripe.getConfig.mockResolvedValue({ enabled: true });
    const user = userEvent.setup();
    render(<CreditsTab isSuperAdmin={false} />);
    await user.click(await screen.findByRole('checkbox'));
    expect(screen.getByRole('button', { name: /purchase/i })).toBeEnabled();
    expect(screen.queryByText('Payments are not configured on this server')).not.toBeInTheDocument();
  });

  // BUGS #371: a control-plane workspace sells fixed top-ups through the control plane.
  describe('top-ups through the control plane', () => {
    beforeEach(() => {
      stripe.getTopupOptions.mockResolvedValue({ enabled: true, managed: true, subscribed: true, amounts: [100, 500, 1000, 2500], price_per_credit_usd: 1 });
    });

    it('offers the four fixed sizes at a dollar each instead of the packages', async () => {
      render(<CreditsTab isSuperAdmin={false} />);
      for (const label of ['Buy 100 credits for $100', 'Buy 500 credits for $500', 'Buy 1,000 credits for $1,000', 'Buy 2,500 credits for $2,500']) {
        expect(await screen.findByRole('button', { name: label })).toBeInTheDocument();
      }
      expect(screen.queryByRole('button', { name: /^purchase$/i })).not.toBeInTheDocument();
    });

    it('needs the refund acknowledgement, then sends the buyer to checkout', async () => {
      stripe.createTopup.mockResolvedValue({ checkout_url: 'https://checkout.stripe.com/c/pay/cs_1' });
      const user = userEvent.setup();
      render(<CreditsTab isSuperAdmin={false} />);
      const buy = await screen.findByRole('button', { name: 'Buy 500 credits for $500' });
      expect(buy).toBeDisabled();
      await user.click(screen.getByRole('checkbox'));
      await user.click(buy);
      await waitFor(() => expect(stripe.createTopup).toHaveBeenCalled());
      expect(stripe.createTopup.mock.calls[0][0]).toEqual({ credits: 500, accepted_terms: true, consent_version: expect.any(String) });
      // The balance before paying is kept for the return trip (it tells when the credits land).
      await waitFor(() => expect(JSON.parse(window.sessionStorage.getItem('cj.topup.return') ?? 'null')).toEqual({ baseline: 5 }));
    });

    it('shows the server message when a top-up cannot start', async () => {
      stripe.createTopup.mockRejectedValue({ response: { status: 502, data: { detail: 'The billing service could not start checkout' } } });
      const user = userEvent.setup();
      render(<CreditsTab isSuperAdmin={false} />);
      await user.click(await screen.findByRole('checkbox'));
      await user.click(await screen.findByRole('button', { name: 'Buy 100 credits for $100' }));
      expect(await screen.findByRole('alert')).toHaveTextContent('The billing service could not start checkout');
    });

    // BUGS #373: credits are sold only with an active subscription.
    it.each([true, false])('sells nothing without a subscription (managed: %s)', async (managed) => {
      stripe.getTopupOptions.mockResolvedValue({ enabled: managed, managed, subscribed: false, amounts: [100], price_per_credit_usd: 1 });
      render(<CreditsTab isSuperAdmin={false} />);
      expect(await screen.findByText(/with an active subscription/i)).toBeInTheDocument();
      expect(screen.getByRole('link', { name: /choose a plan/i })).toHaveAttribute('href', '/subscribe');
      expect(screen.queryByRole('button', { name: /^purchase$|^buy /i })).not.toBeInTheDocument();
      expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
    });

    it('offers no packages on a managed workspace that cannot start a checkout', async () => {
      stripe.getTopupOptions.mockResolvedValue({ enabled: false, managed: true, subscribed: true, amounts: [100], price_per_credit_usd: 1 });
      render(<CreditsTab isSuperAdmin={false} />);
      expect(await screen.findByText(/can't be bought here right now/i)).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: /^purchase$/i })).not.toBeInTheDocument();
    });

    it('confirms a completed checkout on return and clears the flag', async () => {
      window.history.pushState({}, '', '/dashboard/settings?tab=credits&checkout=success');
      render(<CreditsTab isSuperAdmin={false} />);
      await waitFor(() => expect(toast.success).toHaveBeenCalledTimes(1));
      expect((toast.success as jest.Mock).mock.calls[0][0]).toMatch(/credits will appear/i);
      await waitFor(() => expect(window.location.search).not.toContain('checkout='));
      expect(window.location.search).toContain('tab=credits');
    });

    it('says nothing was charged when checkout is cancelled', async () => {
      window.history.pushState({}, '', '/dashboard/settings?tab=credits&checkout=cancelled');
      render(<CreditsTab isSuperAdmin={false} />);
      await waitFor(() => expect(toast.info).toHaveBeenCalledTimes(1));
      expect((toast.info as jest.Mock).mock.calls[0][0]).toMatch(/not charged/i);
    });

    // The control plane grants a little after Stripe redirects back: one refetch on
    // return can land first and show the old balance forever (Codex on #371).
    it('keeps checking the balance after payment until the credits land', async () => {
      jest.useFakeTimers({ doNotFake: ['nextTick', 'setImmediate'] });
      try {
        window.sessionStorage.setItem('cj.topup.return', JSON.stringify({ baseline: 190045 }));
        window.history.pushState({}, '', '/dashboard/settings?tab=credits&checkout=success');
        render(<CreditsTab isSuperAdmin={false} />);
        expect(await screen.findByText(/confirming your payment/i)).toBeInTheDocument();
        const before = credits.getBalance.mock.calls.length;
        await act(async () => { jest.advanceTimersByTime(5_000); });
        await waitFor(() => expect(credits.getBalance.mock.calls.length).toBeGreaterThan(before));

        credits.getBalance.mockResolvedValue({ balance: 190545, total_purchased: 505, total_used: 1, is_enterprise: false, custom_credit_rate: null });
        await act(async () => { jest.advanceTimersByTime(5_000); });
        await waitFor(() => expect(screen.queryByText(/confirming your payment/i)).not.toBeInTheDocument());
        const settled = credits.getBalance.mock.calls.length;
        await act(async () => { jest.advanceTimersByTime(30_000); });
        expect(credits.getBalance.mock.calls.length).toBe(settled); // polling stopped
      } finally {
        jest.useRealTimers();
      }
    });

    it('says the payment is still processing if the credits take longer', async () => {
      jest.useFakeTimers({ doNotFake: ['nextTick', 'setImmediate'] });
      try {
        window.sessionStorage.setItem('cj.topup.return', JSON.stringify({ baseline: 190045 }));
        window.history.pushState({}, '', '/dashboard/settings?tab=credits&checkout=success');
        render(<CreditsTab isSuperAdmin={false} />);
        expect(await screen.findByText(/confirming your payment/i)).toBeInTheDocument();
        for (let i = 0; i < 25; i++) {
          await act(async () => { jest.advanceTimersByTime(5_000); });
        }
        expect(await screen.findByText(/still processing/i)).toBeInTheDocument();
        const stopped = credits.getBalance.mock.calls.length;
        await act(async () => { jest.advanceTimersByTime(30_000); });
        expect(credits.getBalance.mock.calls.length).toBe(stopped);
      } finally {
        jest.useRealTimers();
      }
    });
  });
});
