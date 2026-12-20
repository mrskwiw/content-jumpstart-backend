import { describe, it, expect, beforeEach, jest } from '@jest/globals';
import { screen } from '@testing-library/react';
import { renderWithProviders, userEvent } from '@/__tests__/setup/test-utils';
import { toast } from 'sonner';
import { PreferencesTab } from '../PreferencesTab';
import ThemeToggle from '@/components/ui/ThemeToggle';

jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

describe('PreferencesTab persistence (#299)', () => {
  beforeEach(() => {
    localStorage.clear();
    jest.clearAllMocks();
  });

  it('persists toggles on Save, toasts, and a re-mount shows the saved values', async () => {
    const user = userEvent.setup();
    const first = renderWithProviders(<PreferencesTab />);
    const compact = screen.getByLabelText('Compact view mode');
    expect(compact).not.toBeChecked();
    expect(screen.getByRole('button', { name: /save changes/i })).toBeDisabled();

    await user.click(compact);
    await user.selectOptions(screen.getAllByRole('combobox')[1], 'America/Chicago');
    await user.click(screen.getByRole('button', { name: /save changes/i }));

    expect(toast.success).toHaveBeenCalledWith('Settings saved');
    expect(JSON.parse(localStorage.getItem('cj:settings:preferences') ?? '{}')).toEqual({
      timezone: 'America/Chicago', compactView: true, autoRefresh: true,
    });

    first.unmount();
    renderWithProviders(<PreferencesTab />);
    expect(screen.getByLabelText('Compact view mode')).toBeChecked();
    expect(screen.getAllByRole('combobox')[1]).toHaveValue('America/Chicago');
  });

  it('does not persist unsaved changes', async () => {
    const user = userEvent.setup();
    const first = renderWithProviders(<PreferencesTab />);
    await user.click(screen.getByLabelText('Compact view mode'));
    first.unmount();
    renderWithProviders(<PreferencesTab />);
    expect(screen.getByLabelText('Compact view mode')).not.toBeChecked();
  });

  it('ignores corrupt stored data', () => {
    localStorage.setItem('cj:settings:preferences', '{not json');
    renderWithProviders(<PreferencesTab />);
    expect(screen.getByLabelText('Auto-refresh data')).toBeChecked();
  });

  it('Reset restores defaults in the draft', async () => {
    const user = userEvent.setup();
    renderWithProviders(<PreferencesTab />);
    await user.click(screen.getByLabelText('Auto-refresh data'));
    await user.click(screen.getByRole('button', { name: /reset to defaults/i }));
    expect(screen.getByLabelText('Auto-refresh data')).toBeChecked();
  });

  it('theme select and header toggle share one source of truth', async () => {
    const user = userEvent.setup();
    renderWithProviders(<><ThemeToggle /><PreferencesTab /></>);
    await user.selectOptions(screen.getAllByRole('combobox')[0], 'dark');
    expect(localStorage.getItem('theme')).toBe('dark');
    await user.click(screen.getByLabelText('Light theme'));
    expect(screen.getAllByRole('combobox')[0]).toHaveValue('light');
    expect(localStorage.getItem('theme')).toBe('light');
  });
});
