/**
 * Notifications page: no notifications/tasks API exists yet (Bug #307/#317), so the page
 * must be an honest "coming soon" state with no fake data or inert controls.
 */
import { describe, it, expect } from '@jest/globals';
import { screen } from '@testing-library/react';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import Notifications from '../Notifications';

describe('Notifications Page', () => {
  it('shows a coming-soon state', () => {
    renderWithProviders(<Notifications />);
    expect(screen.getByRole('heading', { name: /notifications/i })).toBeInTheDocument();
    expect(screen.getByText(/coming soon/i)).toBeInTheDocument();
  });

  it('contains no demo data', () => {
    const { container } = renderWithProviders(<Notifications />);
    expect(container).not.toHaveTextContent(/acme corp|startupxyz/i);
  });

  it('has no inert controls (Mark Read, Archive, New Task)', () => {
    renderWithProviders(<Notifications />);
    expect(screen.queryByRole('button', { name: /mark read|archive|new task/i })).not.toBeInTheDocument();
    expect(screen.queryByText(/task creation form would go here/i)).not.toBeInTheDocument();
  });
});
