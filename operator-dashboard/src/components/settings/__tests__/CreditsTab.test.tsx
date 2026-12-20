/**
 * CreditsTab: Grant Free Credits renders and grants (Bug #313), checkout / portal
 * failures are visible and use the shared helper (Bug #315), history pages (Bug #316).
 */
import { describe, it, expect, jest, beforeEach } from '@jest/globals';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders as render } from '@/__tests__/setup/test-utils';
import { CreditsTab } from '../CreditsTab';
import { creditsApi } from '@/api/credits';
import { stripeApi } from '@/api/stripe';
import { adminApi } from '@/api/admin';

jest.mock('@/api/credits', () => ({
  creditsApi: { getBalance: jest.fn(), getPackages: jest.fn(), getTransactions: jest.fn() },
}));
jest.mock('@/api/stripe', () => ({
  stripeApi: { getPayments: jest.fn(), createCheckoutSession: jest.fn(), getBillingPortalUrl: jest.fn() },
}));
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
});
