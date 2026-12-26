import { Save } from 'lucide-react';

interface SettingsActionsProps {
  /** Persists the tab's draft values. */
  onSave: () => void;
  /** Restores the tab's draft to its defaults. */
  onReset: () => void;
  /** Disables Save when nothing changed. */
  isDirty?: boolean;
  /** Label of the reset button (default "Reset to Defaults"). */
  resetLabel?: string;
}

/**
 * Save / Reset footer for a Settings tab that has something to persist.
 * Render it inside the tab itself; tabs with nothing to save omit it.
 */
export function SettingsActions({ onSave, onReset, isDirty = true, resetLabel = 'Reset to Defaults' }: SettingsActionsProps) {
  return (
    <div className="flex justify-end gap-3">
      <button type="button" onClick={onReset} className="rounded-lg border border-neutral-300 dark:border-neutral-700 bg-white dark:bg-neutral-800 px-4 py-2 text-sm font-medium text-neutral-700 dark:text-neutral-300 hover:bg-neutral-50 dark:hover:bg-neutral-700">{resetLabel}</button>
      <button type="button" onClick={onSave} disabled={!isDirty} className="inline-flex items-center gap-2 rounded-lg bg-primary-600 dark:bg-primary-500 px-4 py-2 text-sm font-medium text-white shadow-sm hover:bg-primary-700 dark:hover:bg-primary-600 disabled:cursor-not-allowed disabled:opacity-50">
        <Save className="h-4 w-4" />Save Changes
      </button>
    </div>
  );
}
