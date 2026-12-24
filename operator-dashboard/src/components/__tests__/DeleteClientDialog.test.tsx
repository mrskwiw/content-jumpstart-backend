import { describe, it, expect } from '@jest/globals';
import { render, screen } from '@testing-library/react';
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
        'Acme and its 2 project(s) will be hidden. You can restore them from Show Archived within 90 days.',
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Archive client' })).toBeInTheDocument();
    expect(document.body.textContent ?? '').not.toMatch(/permanently/i);
  });

  it('states no count when the project count is unknown', () => {
    render(<DeleteClientDialog {...baseProps} projectCount={undefined} />);
    expect(
      screen.getByText(
        'Acme and its projects will be hidden. You can restore them from Show Archived within 90 days.',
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
});
