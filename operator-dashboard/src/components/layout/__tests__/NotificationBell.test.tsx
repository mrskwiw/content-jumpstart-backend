import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import '@testing-library/jest-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import NotificationBell from '@/components/layout/NotificationBell';
import { notificationsApi } from '@/api/notifications';

jest.mock('@/api/notifications', () => ({
  NOTIFICATION_KEYS: {
    all: ['notifications'],
    unread: ['notifications', 'unread'],
  },
  notificationsApi: { unreadCount: jest.fn() },
}));

const unreadCount = notificationsApi.unreadCount as jest.Mock;

/** Render the bell with a route probe and return the QueryClient. */
function renderBell() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const utils = render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/dashboard']}>
        <NotificationBell />
        <Routes>
          <Route path="/dashboard/notifications" element={<p>notifications page</p>} />
          <Route path="*" element={null} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>
  );
  return { client, ...utils };
}

describe('NotificationBell', () => {
  beforeEach(() => unreadCount.mockReset());

  it('shows the unread count', async () => {
    unreadCount.mockResolvedValue(3);
    renderBell();
    const bell = await screen.findByRole('button', { name: '3 unread notifications' });
    expect(bell).toHaveTextContent('3');
  });

  it('shows 99+ above 99', async () => {
    unreadCount.mockResolvedValue(100);
    renderBell();
    const bell = await screen.findByRole('button', { name: '100 unread notifications' });
    expect(bell).toHaveTextContent('99+');
  });

  it('shows exactly 99 at 99', async () => {
    unreadCount.mockResolvedValue(99);
    renderBell();
    expect(await screen.findByRole('button', { name: '99 unread notifications' })).toHaveTextContent(/^99$/);
  });

  it('has no badge and a plain name at zero', async () => {
    unreadCount.mockResolvedValue(0);
    renderBell();
    const bell = await screen.findByRole('button', { name: 'Notifications' });
    await waitFor(() => expect(unreadCount).toHaveBeenCalled());
    expect(bell).not.toHaveTextContent(/\d/);
  });

  it('polls every 60s and not in the background', async () => {
    unreadCount.mockResolvedValue(1);
    const { client } = renderBell();
    await screen.findByRole('button', { name: '1 unread notification' });
    const query = client.getQueryCache().find({ queryKey: ['notifications', 'unread'] });
    const options = query?.observers[0]?.options;
    expect(options?.refetchInterval).toBe(60000);
    expect(options?.refetchIntervalInBackground).toBe(false);
  });

  it('navigates to the notifications page on click', async () => {
    unreadCount.mockResolvedValue(2);
    renderBell();
    fireEvent.click(await screen.findByRole('button', { name: '2 unread notifications' }));
    expect(await screen.findByText('notifications page')).toBeInTheDocument();
  });
});
