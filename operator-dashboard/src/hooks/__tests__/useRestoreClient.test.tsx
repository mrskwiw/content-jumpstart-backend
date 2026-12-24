import { describe, it, expect, beforeEach } from '@jest/globals';
import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { toast } from 'sonner';
import { useRestoreClient } from '../useRestoreClient';
import { clientsApi } from '@/api/clients';

jest.mock('@/api/clients');
jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

function setup() {
  const queryClient = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  const invalidate = jest.spyOn(queryClient, 'invalidateQueries');
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
  return { invalidate, ...renderHook(() => useRestoreClient(), { wrapper }) };
}

describe('useRestoreClient', () => {
  beforeEach(() => jest.clearAllMocks());

  it('200: restores, toasts and invalidates the five related caches', async () => {
    (clientsApi.unarchive as jest.Mock).mockResolvedValue({
      scheduledPostsRequeued: 0,
      scheduledPostsNotRequeued: 0,
    });
    const { result, invalidate } = setup();
    await act(async () => { await result.current.mutateAsync('c1'); });
    expect(clientsApi.unarchive).toHaveBeenCalledWith('c1');
    expect(toast.success).toHaveBeenCalledWith('Client restored');
    const keys = invalidate.mock.calls.map((c) => (c[0] as { queryKey: string[] }).queryKey[0]);
    expect(keys).toEqual([
      'clients',
      'projects',
      'posts',
      'deliverables',
      'research-results',
      'queue',
      'distribution',
    ]);
  });

  it('says how many scheduled posts came back and how many stay cancelled', async () => {
    (clientsApi.unarchive as jest.Mock).mockResolvedValue({
      scheduledPostsRequeued: 3,
      scheduledPostsNotRequeued: 2,
    });
    const { result } = setup();
    await act(async () => { await result.current.mutateAsync('c1'); });
    expect(toast.success).toHaveBeenCalledWith(
      'Client restored. 3 scheduled post(s) are queued again. ' +
        '2 scheduled post(s) passed their time while archived and stay cancelled.',
    );
  });

  it.each([
    [403, "You don't have permission to restore this client."],
    [409, 'This client can no longer be restored: its recovery window has passed.'],
    [500, 'Failed to restore client'],
  ])('%s maps to the right toast', async (status, message) => {
    (clientsApi.unarchive as jest.Mock).mockRejectedValue({ response: { status } });
    const { result } = setup();
    act(() => { result.current.mutate('c1'); });
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(message));
    expect(toast.success).not.toHaveBeenCalled();
  });

  it('non-HTTP errors fall back to the generic toast', async () => {
    (clientsApi.unarchive as jest.Mock).mockRejectedValue(new Error('boom'));
    const { result } = setup();
    act(() => { result.current.mutate('c1'); });
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Failed to restore client'));
  });
});
