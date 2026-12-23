/**
 * Notifications and Workflows persist on Save and survive a reload (Bug #317).
 */
import { describe, it, expect, beforeEach, jest } from '@jest/globals';
import { screen } from '@testing-library/react';
import { renderWithProviders, userEvent } from '@/__tests__/setup/test-utils';
import { toast } from 'sonner';
import { NotificationsTab } from '../NotificationsTab';
import { WorkflowsTab } from '../WorkflowsTab';

jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

describe('Notifications / Workflows persistence', () => {
  beforeEach(() => {
    localStorage.clear();
    jest.clearAllMocks();
  });

  it('Notifications: a saved toggle is still set after remount; unsaved is not', async () => {
    const user = userEvent.setup();
    const first = renderWithProviders(<NotificationsTab />);
    const feedback = screen.getByLabelText('Client feedback received');
    expect(feedback).not.toBeChecked();
    expect(screen.getByRole('button', { name: /save changes/i })).toBeDisabled();
    await user.click(feedback);
    await user.click(screen.getByRole('button', { name: /save changes/i }));
    expect(toast.success).toHaveBeenCalledWith('Settings saved');
    expect(JSON.parse(localStorage.getItem('cj:settings:notifications') ?? '{}')).toMatchObject({
      client_feedback: true,
      deliverable_ready: true,
    });
    first.unmount();
    renderWithProviders(<NotificationsTab />);
    expect(screen.getByLabelText('Client feedback received')).toBeChecked();
  });

  it('Notifications: Reset restores defaults in the draft', async () => {
    const user = userEvent.setup();
    renderWithProviders(<NotificationsTab />);
    await user.click(screen.getByLabelText('Sound alerts'));
    expect(screen.getByLabelText('Sound alerts')).toBeChecked();
    await user.click(screen.getByRole('button', { name: /reset to defaults/i }));
    expect(screen.getByLabelText('Sound alerts')).not.toBeChecked();
  });

  it('Workflows: the rule switch persists on Save', async () => {
    const user = userEvent.setup();
    const first = renderWithProviders(<WorkflowsTab />);
    const toggle = screen.getByLabelText(/Enable: Send client satisfaction survey/);
    expect(toggle).toBeChecked();
    await user.click(toggle);
    await user.click(screen.getByRole('button', { name: /save changes/i }));
    expect(JSON.parse(localStorage.getItem('cj:settings:workflows') ?? '{}')).toMatchObject({
      survey_enabled: false,
    });
    first.unmount();
    renderWithProviders(<WorkflowsTab />);
    expect(screen.getByLabelText(/Enable: Send client satisfaction survey/)).not.toBeChecked();
  });

  it('both tabs say they are saved on this browser only and not yet applied (final review F6)', () => {
    const first = renderWithProviders(<NotificationsTab />);
    expect(screen.getByText(/saved on this browser only; not yet applied to emails or automation/i)).toBeInTheDocument();
    first.unmount();
    renderWithProviders(<WorkflowsTab />);
    expect(screen.getByText(/saved on this browser only; not yet applied to emails or automation/i)).toBeInTheDocument();
    expect(screen.queryByText(/evaluated in real-time/i)).not.toBeInTheDocument();
  });
});
