/**
 * Queue deep link (NOTIFICATIONS ruling P9): `?post=<id>` scrolls to and highlights
 * that row; an unknown id leaves the plain list with no error and no toast.
 */
import { describe, it, expect, jest, beforeEach } from '@jest/globals';
import { render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { toast } from 'sonner';
import Queue from '../Queue';
import { distributionApi } from '@/api/distribution';
import { clientsApi } from '@/api/clients';

jest.mock('@/api/distribution', () => ({
  distributionApi: {
    listCredentials: jest.fn(),
    queue: jest.fn(),
    platformInfo: jest.fn(),
  },
}));
jest.mock('@/api/clients', () => ({ clientsApi: { list: jest.fn() } }));
jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn(), info: jest.fn() } }));

const dist = distributionApi as jest.Mocked<typeof distributionApi>;
const clients = clientsApi as jest.Mocked<typeof clientsApi>;

/** A queued post fixture. */
const post = (id: string) => ({
  id,
  platform: 'stub',
  content: `Content of ${id}`,
  status: 'pending',
  scheduled_for: '2026-12-30T10:00:00Z',
  retry_count: 0,
  is_active: true,
  will_disclose: true,
});

/** Render the queue at a URL. */
function renderAt(url: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[url]}>
        <Queue />
      </MemoryRouter>
    </QueryClientProvider>
  );
}

describe('Queue deep link', () => {
  const scrollIntoView = jest.fn();

  beforeEach(() => {
    jest.clearAllMocks();
    Element.prototype.scrollIntoView = scrollIntoView as unknown as typeof Element.prototype.scrollIntoView;
    dist.listCredentials.mockResolvedValue([]);
    dist.platformInfo.mockResolvedValue({ platforms: ['stub'], limits: { stub: 5000 } });
    dist.queue.mockResolvedValue([post('p1'), post('p2')] as never);
    clients.list.mockResolvedValue([] as never);
  });

  it('scrolls to and highlights the row named by ?post=', async () => {
    renderAt('/dashboard/distribution/queue?post=p1');
    const row = (await screen.findByText('Content of p1')).closest('li');
    expect(row).toHaveAttribute('data-highlighted', 'true');
    await waitFor(() => expect(scrollIntoView).toHaveBeenCalledTimes(1));
    expect(scrollIntoView.mock.contexts[0]).toBe(row);
    expect(screen.getByText('Content of p2').closest('li')).toHaveAttribute('data-highlighted', 'false');
  });

  it('shows the plain list for an unknown id: no highlight, no error, no toast', async () => {
    renderAt('/dashboard/distribution/queue?post=nope');
    await screen.findByText('Content of p1');
    expect(screen.getByText('Content of p2')).toBeInTheDocument();
    expect(document.querySelector('[data-highlighted="true"]')).toBeNull();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(scrollIntoView).not.toHaveBeenCalled();
    expect(toast.error).not.toHaveBeenCalled();
    expect(toast.info).not.toHaveBeenCalled();
  });

  it('highlights nothing without the parameter', async () => {
    renderAt('/dashboard/distribution/queue');
    await screen.findByText('Content of p1');
    expect(document.querySelector('[data-highlighted="true"]')).toBeNull();
    expect(scrollIntoView).not.toHaveBeenCalled();
  });
});
