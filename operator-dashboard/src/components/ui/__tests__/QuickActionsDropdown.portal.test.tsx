/** issue-027: the row menu renders in a portal so a scrolling/overflow-hidden table cannot clip it. */
import { describe, it, expect, jest } from '@jest/globals';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QuickActionsDropdown } from '../QuickActionsDropdown';

function renderInClippingContainer(onClick = jest.fn()) {
  return render(
    <div data-testid="table-container" style={{ overflow: 'auto', height: 40 }}>
      <QuickActionsDropdown
        actions={[
          { label: 'View Details', onClick },
          { label: 'Archive Client', onClick: jest.fn(), variant: 'danger' },
        ]}
      />
    </div>,
  );
}

describe('QuickActionsDropdown portal', () => {
  it('renders the open menu outside the table container', async () => {
    const user = userEvent.setup();
    renderInClippingContainer();
    await user.click(screen.getByRole('button', { name: 'More actions' }));
    const item = screen.getByRole('button', { name: 'Archive Client' });
    expect(screen.getByTestId('table-container')).not.toContainElement(item);
    expect(document.body).toContainElement(item);
    expect(screen.getByRole('group', { name: 'Actions' })).toHaveStyle({ position: 'fixed' });
  });

  it('still runs the action and closes the menu', async () => {
    const user = userEvent.setup();
    const onClick = jest.fn();
    renderInClippingContainer(onClick);
    await user.click(screen.getByRole('button', { name: 'More actions' }));
    await user.click(screen.getByRole('button', { name: 'View Details' }));
    expect(onClick).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('group', { name: 'Actions' })).not.toBeInTheDocument();
  });

  it('Escape from inside the portal menu closes it and returns focus to the trigger', async () => {
    const user = userEvent.setup();
    renderInClippingContainer();
    const trigger = screen.getByRole('button', { name: 'More actions' });
    await user.click(trigger);
    screen.getByRole('button', { name: 'View Details' }).focus();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('group', { name: 'Actions' })).not.toBeInTheDocument();
    expect(trigger).toHaveFocus();
  });

  it('closes on an outside click but not on a click inside the portal menu', async () => {
    const user = userEvent.setup();
    render(
      <div>
        <button>outside</button>
        <QuickActionsDropdown actions={[{ label: 'Disabled', onClick: jest.fn(), disabled: true }]} />
      </div>,
    );
    await user.click(screen.getByRole('button', { name: 'More actions' }));
    await user.click(screen.getByRole('group', { name: 'Actions' }));
    expect(screen.getByRole('group', { name: 'Actions' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'outside' }));
    expect(screen.queryByRole('group', { name: 'Actions' })).not.toBeInTheDocument();
  });

  describe('keyboard focus (issue-027 follow-up)', () => {
    function renderThree() {
      return render(
        <QuickActionsDropdown
          actions={[
            { label: 'Disabled First', onClick: jest.fn(), disabled: true },
            { label: 'View Details', onClick: jest.fn() },
            { label: 'Edit', onClick: jest.fn() },
            { label: 'Archive Client', onClick: jest.fn(), variant: 'danger' },
          ]}
        />,
      );
    }

    it('Enter on the trigger moves focus to the first enabled item', async () => {
      const user = userEvent.setup();
      renderThree();
      await user.tab();
      expect(screen.getByRole('button', { name: 'More actions' })).toHaveFocus();
      await user.keyboard('{Enter}');
      expect(screen.getByRole('button', { name: 'View Details' })).toHaveFocus();
    });

    it('ArrowDown/ArrowUp move between enabled items and stop at the ends', async () => {
      const user = userEvent.setup();
      renderThree();
      await user.tab();
      await user.keyboard('{Enter}');
      await user.keyboard('{ArrowDown}');
      expect(screen.getByRole('button', { name: 'Edit' })).toHaveFocus();
      await user.keyboard('{ArrowDown}');
      expect(screen.getByRole('button', { name: 'Archive Client' })).toHaveFocus();
      await user.keyboard('{ArrowDown}');
      expect(screen.getByRole('button', { name: 'View Details' })).toHaveFocus();
      await user.keyboard('{ArrowUp}');
      expect(screen.getByRole('button', { name: 'Archive Client' })).toHaveFocus();
    });

    it('Escape after keyboard open returns focus to the trigger', async () => {
      const user = userEvent.setup();
      renderThree();
      await user.tab();
      await user.keyboard('{Enter}');
      await user.keyboard('{Escape}');
      expect(screen.queryByRole('group', { name: 'Actions' })).not.toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'More actions' })).toHaveFocus();
    });
  });
});
