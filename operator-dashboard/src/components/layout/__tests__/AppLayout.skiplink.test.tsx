import { describe, it, expect, jest } from '@jest/globals';
import { screen } from '@testing-library/react';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import AppLayout from '../AppLayout';

jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock('@/api/credits', () => ({ creditsApi: { getBalance: jest.fn(() => Promise.resolve({ balance: 5 })) } }));
jest.mock('@/api/teams', () => ({
  TEAM_KEYS: { myInvites: ['team', 'invites', 'mine'] },
  teamsApi: { listMyInvites: jest.fn(() => Promise.resolve({ invites: [] })) },
}));
jest.mock('@/components/ui/AIAssistantSidebar', () => ({ __esModule: true, default: () => null }));

/** Bug #305: keyboard users skip ~20 nav stops via a skip link to <main id="main-content">. */
describe('AppLayout skip link (#305)', () => {
  it('has a skip link that targets the main landmark', () => {
    renderWithProviders(<AppLayout />);
    const link = screen.getByRole('link', { name: /skip to main content/i });
    expect(link).toHaveAttribute('href', '#main-content');
    expect(screen.getByRole('main')).toHaveAttribute('id', 'main-content');
  });

  it('is the first focusable element in the layout', () => {
    const { container } = renderWithProviders(<AppLayout />);
    const firstFocusable = container.querySelector<HTMLElement>('a[href], button, input, select, textarea');
    expect(firstFocusable).toHaveTextContent(/skip to main content/i);
  });
});
