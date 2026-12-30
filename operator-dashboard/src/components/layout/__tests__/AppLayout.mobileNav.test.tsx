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

/**
 * A controllable matchMedia: `set(width >= md)` flips the breakpoint and notifies
 * the md-query listeners, like a real rotation or resize.
 */
function mockBreakpoint(initialDesktop = false) {
  let desktop = initialDesktop;
  const listeners = new Set<() => void>();
  const original = window.matchMedia;
  window.matchMedia = ((query: string) => {
    const isMd = query === '(min-width: 768px)';
    return {
      get matches() {
        return isMd ? desktop : false;
      },
      media: query,
      addEventListener: (_: string, cb: () => void) => {
        if (isMd) listeners.add(cb);
      },
      removeEventListener: (_: string, cb: () => void) => {
        listeners.delete(cb);
      },
    };
  }) as unknown as typeof window.matchMedia;
  return {
    set(next: boolean) {
      desktop = next;
      act(() => listeners.forEach((cb) => cb()));
    },
    restore() {
      window.matchMedia = original;
    },
  };
}

/** Codex reviews of c5e2e5b7, 86e13c87 and b19075ba: the md breakpoint. */
describe('AppLayout phone navigation: breakpoint', () => {
  it('closes the drawer when the window widens, focusing the content (the button is hidden)', async () => {
    const bp = mockBreakpoint();
    try {
      renderWithProviders(<AppLayout />);
      fireEvent.click(screen.getByRole('button', { name: 'Open navigation menu' }));
      await screen.findByRole('dialog');
      bp.set(true);
      await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
      expect(document.activeElement).toBe(document.getElementById('main-content'));
    } finally {
      bp.restore();
    }
  });

  it('never opens the drawer when the width is already past the breakpoint (no change event)', async () => {
    const bp = mockBreakpoint(true);
    try {
      renderWithProviders(<AppLayout />);
      fireEvent.click(screen.getByRole('button', { name: 'Open navigation menu' }));
      await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    } finally {
      bp.restore();
    }
  });

  it('a resize with the drawer closed does not change where Escape sends focus', async () => {
    const bp = mockBreakpoint();
    try {
      renderWithProviders(<AppLayout />);
      bp.set(true);
      bp.set(false);
      const open = screen.getByRole('button', { name: 'Open navigation menu' });
      open.focus();
      fireEvent.click(open);
      fireEvent.keyDown(await screen.findByRole('dialog'), { key: 'Escape' });
      await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
      expect(document.activeElement).toBe(open);
    } finally {
      bp.restore();
    }
  });

  it('stays closed after narrowing back: a widen-close is a real close', async () => {
    const bp = mockBreakpoint();
    try {
      renderWithProviders(<AppLayout />);
      fireEvent.click(screen.getByRole('button', { name: 'Open navigation menu' }));
      await screen.findByRole('dialog');
      bp.set(true);
      await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
      bp.set(false);
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    } finally {
      bp.restore();
    }
  });
});

/** Codex review of 0af785ed: the layout mounts on a legacy-only MediaQueryList. */
describe('AppLayout phone navigation: legacy matchMedia', () => {
  it('mounts on a first visit, closes on widen and unsubscribes with only addListener/removeListener', async () => {
    let desktop = false;
    const listeners = new Set<() => void>();
    const themeListeners = new Set<() => void>();
    const original = window.matchMedia;
    window.matchMedia = ((query: string) => ({
      get matches() {
        return query === '(min-width: 768px)' ? desktop : false;
      },
      media: query,
      addListener: (cb: () => void) => {
        if (query === '(min-width: 768px)') listeners.add(cb);
        if (query === '(prefers-color-scheme: dark)') themeListeners.add(cb);
      },
      removeListener: (cb: () => void) => {
        listeners.delete(cb);
        themeListeners.delete(cb);
      },
    })) as unknown as typeof window.matchMedia;
    try {
      // No saved theme: a first visit, so ThemeProvider follows the system theme
      // and subscribes too (#363). Both listeners must work on the legacy API.
      localStorage.removeItem('theme');
      const { unmount } = renderWithProviders(<AppLayout />);
      expect(listeners.size).toBe(1); // the md breakpoint (layout)
      expect(themeListeners.size).toBe(1); // prefers-color-scheme (ThemeProvider)
      fireEvent.click(screen.getByRole('button', { name: 'Open navigation menu' }));
      await screen.findByRole('dialog');
      desktop = true;
      act(() => listeners.forEach((cb) => cb()));
      await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
      unmount();
      expect(listeners.size).toBe(0);
      expect(themeListeners.size).toBe(0);
    } finally {
      window.matchMedia = original;
    }
  });
});
