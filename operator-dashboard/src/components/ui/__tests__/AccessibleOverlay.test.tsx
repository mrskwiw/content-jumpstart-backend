/**
 * Bug #305: the shared accessible modal/drawer primitive. Every migrated overlay
 * (Edit Client, integration Configure, research result, deliverable drawer, post
 * view, Dialog) gets role=dialog, focus-in, Escape-to-close and focus-return here.
 */
import { useState } from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { AccessibleOverlay } from '../AccessibleOverlay';

function Harness({ onClose }: { onClose?: () => void }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button onClick={() => setOpen(true)}>Open it</button>
      <AccessibleOverlay
        open={open}
        title="Edit thing"
        onClose={() => {
          onClose?.();
          setOpen(false);
        }}
      >
        <button>First action</button>
        <button>Last action</button>
      </AccessibleOverlay>
    </>
  );
}

describe('AccessibleOverlay', () => {
  it('renders nothing while closed', () => {
    render(<AccessibleOverlay open={false} onClose={jest.fn()} title="x">body</AccessibleOverlay>);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('is a named modal dialog', () => {
    render(<AccessibleOverlay open onClose={jest.fn()} title="Edit thing">body</AccessibleOverlay>);
    const dialog = screen.getByRole('dialog', { name: 'Edit thing' });
    expect(dialog).toHaveAttribute('aria-modal', 'true');
  });

  it('moves focus inside on open', () => {
    render(<Harness />);
    fireEvent.click(screen.getByRole('button', { name: 'Open it' }));
    expect(screen.getByRole('dialog')).toContainElement(document.activeElement as HTMLElement);
  });

  it('closes on Escape and returns focus to the trigger', async () => {
    const onClose = jest.fn();
    render(<Harness onClose={onClose} />);
    const trigger = screen.getByRole('button', { name: 'Open it' });
    trigger.focus();
    fireEvent.click(trigger);
    expect(screen.getByRole('dialog')).toBeInTheDocument();

    fireEvent.keyDown(document.activeElement as HTMLElement, { key: 'Escape' });

    expect(onClose).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    // Radix restores focus on a zero-delay timeout after unmount.
    await waitFor(() => expect(trigger).toHaveFocus());
  });
});
