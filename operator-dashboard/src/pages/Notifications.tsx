import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { toast } from 'sonner';
import { Button } from '@/components/ui/Button';
import { QueryErrorState } from '@/components/ui/QueryErrorState';
import {
  NOTIFICATION_KEYS,
  notificationsApi,
  type NotificationItem,
} from '@/api/notifications';
import { shouldRetryQuery } from '@/providers/queryClient';
import { formatDateTime } from '@/utils/preferences';
import { failureMessage } from '@/utils/mutationError';

/** Page size for the alert list. */
const PAGE_SIZE = 30;

/** The empty-state copy (spec §9, verbatim). */
const EMPTY_STATE_TEXT =
  "You're all caught up. Alerts about scheduled posts, finished jobs and credits will show up here.";

/**
 * The signed-in user's alerts, newest first, with "Load more" by cursor. Clicking a row
 * marks it read and opens its link; "Mark all as read" clears every unread alert.
 *
 * @returns The Notifications page
 */
export default function Notifications() {
  const qc = useQueryClient();
  const navigate = useNavigate();

  const list = useInfiniteQuery({
    queryKey: NOTIFICATION_KEYS.list(false),
    queryFn: ({ pageParam }) => notificationsApi.list({ limit: PAGE_SIZE, before: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    retry: shouldRetryQuery,
  });

  // The bell's own query (same key, so one shared cache entry): the server's unread
  // count also covers alerts on pages not loaded yet.
  const unread = useQuery({
    queryKey: NOTIFICATION_KEYS.unread,
    queryFn: () => notificationsApi.unreadCount(),
    retry: shouldRetryQuery,
  });

  const items: NotificationItem[] = list.data?.pages.flatMap((p) => p.items) ?? [];
  // Unread per the server count, or per the loaded rows while the count loads or failed
  // (either source alone can lag the other, so either one shows the button).
  const hasUnread =
    (unread.data ?? 0) > 0 || items.some((n) => n.read_at === null || n.read_at === undefined);

  /** Refreshes the list and the bell count. */
  const refresh = () => qc.invalidateQueries({ queryKey: NOTIFICATION_KEYS.all });

  const markRead = useMutation({
    mutationFn: (id: string) => notificationsApi.markRead(id),
    onSettled: () => void refresh(),
  });

  const markAll = useMutation({
    mutationFn: () => notificationsApi.markAllRead(),
    onSuccess: () => void refresh(),
    onError: (error: unknown) => toast.error(failureMessage("Couldn't mark alerts as read", error)),
  });

  /**
   * Opens an alert: marks it read when unread (a failure never blocks navigation),
   * then goes to its link.
   *
   * @param n - The clicked alert
   */
  const open = (n: NotificationItem) => {
    if (n.read_at === null || n.read_at === undefined) markRead.mutate(n.id);
    navigate(n.link);
  };

  return (
    <div className="p-6">
      <div className="flex items-center justify-between gap-4">
        <h1 className="text-2xl font-bold text-neutral-900 dark:text-neutral-100">Notifications</h1>
        {hasUnread && (
          <Button
            variant="outline"
            size="sm"
            onClick={() => markAll.mutate()}
            disabled={markAll.isPending}
          >
            Mark all as read
          </Button>
        )}
      </div>

      <div className="mt-6">
        {list.isLoading ? (
          <p className="text-sm text-neutral-500 dark:text-neutral-400">Loading…</p>
        ) : list.isError ? (
          <QueryErrorState
            title="Couldn't load your notifications"
            error={list.error}
            onRetry={() => void list.refetch()}
            retrying={list.isFetching}
          />
        ) : items.length === 0 ? (
          <div className="rounded-lg border border-neutral-200 bg-white p-12 text-center dark:border-neutral-700 dark:bg-neutral-900">
            <p className="mx-auto max-w-md text-sm text-neutral-600 dark:text-neutral-400">
              {EMPTY_STATE_TEXT}
            </p>
          </div>
        ) : (
          <>
            <ul className="divide-y divide-neutral-200 overflow-hidden rounded-lg border border-neutral-200 bg-white dark:divide-neutral-800 dark:border-neutral-700 dark:bg-neutral-900">
              {items.map((n) => {
                const unread = n.read_at === null || n.read_at === undefined;
                return (
                  <li
                    key={n.id}
                    data-unread={unread ? 'true' : 'false'}
                    className={unread ? 'bg-primary-50/60 dark:bg-primary-900/20' : undefined}
                  >
                    <button
                      type="button"
                      onClick={() => open(n)}
                      className="flex w-full items-start gap-3 px-4 py-3 text-left hover:bg-neutral-50 dark:hover:bg-neutral-800"
                    >
                      <span
                        aria-hidden="true"
                        className={`mt-1.5 h-2 w-2 flex-none rounded-full ${
                          unread ? 'bg-primary-600' : 'bg-transparent'
                        }`}
                      />
                      <span className="min-w-0 flex-1">
                        <span
                          className={`block text-sm text-neutral-900 dark:text-neutral-100 ${
                            unread ? 'font-semibold' : 'font-medium'
                          }`}
                        >
                          {n.title}
                          {unread && <span className="sr-only"> (Unread)</span>}
                        </span>
                        {n.body && (
                          <span className="mt-0.5 block text-sm text-neutral-600 dark:text-neutral-400">
                            {n.body}
                          </span>
                        )}
                        <span className="mt-1 block text-xs text-neutral-500 dark:text-neutral-500">
                          {formatDateTime(n.created_at)}
                        </span>
                      </span>
                    </button>
                  </li>
                );
              })}
            </ul>
            {list.hasNextPage && (
              <div className="mt-4 flex justify-center">
                <Button
                  variant="outline"
                  onClick={() => void list.fetchNextPage()}
                  loading={list.isFetchingNextPage}
                >
                  Load more
                </Button>
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}
