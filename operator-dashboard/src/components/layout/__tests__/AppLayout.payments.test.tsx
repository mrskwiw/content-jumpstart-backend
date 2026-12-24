import { describe, it, expect, jest } from '@jest/globals';
import { screen, waitFor } from '@testing-library/react';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import AppLayout from '../AppLayout';
import { stripeApi } from '@/api/stripe';

jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock('@/api/credits', () => ({ creditsApi: { getBalance: jest.fn(() => Promise.resolve({ balance: 5 })) } }));
jest.mock('@/api/stripe', () => ({ stripeApi: { getConfig: jest.fn() } }));
jest.mock('@/api/teams', () => ({
  TEAM_KEYS: { myInvites: ['team', 'invites', 'mine'] },
  teamsApi: { listMyInvites: jest.fn(() => Promise.resolve({ invites: [] })) },
}));
jest.mock('@/components/ui/AIAssistantSidebar', () => ({ __esModule: true, default: () => null }));

const stripe = stripeApi as jest.Mocked<typeof stripeApi>;

/** QA-1223 issue-021: Buy Credits must not invite a purchase the server cannot take. */
describe('AppLayout Buy Credits when payments are off', () => {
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
