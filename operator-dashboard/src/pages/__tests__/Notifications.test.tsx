/**
 * Notifications page (NOTIFICATIONS spec §9): newest first, "Load more" by cursor,
 * unread rows marked, click marks read and navigates, "Mark all as read", empty state.
 */
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import '@testing-library/jest-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import Notifications from '../Notifications';
import { notificationsApi, type NotificationItem } from '@/api/notifications';

jest.mock('@/api/notifications', () => ({
  NOTIFICATION_KEYS: {
    all: ['notifications'],
    list: (unreadOnly = false) => ['notifications', 'list', { unreadOnly }],
    unread: ['notifications', 'unread'],
    prefs: ['notifications', 'prefs'],
  },
  notificationsApi: {
    list: jest.fn(),
    markRead: jest.fn(),
    markAllRead: jest.fn(),
    unreadCount: jest.fn(),
  },
}));

const api = notificationsApi as jest.Mocked<typeof notificationsApi>;

/** Build an alert fixture. */
const item = (id: string, over: Partial<NotificationItem> = {}): NotificationItem => ({
  id,
  event_type: 'publish_failed',
  title: `Title ${id}`,
  body: `Body ${id}`,
  link: `/dashboard/distribution/queue?post=${id}`,
  read_at: null,
  created_at: '2026-12-25T10:00:00Z',
  ...over,
});

/** Render the page with a destination route and return the client. */
function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/dashboard/notifications']}>
        <Routes>
          <Route path="/dashboard/notifications" element={<Notifications />} />
          <Route path="/dashboard/distribution/queue" element={<p>queue destination</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>
  );
  return client;
}

describe('Notifications page', () => {
  beforeEach(() => {
    api.list.mockReset();
    api.markRead.mockReset().mockResolvedValue(undefined);
    api.markAllRead.mockReset().mockResolvedValue(undefined);
    api.unreadCount.mockReset().mockResolvedValue(0);
  });

  it('lists alerts in the order the server returns them (newest first) and marks unread rows', async () => {
    api.list.mockResolvedValue({
      items: [item('n2'), item('n1', { read_at: '2026-12-25T11:00:00Z' })],
      next_cursor: null,
    });
    renderPage();
    const rows = await screen.findAllByRole('listitem');
    expect(rows[0]).toHaveTextContent('Title n2');
    expect(rows[1]).toHaveTextContent('Title n1');
    expect(rows[0]).toHaveAttribute('data-unread', 'true');
    expect(rows[1]).toHaveAttribute('data-unread', 'false');
    expect(rows[0]).toHaveTextContent('Unread');
    expect(rows[1]).not.toHaveTextContent('Unread');
    expect(screen.queryByRole('button', { name: 'Load more' })).not.toBeInTheDocument();
  });

  it('"Load more" fetches the next page with next_cursor and appends it', async () => {
    api.list
      .mockResolvedValueOnce({ items: [item('n2')], next_cursor: 'CUR1' })
      .mockResolvedValueOnce({ items: [item('n1')], next_cursor: null });
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: 'Load more' }));
    await screen.findByText('Title n1');
    expect(api.list).toHaveBeenLastCalledWith(expect.objectContaining({ before: 'CUR1' }));
    expect(screen.getAllByRole('listitem')).toHaveLength(2);
    expect(screen.queryByRole('button', { name: 'Load more' })).not.toBeInTheDocument();
  });

  it('clicking a row marks it read and navigates to its link', async () => {
    api.list.mockResolvedValue({ items: [item('p9')], next_cursor: null });
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: /Title p9/ }));
    await waitFor(() => expect(api.markRead).toHaveBeenCalledWith('p9'));
    expect(await screen.findByText('queue destination')).toBeInTheDocument();
  });

  it('does not call markRead for an already-read row but still navigates', async () => {
    api.list.mockResolvedValue({
      items: [item('p8', { read_at: '2026-12-25T11:00:00Z' })],
      next_cursor: null,
    });
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: /Title p8/ }));
    expect(await screen.findByText('queue destination')).toBeInTheDocument();
    expect(api.markRead).not.toHaveBeenCalled();
  });

  it('still navigates when markRead fails', async () => {
    api.list.mockResolvedValue({ items: [item('p7')], next_cursor: null });
    api.markRead.mockRejectedValue(new Error('boom'));
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: /Title p7/ }));
    expect(await screen.findByText('queue destination')).toBeInTheDocument();
  });

  it('"Mark all as read" calls the endpoint and refetches', async () => {
    api.list.mockResolvedValue({ items: [item('n1')], next_cursor: null });
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: 'Mark all as read' }));
    await waitFor(() => expect(api.markAllRead).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(api.list.mock.calls.length).toBeGreaterThanOrEqual(2));
  });

  it('shows "Mark all as read" when the unread count has alerts the loaded page lacks', async () => {
    // The first page is all read, but older unread alerts exist (the bell shows 3).
    api.list.mockResolvedValue({
      items: [item('n9', { read_at: '2026-12-25T11:00:00Z' })],
      next_cursor: 'CUR9',
    });
    api.unreadCount.mockResolvedValue(3);
    renderPage();
    expect(await screen.findByRole('button', { name: 'Mark all as read' })).toBeInTheDocument();
  });

  it('hides "Mark all as read" when the count is 0 and the loaded page is all read', async () => {
    api.list.mockResolvedValue({
      items: [item('n8', { read_at: '2026-12-25T11:00:00Z' })],
      next_cursor: null,
    });
    renderPage();
    await screen.findByText('Title n8');
    await waitFor(() => expect(api.unreadCount).toHaveBeenCalled());
    expect(screen.queryByRole('button', { name: 'Mark all as read' })).not.toBeInTheDocument();
  });

  it('shows the exact empty state', async () => {
    api.list.mockResolvedValue({ items: [], next_cursor: null });
    renderPage();
    expect(
      await screen.findByText(
        "You're all caught up. Alerts about scheduled posts, finished jobs and credits will show up here."
      )
    ).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Mark all as read' })).not.toBeInTheDocument();
  });

  it('shows an error with retry when the list fails', async () => {
    // A 4xx is never retried (shouldRetryQuery), so the error state shows at once.
    api.list.mockRejectedValue({ isAxiosError: true, response: { status: 403, data: {} } });
    renderPage();
    expect(await screen.findByRole('alert')).toBeInTheDocument();
  });
});
