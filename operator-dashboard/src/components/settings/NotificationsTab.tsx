import { usePersistedSettings } from '@/hooks/usePersistedSettings';
import { SettingsActions } from './SettingsActions';
import { BROWSER_ONLY_NOTE } from './browserOnlyNote';

/** Settings section name the notification preferences are saved under. */
const NOTIFICATIONS_SECTION = 'notifications';

const EMAIL_PREFS = [
  { id: 'deliverable_ready', label: 'Deliverable ready for client' },
  { id: 'new_project', label: 'New project assigned' },
  { id: 'client_feedback', label: 'Client feedback received' },
  { id: 'deadline_approaching', label: 'Deadline approaching (24h)' },
] as const;

const IN_APP_PREFS = [
  { id: 'desktop_notifications', label: 'Desktop notifications' },
  { id: 'sound_alerts', label: 'Sound alerts' },
  { id: 'daily_summary', label: 'Daily activity summary (9:00 AM)' },
] as const;

/** Defaults for every notification preference (also defines each key's type). */
const NOTIFICATION_DEFAULTS = {
  deliverable_ready: true,
  new_project: true,
  client_feedback: false,
  deadline_approaching: true,
  desktop_notifications: false,
  sound_alerts: false,
  daily_summary: true,
};

type NotificationKey = keyof typeof NOTIFICATION_DEFAULTS;

/**
 * Settings -> Notifications. Toggles are drafted and persisted with Save Changes
 * (same mechanism as Preferences; there is no backend notification-preferences
 * endpoint), so they no longer revert on reload (Bug #317).
 */
export function NotificationsTab() {
  const { values, setValue, isDirty, save, reset } = usePersistedSettings(
    NOTIFICATIONS_SECTION,
    NOTIFICATION_DEFAULTS,
  );
  const row = (n: { id: NotificationKey; label: string }) => (
    <div key={n.id} className="flex items-center justify-between">
      <span className="text-sm text-neutral-700 dark:text-neutral-300">{n.label}</span>
      <label className="relative inline-flex cursor-pointer items-center">
        <input type="checkbox" aria-label={n.label} checked={values[n.id]} onChange={e => setValue(n.id as NotificationKey, e.target.checked)} className="peer sr-only" />
        <div className="peer h-6 w-11 rounded-full bg-neutral-200 dark:bg-neutral-700 after:absolute after:left-[2px] after:top-[2px] after:h-5 after:w-5 after:rounded-full after:border after:border-gray-300 dark:border-neutral-600 after:bg-white dark:after:bg-neutral-300 after:transition-all after:content-[''] peer-checked:bg-primary-600 dark:peer-checked:bg-primary-500 peer-checked:after:translate-x-full peer-checked:after:border-white"></div>
      </label>
    </div>
  );

  return (
    <div className="space-y-4">
      <p role="note" className="rounded-lg border border-amber-200 dark:border-amber-700 bg-amber-50 dark:bg-amber-900/20 p-3 text-sm text-amber-900 dark:text-amber-100">
        {BROWSER_ONLY_NOTE}
      </p>
      <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6">
        <h2 className="text-lg font-semibold text-neutral-900 dark:text-neutral-100 mb-4">Email Notifications</h2>
        <div className="space-y-4">{EMAIL_PREFS.map(row)}</div>
      </div>

      <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6">
        <h2 className="text-lg font-semibold text-neutral-900 dark:text-neutral-100 mb-4">In-App Notifications</h2>
        <div className="space-y-4">{IN_APP_PREFS.map(row)}</div>
      </div>

      <SettingsActions onSave={save} onReset={reset} isDirty={isDirty} />
    </div>
  );
}
