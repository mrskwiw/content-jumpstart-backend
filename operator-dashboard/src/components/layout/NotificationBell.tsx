import { useQuery } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { Bell } from 'lucide-react';
import { NOTIFICATION_KEYS, notificationsApi } from '@/api/notifications';
import { shouldRetryQuery } from '@/providers/queryClient';

/** Poll interval for the unread count, in ms (spec §9). */
const POLL_MS = 60000;
/** The largest count shown as a number; anything above reads `99+`. */
const MAX_SHOWN = 99;

/**
 * Header bell showing the signed-in user's unread alert count (`99+` above 99).
 *
 * Polls every 60 s while the tab is visible (never in the background), refetches on
 * window focus, and opens the Notifications page on click.
 *
 * @returns The bell button
 */
export default function NotificationBell() {
  const navigate = useNavigate();
  const { data } = useQuery({
    queryKey: NOTIFICATION_KEYS.unread,
    queryFn: () => notificationsApi.unreadCount(),
    refetchInterval: POLL_MS,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: true,
    retry: shouldRetryQuery,
  });

  const count = data ?? 0;
  const label =
    count === 0 ? 'Notifications' : `${count} unread notification${count === 1 ? '' : 's'}`;

  return (
    <button
      type="button"
      aria-label={label}
      title={label}
      onClick={() => navigate('/dashboard/notifications')}
      className="relative inline-flex items-center rounded-md border border-neutral-200 bg-neutral-50 p-2 text-neutral-700 hover:bg-neutral-100 dark:border-neutral-700 dark:bg-neutral-800 dark:text-neutral-200 dark:hover:bg-neutral-700"
    >
      <Bell className="h-4 w-4" aria-hidden="true" />
      {count > 0 && (
        <span
          aria-hidden="true"
          className="absolute -right-1.5 -top-1.5 min-w-[1.125rem] rounded-full bg-red-600 px-1 text-center text-[10px] font-semibold leading-[1.125rem] text-white"
        >
          {count > MAX_SHOWN ? `${MAX_SHOWN}+` : count}
        </span>
      )}
    </button>
  );
}
