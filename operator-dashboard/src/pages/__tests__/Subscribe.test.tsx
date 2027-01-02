/**
 * /subscribe: Buy sends the full checkout request (Bug #315) and a failure is visible.
 */
import { describe, it, expect, jest, beforeEach, afterEach } from '@jest/globals';
import { act, fireEvent, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders as render } from '@/__tests__/setup/test-utils';
import Subscribe from '../Subscribe';
import apiClient from '@/api/client';
import { stripeApi } from '@/api/stripe';

jest.mock('@/api/client', () => ({ __esModule: true, default: { get: jest.fn(), post: jest.fn() } }));
jest.mock('@/api/stripe', () => ({
  stripeApi: { createCheckoutSession: jest.fn(), getTopupOptions: jest.fn(), createTopup: jest.fn() },
}));
jest.mock('@/contexts/AuthContext', () => ({
  useAuth: () => ({ logout: jest.fn(), user: { id: 'u', isSuperuser: false } }),
  AuthProvider: ({ children }: { children: unknown }) => children,
}));

const api = apiClient as jest.Mocked<typeof apiClient>;
const stripe = stripeApi as jest.Mocked<typeof stripeApi>;

describe('Subscribe', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    stripe.getTopupOptions.mockResolvedValue({ enabled: false, managed: false, amounts: [100, 500, 1000, 2500], price_per_credit_usd: 1 });
    api.get.mockImplementation(async (url: string) => {
      if (url.includes('/credits/packages')) {
        return { data: [{ id: 'p1', name: 'Starter', credits: 100, price_usd: 10 }] };
      }
      return {
        data: {
          state: 'active', gated: false, gate_reason: null, spend_blocked: false,
          credits_remaining: 190045, trial_ends_at: null, plan_id: null, plans: [],
        },
      };
    });
  });

  it('sends success_url and cancel_url and shows the server error on failure', async () => {
    stripe.createCheckoutSession.mockRejectedValue({
      response: { status: 502, data: { detail: 'Payment service unavailable' } },
    });
    const user = userEvent.setup();
    render(<Subscribe />);
    await user.click(await screen.findByRole('checkbox'));
    await user.click(await screen.findByRole('button', { name: /buy starter/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Payment service unavailable');
    const req = stripe.createCheckoutSession.mock.calls[0][0];
    expect(req.package_id).toBe('p1');
    expect(req.success_url).toContain('/payment-success');
    expect(req.cancel_url).toContain('/subscribe');
    expect(req.accepted_terms).toBe(true);
  });

  it('offers monthly plans only: no annual toggle or yearly price (annual dropped 2027-01-01)', async () => {
    api.get.mockImplementation(async (url: string) => {
      if (url.includes('/credits/packages')) return { data: [] };
      return {
        data: {
          state: 'expired', gated: true, gate_reason: 'trial_ended', spend_blocked: false,
          credits_remaining: 0, trial_ends_at: null, plan_id: null,
          plans: [
            { id: 'starter', name: 'Starter', price_usd_month: 500, monthly_credits: 1000 },
            { id: 'agency', name: 'Agency', price_usd_month: 3000, monthly_credits: 6000 },
          ],
        },
      };
    });
    render(<Subscribe />);
    expect(await screen.findByText('$500')).toBeInTheDocument();
    expect(screen.getByText('$3,000')).toBeInTheDocument();
    expect(screen.queryByRole('switch')).not.toBeInTheDocument();
    expect(screen.queryByText(/annual|2 months free|\/yr/i)).not.toBeInTheDocument();
    const choose = screen.getByRole('link', { name: /choose starter/i });
    expect(decodeURIComponent(choose.getAttribute('href') ?? '')).toContain('Subscribe: Starter');
    expect(choose.getAttribute('href')).not.toMatch(/annual/i);
  });

  // BUGS #371: on a control-plane workspace the recovery page sells the fixed top-ups,
  // since the instance's own package checkout answers 409 there.
  it('sells the fixed top-ups through the control plane on a managed workspace', async () => {
    stripe.getTopupOptions.mockResolvedValue({ enabled: true, managed: true, amounts: [100, 500, 1000, 2500], price_per_credit_usd: 1 });
    stripe.createTopup.mockResolvedValue({ checkout_url: 'https://checkout.stripe.com/c/pay/cs_1' });
    const user = userEvent.setup();
    render(<Subscribe />);
    expect(await screen.findByRole('button', { name: 'Buy 2,500 credits' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /buy starter/i })).not.toBeInTheDocument();
    await user.click(screen.getByRole('checkbox'));
    await user.click(screen.getByRole('button', { name: 'Buy 500 credits' }));
    await screen.findByRole('button', { name: /opening checkout/i });
    expect(stripe.createTopup.mock.calls[0][0]).toEqual({ credits: 500, accepted_terms: true, consent_version: expect.any(String) });
    expect(stripe.createCheckoutSession).not.toHaveBeenCalled();
  });

  it('sells nothing that would be refused on a managed workspace that is not ready', async () => {
    stripe.getTopupOptions.mockResolvedValue({ enabled: false, managed: true, amounts: [100], price_per_credit_usd: 1 });
    render(<Subscribe />);
    expect(await screen.findByRole('link', { name: /email us to buy credits/i })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /buy starter/i })).not.toBeInTheDocument();
  });

  // BUGS #373: credits don't reopen an ended trial, so they aren't sold there.
  it.each([['trial_ended', false], ['credits_exhausted', true]])(
    'gated for %s: sells credits = %s',
    async (gateReason, sells) => {
      stripe.getTopupOptions.mockResolvedValue({ enabled: true, managed: true, amounts: [100], price_per_credit_usd: 1 });
      const status = {
        state: sells ? 'expired' : 'trial', gated: true, gate_reason: gateReason, spend_blocked: false, credits_remaining: 0,
        trial_ends_at: null, plan_id: null, plans: [{ id: 'starter', name: 'Starter', price_usd_month: 500, monthly_credits: 1000 }],
      };
      api.get.mockImplementation(async (url: string) => ({ data: url.includes('/credits/packages') ? [] : status }));
      render(<Subscribe />);
      expect(await screen.findByRole('link', { name: /choose starter/i })).toBeInTheDocument();
      if (sells) {
        expect(await screen.findByRole('button', { name: /buy 100 credits/i })).toBeInTheDocument();
      } else {
        await act(async () => { await Promise.resolve(); });
        expect(screen.queryByRole('button', { name: /buy 100 credits/i })).not.toBeInTheDocument();
        expect(screen.queryByText(/or just buy credits/i)).not.toBeInTheDocument();
      }
    },
  );

  // A zero-credit buyer is sent here by the 402 redirect until the credits arrive.
  describe('just after paying for a top-up', () => {
    let status: Record<string, unknown>;
    beforeEach(() => {
      jest.useFakeTimers({ doNotFake: ['nextTick', 'setImmediate'] });
      window.sessionStorage.setItem('cj.topup.return', JSON.stringify({ baseline: 0, until: Date.now() + 120_000 }));
      stripe.getTopupOptions.mockResolvedValue({ enabled: true, managed: true, amounts: [100], price_per_credit_usd: 1 });
      status = { state: 'expired', gated: true, gate_reason: 'credits_exhausted', spend_blocked: false, credits_remaining: 0, trial_ends_at: null, plan_id: null, plans: [] };
      api.get.mockImplementation(async (url: string) => ({ data: url.includes('/credits/packages') ? [] : status }));
    });
    afterEach(() => {
      jest.useRealTimers();
      window.sessionStorage.clear();
    });

    it('confirms the payment instead of selling again, then lets the buyer in', async () => {
      render(<Subscribe />);
      expect(await screen.findByText(/confirming your payment/i)).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: /buy 100 credits/i })).not.toBeInTheDocument();
      status = { ...status, gated: false, gate_reason: null, credits_remaining: 100 };
      await act(async () => { jest.advanceTimersByTime(5_000); });
      expect(await screen.findByText(/credits have been added/i)).toBeInTheDocument();
      expect(screen.getByRole('button', { name: /go to your dashboard/i })).toBeInTheDocument();
      expect(window.sessionStorage.getItem('cj.topup.return')).toBeNull();
    });

    it('says a plan is still needed when credits alone do not reopen the workspace', async () => {
      status = { ...status, state: 'trial', gate_reason: 'trial_ended', credits_remaining: 100 };
      render(<Subscribe />);
      expect(await screen.findByText(/credits have been added.*choose a plan/i)).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: /go to your dashboard/i })).not.toBeInTheDocument();
    });

    it('says the payment is still processing if the credits take longer', async () => {
      render(<Subscribe />);
      await screen.findByText(/confirming your payment/i);
      await act(async () => { jest.advanceTimersByTime(125_000); });
      expect(await screen.findByText(/still processing/i)).toBeInTheDocument();
      // No second purchase by accident: the buyer has to ask for one.
      expect(screen.queryByRole('button', { name: /buy 100 credits/i })).not.toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: /make a separate purchase/i }));
      expect(await screen.findByRole('button', { name: /buy 100 credits/i })).toBeInTheDocument();
      expect(window.sessionStorage.getItem('cj.topup.return')).toBeNull();
    });
  });
});
