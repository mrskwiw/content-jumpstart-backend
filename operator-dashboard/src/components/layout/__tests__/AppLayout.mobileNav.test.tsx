import { describe, it, expect, jest } from '@jest/globals';
import { act, screen, waitFor, within, fireEvent } from '@testing-library/react';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import AppLayout from '../AppLayout';

jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock('@/api/credits', () => ({ creditsApi: { getBalance: jest.fn(() => Promise.resolve({ balance: 5 })) } }));
jest.mock('@/api/stripe', () => ({ stripeApi: { getConfig: jest.fn(() => Promise.resolve({ enabled: true })) } }));
jest.mock('@/api/teams', () => ({
  TEAM_KEYS: { myInvites: ['team', 'invites', 'mine'] },
  teamsApi: { listMyInvites: jest.fn(() => Promise.resolve({ invites: [] })) },
}));
jest.mock('@/components/ui/AIAssistantSidebar', () => ({ __esModule: true, default: () => null }));

/** Bug #357: at phone width the sidebar is hidden; a menu button must reach every page. */
describe('AppLayout phone navigation', () => {
  it('shows a menu button for small screens only', () => {
    renderWithProviders(<AppLayout />);
    const button = screen.getByRole('button', { name: 'Open navigation menu' });
    expect(button).toHaveClass('md:hidden');
    expect(button).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('opens a drawer with every navigation link, account actions and a close button', async () => {
    renderWithProviders(<AppLayout />);
    const open = screen.getByRole('button', { name: 'Open navigation menu' });
    fireEvent.click(open);
    const dialog = await screen.findByRole('dialog', { name: 'Navigation menu' });
    const nav = within(dialog).getByRole('navigation', { name: 'Main (menu)' });
    for (const label of ['Overview', 'Projects', 'Clients', 'Settings', 'Tool Library', 'Publishing Queue']) {
      expect(within(nav).getByRole('link', { name: label })).toBeInTheDocument();
    }
    expect(within(dialog).getByRole('button', { name: /buy credits/i })).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: /logout/i })).toBeInTheDocument();
    // The modal hides the page behind it from assistive tech, so check the kept reference.
    expect(open).toHaveAttribute('aria-expanded', 'true');
  });

  it('closes after a link is followed', async () => {
    renderWithProviders(<AppLayout />);
    fireEvent.click(screen.getByRole('button', { name: 'Open navigation menu' }));
    const dialog = await screen.findByRole('dialog', { name: 'Navigation menu' });
    fireEvent.click(within(dialog).getByRole('link', { name: 'Clients' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  });

  it('closes with the close button, Escape and a backdrop click', async () => {
    renderWithProviders(<AppLayout />);
    const open = screen.getByRole('button', { name: 'Open navigation menu' });

    fireEvent.click(open);
    fireEvent.click(await screen.findByRole('button', { name: 'Close navigation menu' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());

    fireEvent.click(open);
    fireEvent.keyDown(await screen.findByRole('dialog'), { key: 'Escape' });
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());

    fireEvent.click(open);
    const backdrop = (await screen.findByRole('dialog')).closest('.bg-black\\/40') ?? screen.getByRole('dialog');
    fireEvent.click(backdrop);
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  });

  it('keeps wide content from widening the page: main can shrink below its content', () => {
    renderWithProviders(<AppLayout />);
    expect(document.getElementById('main-content')).toHaveClass('min-w-0', 'flex-1');
  });

  it('keeps the desktop sidebar landmark', () => {
    renderWithProviders(<AppLayout />);
    expect(screen.getByRole('navigation', { name: 'Main' })).toBeInTheDocument();
  });
});

/** Codex review of c5e2e5b7. */
describe('AppLayout phone navigation: breakpoint and focus', () => {
  it('closes the drawer when the window widens past the md breakpoint', async () => {
    let listener: ((e: MediaQueryListEvent) => void) | undefined;
    const original = window.matchMedia;
    window.matchMedia = ((query: string) => ({
      matches: false,
      media: query,
      addEventListener: (_: string, cb: (e: MediaQueryListEvent) => void) => {
        if (query === '(min-width: 768px)') listener = cb; // others (theme) share matchMedia
      },
      removeEventListener: jest.fn(),
    })) as unknown as typeof window.matchMedia;
    try {
      renderWithProviders(<AppLayout />);
      fireEvent.click(screen.getByRole('button', { name: 'Open navigation menu' }));
      await screen.findByRole('dialog');
      act(() => listener?.({ matches: true } as MediaQueryListEvent));
      await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
      // The menu button is hidden at desktop width: focus goes to the content instead.
      expect(document.activeElement).toBe(document.getElementById('main-content'));
    } finally {
      window.matchMedia = original;
    }
  });

  it('leaves focus on the page content after a link, not on the menu button', async () => {
    renderWithProviders(<AppLayout />);
    const open = screen.getByRole('button', { name: 'Open navigation menu' });
    open.focus();
    fireEvent.click(open);
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('link', { name: 'Clients' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(document.activeElement).toBe(document.getElementById('main-content'));
  });

  it('still returns focus to the menu button when dismissed without navigating', async () => {
    renderWithProviders(<AppLayout />);
    const open = screen.getByRole('button', { name: 'Open navigation menu' });
    open.focus();
    fireEvent.click(open);
    fireEvent.click(await screen.findByRole('button', { name: 'Close navigation menu' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(document.activeElement).toBe(open);
  });
});

/** Codex review of 72248677. */
describe('AppLayout phone navigation: Buy Credits', () => {
  it('leaves focus on the page content after Buy Credits, even when only the query changes', async () => {
    window.history.pushState({}, '', '/dashboard/settings'); // BrowserRouter reads the URL
    renderWithProviders(<AppLayout />);
    const open = screen.getByRole('button', { name: 'Open navigation menu' });
    open.focus();
    fireEvent.click(open);
    const dialog = await screen.findByRole('dialog');
    const buy = within(dialog).getByRole('button', { name: /buy credits/i });
    await waitFor(() => expect(buy).toBeEnabled());
    fireEvent.click(buy);
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(window.location.search).toBe('?tab=credits');
    expect(document.activeElement).toBe(document.getElementById('main-content'));
    window.history.pushState({}, '', '/');
  });
});

/** Codex review of 86e13c87. */
describe('AppLayout phone navigation: resize while closed', () => {
  it('a breakpoint change with the drawer closed does not change where Escape sends focus', async () => {
    const listeners: Array<(e: MediaQueryListEvent) => void> = [];
    const original = window.matchMedia;
    window.matchMedia = ((query: string) => ({
      matches: false,
      media: query,
      addEventListener: (_: string, cb: (e: MediaQueryListEvent) => void) => {
        if (query === '(min-width: 768px)') listeners.push(cb);
      },
      removeEventListener: (_: string, cb: (e: MediaQueryListEvent) => void) => {
        const i = listeners.indexOf(cb);
        if (i >= 0) listeners.splice(i, 1);
      },
    })) as unknown as typeof window.matchMedia;
    try {
      renderWithProviders(<AppLayout />);
      // Widen and narrow while the drawer is closed.
      act(() => listeners.forEach((cb) => cb({ matches: true } as MediaQueryListEvent)));
      act(() => listeners.forEach((cb) => cb({ matches: false } as MediaQueryListEvent)));
      const open = screen.getByRole('button', { name: 'Open navigation menu' });
      open.focus();
      fireEvent.click(open);
      fireEvent.keyDown(await screen.findByRole('dialog'), { key: 'Escape' });
      await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
      expect(document.activeElement).toBe(open);
    } finally {
      window.matchMedia = original;
    }
  });
});
