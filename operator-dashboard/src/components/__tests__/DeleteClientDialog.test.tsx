import { describe, it, expect } from '@jest/globals';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { DeleteClientDialog } from '../DeleteClientDialog';

const baseProps = {
  open: true,
  onOpenChange: jest.fn(),
  clientId: 'c1',
  clientName: 'Acme',
  onConfirmDelete: jest.fn().mockResolvedValue(undefined),
};

describe('DeleteClientDialog', () => {
  it('delete dialog copy matches the archive action', () => {
    render(<DeleteClientDialog {...baseProps} projectCount={2} />);

    expect(screen.getByText('Archive Acme?')).toBeInTheDocument();
    expect(screen.getByText(/2 project\(s\) will be hidden/)).toBeInTheDocument();
    expect(
      screen.getByText(
        'Acme and its 2 project(s) will be hidden. You can restore them from Show Archived within 90 days.' +
          ' Its scheduled posts will be cancelled; those still in the future are re-queued if you restore it.',
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Archive client' })).toBeInTheDocument();
    expect(document.body.textContent ?? '').not.toMatch(/permanently/i);
  });

  it('states no count when the project count is unknown', () => {
    render(<DeleteClientDialog {...baseProps} projectCount={undefined} />);
    expect(
      screen.getByText(
        'Acme and its projects will be hidden. You can restore them from Show Archived within 90 days.' +
          ' Its scheduled posts will be cancelled; those still in the future are re-queued if you restore it.',
      ),
    ).toBeInTheDocument();
  });

  it('keeps permanent-erase copy only when the permanent path is offered', () => {
    render(
      <DeleteClientDialog
        {...baseProps}
        projectCount={0}
        onConfirmPermanentDelete={jest.fn().mockResolvedValue(undefined)}
      />,
    );
    expect(screen.getByText(/permanently erase all data/i)).toBeInTheDocument();
  });

  it('#341: double-clicking Archive client confirms once; a rejected archive keeps the dialog open', async () => {
    const onConfirmDelete = jest.fn(() => new Promise<void>((_, reject) => setTimeout(() => reject(new Error('x')), 30)));
    const onOpenChange = jest.fn();
    render(<DeleteClientDialog {...baseProps} projectCount={0} onConfirmDelete={onConfirmDelete} onOpenChange={onOpenChange} />);
    const btn = screen.getByRole('button', { name: 'Archive client' });
    fireEvent.click(btn);
    fireEvent.click(btn);
    await waitFor(() => expect(onConfirmDelete).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Archive client' })).toBeEnabled());
    expect(onOpenChange).not.toHaveBeenCalledWith(false);
  });
});
