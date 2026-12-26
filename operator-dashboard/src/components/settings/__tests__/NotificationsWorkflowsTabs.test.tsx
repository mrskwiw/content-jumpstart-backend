/**
 * Notifications (server-saved email choices) and Workflows (browser-saved, Bug #317).
 */
import { describe, it, expect, beforeEach, jest } from '@jest/globals';
import { screen, waitFor } from '@testing-library/react';
import { renderWithProviders, userEvent } from '@/__tests__/setup/test-utils';
import { toast } from 'sonner';
import { notificationsApi } from '@/api/notifications';
import { NotificationsTab } from '../NotificationsTab';
import { WorkflowsTab } from '../WorkflowsTab';

jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock('@/api/notifications', () => ({
  NOTIFICATION_KEYS: { all: ['notifications'], prefs: ['notifications', 'prefs'] },
  notificationsApi: { getPreferences: jest.fn(), putPreferences: jest.fn() },
}));

const getPreferences = notificationsApi.getPreferences as jest.Mock;
const putPreferences = notificationsApi.putPreferences as jest.Mock;

/** Server preferences fixture: publish_failed on, post_approved off. */
const PREFS = {
  events: [
    { event_type: 'publish_failed', label: 'Publish failed', email_enabled: true, default: true },
    { event_type: 'post_approved', label: 'Post approved', email_enabled: false, default: false },
  ],
};

describe('Notifications / Workflows persistence', () => {
  beforeEach(() => {
    localStorage.clear();
    jest.clearAllMocks();
    getPreferences.mockResolvedValue(PREFS);
    putPreferences.mockImplementation(async (m: Record<string, boolean>) => ({
      events: PREFS.events.map(e => ({ ...e, email_enabled: m[e.event_type] ?? e.email_enabled })),
    }));
  });

  it('Notifications: loads one Email me switch per event from the API', async () => {
    renderWithProviders(<NotificationsTab />);
    expect(await screen.findByLabelText('Email me: Publish failed')).toBeChecked();
    expect(screen.getByLabelText('Email me: Post approved')).not.toBeChecked();
    expect(screen.getByRole('button', { name: /save changes/i })).toBeDisabled();
  });

  it('Notifications: Save sends exactly the changed map and keeps the result', async () => {
    const user = userEvent.setup();
    renderWithProviders(<NotificationsTab />);
    await user.click(await screen.findByLabelText('Email me: Post approved'));
    await user.click(screen.getByRole('button', { name: /save changes/i }));
    await waitFor(() => expect(putPreferences).toHaveBeenCalledTimes(1));
    expect(putPreferences.mock.calls[0][0]).toEqual({ post_approved: true });
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Settings saved'));
    expect(screen.getByLabelText('Email me: Post approved')).toBeChecked();
    expect(screen.getByRole('button', { name: /save changes/i })).toBeDisabled();
  });

  it('Notifications: flipping a switch back leaves nothing to save', async () => {
    const user = userEvent.setup();
    renderWithProviders(<NotificationsTab />);
    const sw = await screen.findByLabelText('Email me: Post approved');
    await user.click(sw);
    await user.click(sw);
    expect(screen.getByRole('button', { name: /save changes/i })).toBeDisabled();
  });

  it('Notifications: Discard changes restores the server values', async () => {
    const user = userEvent.setup();
    renderWithProviders(<NotificationsTab />);
    const sw = await screen.findByLabelText('Email me: Publish failed');
    await user.click(sw);
    expect(sw).not.toBeChecked();
    await user.click(screen.getByRole('button', { name: /discard changes/i }));
    expect(sw).toBeChecked();
    expect(putPreferences).not.toHaveBeenCalled();
  });

  it('Notifications: a failed save shows an error and keeps the draft', async () => {
    putPreferences.mockRejectedValueOnce(new Error('boom'));
    const user = userEvent.setup();
    renderWithProviders(<NotificationsTab />);
    await user.click(await screen.findByLabelText('Email me: Post approved'));
    await user.click(screen.getByRole('button', { name: /save changes/i }));
    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect(screen.getByLabelText('Email me: Post approved')).toBeChecked();
  });

  it('Notifications: shows the exact note and no browser-only banner', async () => {
    renderWithProviders(<NotificationsTab />);
    expect(
      await screen.findByText('Every alert appears in the app. Choose which ones also come by email.')
    ).toBeInTheDocument();
    expect(screen.queryByText(/saved on this browser only/i)).not.toBeInTheDocument();
  });

  it('Notifications: a load failure is reported', async () => {
    getPreferences.mockRejectedValueOnce(new Error('down'));
    renderWithProviders(<NotificationsTab />);
    expect(await screen.findByRole('alert')).toHaveTextContent(/could not load/i);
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

  it('Workflows still says it is saved on this browser only and not yet applied (final review F6)', () => {
    renderWithProviders(<WorkflowsTab />);
    expect(screen.getByText(/saved on this browser only; not yet applied to emails or automation/i)).toBeInTheDocument();
    expect(screen.queryByText(/evaluated in real-time/i)).not.toBeInTheDocument();
  });
});
