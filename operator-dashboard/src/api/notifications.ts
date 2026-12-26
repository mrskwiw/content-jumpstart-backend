/**
 * Personal in-app notifications API client (NOTIFICATIONS).
 *
 * Types come from the generated OpenAPI schema; nothing is hand-duplicated here.
 */
import apiClient from './client';
import type { components } from '@/types/api-schema';

/** One alert as the bell and the notifications page show it. */
export type NotificationItem = components['schemas']['NotificationOut'];
/** A page of alerts, newest first; `next_cursor` is null on the last page. */
export type NotificationPage = components['schemas']['NotificationListOut'];
/** Every event type with the caller's effective email choice. */
export type NotificationPreferences = components['schemas']['PreferencesOut'];

/** React Query keys for the notifications domain. All start with `notifications`. */
export const NOTIFICATION_KEYS = {
  all: ['notifications'],
  list: (unreadOnly = false) => ['notifications', 'list', { unreadOnly }] as const,
  unread: ['notifications', 'unread'],
  prefs: ['notifications', 'prefs'],
} as const;

/** Options for {@link notificationsApi.list}. */
export interface ListNotificationsParams {
  /** Only unread alerts. */
  unreadOnly?: boolean;
  /** Page size (server caps at 100). */
  limit?: number;
  /** Opaque cursor from a previous page's `next_cursor`. */
  before?: string | null;
}

export const notificationsApi = {
  /**
   * One page of the caller's alerts, newest first.
   *
   * @param params - Optional filter, page size and cursor
   * @returns The page and the cursor for the next one
   */
  async list(params: ListNotificationsParams = {}): Promise<NotificationPage> {
    const { data } = await apiClient.get<NotificationPage>('/api/notifications', {
      params: {
        unread_only: params.unreadOnly || undefined,
        limit: params.limit,
        before: params.before ?? undefined,
      },
    });
    return data;
  },

  /**
   * How many unread alerts the caller has.
   *
   * @returns The unread count
   */
  async unreadCount(): Promise<number> {
    const { data } = await apiClient.get<components['schemas']['UnreadCountOut']>(
      '/api/notifications/unread-count'
    );
    return data.count;
  },

  /**
   * Marks one alert read (404 if it is not the caller's).
   *
   * @param id - The alert id
   */
  async markRead(id: string): Promise<void> {
    await apiClient.post(`/api/notifications/${encodeURIComponent(id)}/read`);
  },

  /** Marks every alert of the caller read. */
  async markAllRead(): Promise<void> {
    await apiClient.post('/api/notifications/read-all');
  },

  /**
   * The caller's per-event email preferences.
   *
   * @returns Every event type with its effective email choice
   */
  async getPreferences(): Promise<NotificationPreferences> {
    const { data } = await apiClient.get<NotificationPreferences>('/api/notifications/preferences');
    return data;
  },

  /**
   * Saves per-event email choices.
   *
   * @param prefs - Map of event_type to email on/off
   * @returns The effective preferences after saving
   */
  async putPreferences(prefs: Record<string, boolean>): Promise<NotificationPreferences> {
    const { data } = await apiClient.put<NotificationPreferences>('/api/notifications/preferences', prefs);
    return data;
  },
};
