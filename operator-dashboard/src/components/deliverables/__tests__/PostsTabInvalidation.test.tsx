/** Bug #304: saving a post in the Deliverables drawer must refresh every post list. */
import { it, expect } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { PostsTab } from '../tabs/PostsTab';
import * as postsApi from '@/api/posts';
import type { DeliverableDetails, Post } from '@/types/domain';

jest.mock('@/api/posts');

it('invalidates the shared posts list and deliverable details after a save', async () => {
  const post = {
    id: 'post-1',
    projectId: 'p1',
    runId: 'run-1',
    content: 'Old text',
    status: 'approved',
  } as unknown as Post;
  jest.mocked(postsApi.postsApi.get).mockResolvedValue(post);
  jest.mocked(postsApi.postsApi.update).mockResolvedValue(post);

  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const spy = jest.spyOn(qc, 'invalidateQueries');
  const deliverable = {
    id: 'd1',
    runId: 'run-1',
    posts: [{ id: 'post-1', content: 'Old text', templateName: 'T' }],
  } as unknown as DeliverableDetails;

  render(
    <QueryClientProvider client={qc}>
      <PostsTab deliverable={deliverable} />
    </QueryClientProvider>
  );
  fireEvent.click(await screen.findByRole('button', { name: /edit/i }));
  fireEvent.change(await screen.findByPlaceholderText('Enter post content...'), {
    target: { value: 'New text' },
  });
  fireEvent.click(screen.getByRole('button', { name: /Save Changes/i }));

  await waitFor(() => expect(postsApi.postsApi.update).toHaveBeenCalled());
  await waitFor(() => {
    const keys = spy.mock.calls.map((c) => JSON.stringify(c[0]?.queryKey));
    expect(keys).toContain(JSON.stringify(['posts']));
    expect(keys).toContain(JSON.stringify(['deliverable-details']));
  });
});
