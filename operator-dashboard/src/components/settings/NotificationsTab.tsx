import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import { NOTIFICATION_KEYS, notificationsApi } from '@/api/notifications';
import { SettingsActions } from './SettingsActions';

/** Note shown above the switches; every alert is always in the app. */
export const NOTIFICATIONS_NOTE = 'Every alert appears in the app. Choose which ones also come by email.';

/**
 * Settings -> Notifications. One "Email me" switch per event type, loaded from and
 * saved to the server (`/api/notifications/preferences`). Save sends only the
 * switches that differ from the saved values; Discard changes drops the unsaved edits (back to the saved values).
 */
export function NotificationsTab() {
  const queryClient = useQueryClient();
  const { data, isLoading, isError } = useQuery({
    queryKey: NOTIFICATION_KEYS.prefs,
    queryFn: () => notificationsApi.getPreferences(),
  });
  /** Unsaved edits, event_type -> chosen value. */
  const [draft, setDraft] = useState<Record<string, boolean>>({});

  const events = data?.events ?? [];
  const saved = new Map(events.map(e => [e.event_type, e.email_enabled]));
  const changed: Record<string, boolean> = {};
  for (const [key, value] of Object.entries(draft)) {
    if (saved.get(key) !== value) changed[key] = value;
  }
  const isDirty = Object.keys(changed).length > 0;

  const saveMutation = useMutation({
    mutationFn: (prefs: Record<string, boolean>) => notificationsApi.putPreferences(prefs),
    onSuccess: async result => {
      // A focus refetch that started before the PUT must not overwrite the saved result.
      await queryClient.cancelQueries({ queryKey: NOTIFICATION_KEYS.prefs });
      queryClient.setQueryData(NOTIFICATION_KEYS.prefs, result);
      setDraft({});
      toast.success('Settings saved');
    },
    onError: () => toast.error('Could not save your notification settings. Please try again.'),
  });

  return (
    <div className="space-y-4">
      <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6">
        <h2 className="text-lg font-semibold text-neutral-900 dark:text-neutral-100 mb-1">Notifications</h2>
        <p className="mb-4 text-sm text-neutral-600 dark:text-neutral-400">{NOTIFICATIONS_NOTE}</p>
        {isLoading && <p className="text-sm text-neutral-500">Loading…</p>}
        {isError && <p role="alert" className="text-sm text-red-600">Could not load your notification settings.</p>}
        <div className="space-y-4">
          {events.map(ev => {
            const label = `Email me: ${ev.label}`;
            return (
              <div key={ev.event_type} className="flex items-center justify-between">
                <span className="text-sm text-neutral-700 dark:text-neutral-300">{ev.label}</span>
                <label className="relative inline-flex cursor-pointer items-center">
                  <input
                    type="checkbox"
                    aria-label={label}
                    checked={draft[ev.event_type] ?? ev.email_enabled}
                    onChange={e => setDraft(d => ({ ...d, [ev.event_type]: e.target.checked }))}
                    className="peer sr-only"
                  />
                  <div className="peer h-6 w-11 rounded-full bg-neutral-200 dark:bg-neutral-700 after:absolute after:left-[2px] after:top-[2px] after:h-5 after:w-5 after:rounded-full after:border after:border-gray-300 dark:border-neutral-600 after:bg-white dark:after:bg-neutral-300 after:transition-all after:content-[''] peer-checked:bg-primary-600 dark:peer-checked:bg-primary-500 peer-checked:after:translate-x-full peer-checked:after:border-white"></div>
                </label>
              </div>
            );
          })}
        </div>
      </div>

      <SettingsActions
        onSave={() => saveMutation.mutate(changed)}
        onReset={() => setDraft({})}
        resetLabel="Discard changes"
        isDirty={isDirty && !saveMutation.isPending}
      />
    </div>
  );
}
