import { describe, it, expect, jest, beforeEach } from '@jest/globals';
import { screen, waitFor } from '@testing-library/react';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import AppLayout from '../AppLayout';
import { stripeApi } from '@/api/stripe';

jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock('@/api/credits', () => ({ creditsApi: { getBalance: jest.fn(() => Promise.resolve({ balance: 5 })) } }));
jest.mock('@/api/stripe', () => ({ stripeApi: { getConfig: jest.fn(), getTopupOptions: jest.fn() } }));
jest.mock('@/api/teams', () => ({
  TEAM_KEYS: { myInvites: ['team', 'invites', 'mine'] },
  teamsApi: { listMyInvites: jest.fn(() => Promise.resolve({ invites: [] })) },
}));
jest.mock('@/components/ui/AIAssistantSidebar', () => ({ __esModule: true, default: () => null }));

const stripe = stripeApi as jest.Mocked<typeof stripeApi>;

/** QA-1223 issue-021: Buy Credits must not invite a purchase the server cannot take. */
describe('AppLayout Buy Credits when payments are off', () => {
  beforeEach(() => {
    stripe.getTopupOptions.mockResolvedValue({ enabled: false, managed: false, subscribed: true, amounts: [], price_per_credit_usd: 1 });
  });

  // BUGS #371: top-ups go through the control plane, so this workspace's own key is moot.
  it.each([[true, false], [false, true]])(
    'follows the top-ups on a managed workspace (ready: %s)',
    async (ready, localStripe) => {
      stripe.getConfig.mockResolvedValue({ enabled: localStripe });
      stripe.getTopupOptions.mockResolvedValue({ enabled: ready, managed: true, subscribed: true, amounts: [100], price_per_credit_usd: 1 });
      renderWithProviders(<AppLayout />);
      const btn = screen.getByRole('button', { name: /buy credits/i });
      await waitFor(() => expect(stripe.getConfig).toHaveBeenCalled());
      await waitFor(() => (ready ? expect(btn).toBeEnabled() : expect(btn).toBeDisabled()));
    },
  );

  it('disables the header button with an explanation', async () => {
    stripe.getConfig.mockResolvedValue({ enabled: false });
    renderWithProviders(<AppLayout />);
    const btn = screen.getByRole('button', { name: /buy credits/i });
    await waitFor(() => expect(btn).toBeDisabled());
    expect(btn).toHaveAttribute('title', 'Payments are not configured on this server');
  });

  it('keeps the button enabled when payments are on', async () => {
    stripe.getConfig.mockResolvedValue({ enabled: true });
    renderWithProviders(<AppLayout />);
    await waitFor(() => expect(stripe.getConfig).toHaveBeenCalled());
    expect(screen.getByRole('button', { name: /buy credits/i })).toBeEnabled();
  });
});
