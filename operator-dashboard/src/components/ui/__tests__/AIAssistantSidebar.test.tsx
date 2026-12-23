import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import AIAssistantSidebar from '../AIAssistantSidebar';

jest.mock('@/api/assistant', () => ({
  assistantApi: {
    listConversations: jest.fn().mockResolvedValue([]),
    getSuggestions: jest.fn().mockResolvedValue([]),
    getConversation: jest.fn().mockResolvedValue({ messages: [] }),
    deleteConversation: jest.fn().mockResolvedValue(undefined),
  },
}));
jest.mock('@/utils/streamChat', () => ({ streamChat: jest.fn() }));

/**
 * a11y-001/002 (web-qa audit, 2026-09-19): the assistant widget mounts on every
 * authenticated page, and its message box and send button had no accessible name —
 * a placeholder isn't one, and the send button holds only an icon.
 */
describe('AIAssistantSidebar accessibility', () => {
  beforeAll(() => {
    // jsdom has no layout, so no scrollIntoView; the component auto-scrolls on mount.
    Element.prototype.scrollIntoView = jest.fn();
  });

  const renderSidebar = () =>
    render(
      <MemoryRouter>
        <AIAssistantSidebar />
      </MemoryRouter>
    );

  const openDrawer = () =>
    fireEvent.click(screen.getByRole('button', { name: /toggle ai assistant/i }));

  it('gives the message box an accessible name', () => {
    renderSidebar();
    openDrawer();
    expect(screen.getByRole('textbox', { name: /message the ai assistant/i })).toBeInTheDocument();
  });

  it('gives the icon-only send button an accessible name', () => {
    renderSidebar();
    openDrawer();
    expect(screen.getByRole('button', { name: /send message/i })).toBeInTheDocument();
  });

  // BUGS #285: the drawer overlays page controls, so it must be easy to dismiss and
  // must not leave its controls reachable by keyboard while it is closed.
  it('keeps the closed drawer out of the accessibility tree and tab order', () => {
    renderSidebar();
    expect(screen.queryByRole('textbox', { name: /message the ai assistant/i })).toBeNull();
    const drawer = document.getElementById('ai-assistant-drawer');
    expect(drawer).toHaveAttribute('aria-hidden', 'true');
    expect(drawer?.className).toContain('invisible');
    expect(screen.getByRole('button', { name: /toggle ai assistant/i })).toHaveAttribute(
      'aria-expanded',
      'false'
    );
  });

  it('closes on Escape', () => {
    renderSidebar();
    openDrawer();
    expect(screen.getByRole('dialog', { name: /ai assistant/i })).toBeInTheDocument();
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('dialog', { name: /ai assistant/i })).toBeNull();
  });

  it('closes from its labelled close button', () => {
    renderSidebar();
    openDrawer();
    fireEvent.click(screen.getByRole('button', { name: /close ai assistant/i }));
    expect(document.getElementById('ai-assistant-drawer')).toHaveAttribute('aria-hidden', 'true');
  });

  it('returns focus to the toggle when Escape closes it from the message box', () => {
    renderSidebar();
    openDrawer();
    const box = screen.getByRole('textbox', { name: /message the ai assistant/i });
    box.focus();
    fireEvent.keyDown(box, { key: 'Escape' });
    expect(document.activeElement).toBe(
      screen.getByRole('button', { name: /toggle ai assistant/i })
    );
  });

  it('ignores Escape while an input method is composing', () => {
    renderSidebar();
    openDrawer();
    fireEvent.keyDown(document, { key: 'Escape', isComposing: true });
    expect(screen.getByRole('dialog', { name: /ai assistant/i })).toBeInTheDocument();
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('dialog', { name: /ai assistant/i })).toBeNull();
  });

  // Bug #305: opening moves focus in, and Tab must not leave the overlaying drawer.
  it('moves focus to the message box when opened', () => {
    renderSidebar();
    openDrawer();
    expect(screen.getByRole('textbox', { name: /message the ai assistant/i })).toHaveFocus();
  });

  it('traps Tab: from the last control it wraps to the first, and Shift+Tab wraps back', () => {
    renderSidebar();
    openDrawer();
    const drawer = document.getElementById('ai-assistant-drawer') as HTMLElement;
    const focusable = Array.from(
      drawer.querySelectorAll<HTMLElement>('button:not([disabled]), textarea:not([disabled])')
    );
    const first = focusable[0];
    const last = focusable[focusable.length - 1];

    last.focus();
    fireEvent.keyDown(last, { key: 'Tab' });
    expect(first).toHaveFocus();

    fireEvent.keyDown(first, { key: 'Tab', shiftKey: true });
    expect(last).toHaveFocus();
  });
});
