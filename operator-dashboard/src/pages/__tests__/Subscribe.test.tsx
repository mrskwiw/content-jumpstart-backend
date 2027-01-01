/**
 * /subscribe: Buy sends the full checkout request (Bug #315) and a failure is visible.
 */
import { describe, it, expect, jest, beforeEach } from '@jest/globals';
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders as render } from '@/__tests__/setup/test-utils';
import Subscribe from '../Subscribe';
import apiClient from '@/api/client';
import { stripeApi } from '@/api/stripe';

jest.mock('@/api/client', () => ({ __esModule: true, default: { get: jest.fn(), post: jest.fn() } }));
jest.mock('@/api/stripe', () => ({ stripeApi: { createCheckoutSession: jest.fn() } }));
jest.mock('@/contexts/AuthContext', () => ({
  useAuth: () => ({ logout: jest.fn(), user: { id: 'u', isSuperuser: false } }),
  AuthProvider: ({ children }: { children: unknown }) => children,
}));

const api = apiClient as jest.Mocked<typeof apiClient>;
const stripe = stripeApi as jest.Mocked<typeof stripeApi>;

describe('Subscribe', () => {
  beforeEach(() => {
    jest.clearAllMocks();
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
});
