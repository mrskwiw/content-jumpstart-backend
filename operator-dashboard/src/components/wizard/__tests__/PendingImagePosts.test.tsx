import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { PendingImagePosts } from '@/components/wizard/PendingImagePosts';
import { mediaApi } from '@/api/media';
import { clearImagePostsRequest, imagePostsRequest, pendingImagePostsRequests } from '@/utils/imagePostsRequest';

jest.mock('@/api/media', () => ({ mediaApi: { createImagePosts: jest.fn() } }));
const create = mediaApi.createImagePosts as jest.Mock;

const input = { projectId: 'p1', count: 2, captions: false, topics: [] };

beforeEach(() => {
  for (const r of pendingImagePostsRequests('p1')) clearImagePostsRequest(r.input);
  localStorage.clear();
  jest.clearAllMocks();
});

describe('PendingImagePosts (Codex review of cbf2fe8)', () => {
  it('renders nothing without an unfinished request', () => {
    const { container } = render(<PendingImagePosts projectId="p1" onDone={jest.fn()} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('finishes an unfinished request with its original key, then clears it', async () => {
    const { key } = imagePostsRequest(input);
    create.mockResolvedValue({ run: { id: 'r' }, post_ids: ['a', 'b'], replayed: true });
    const onDone = jest.fn();
    render(<PendingImagePosts projectId="p1" onDone={onDone} />);
    expect(screen.getByText(/2 image posts may not have been created/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /finish image posts/i }));
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(create).toHaveBeenCalledWith(input, key);
    expect(pendingImagePostsRequests('p1')).toEqual([]);
    expect(screen.queryByRole('button', { name: /finish image posts/i })).not.toBeInTheDocument();
  });

  it('shows the error and keeps the request on failure', async () => {
    imagePostsRequest(input);
    create.mockRejectedValue({ response: { status: 402, data: { detail: 'Insufficient credits' } } });
    render(<PendingImagePosts projectId="p1" onDone={jest.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: /finish image posts/i }));
    expect(await screen.findByText(/insufficient credits/i)).toBeInTheDocument();
    expect(pendingImagePostsRequests('p1')).toHaveLength(1);
  });

  it('can be dismissed, forgetting the request', () => {
    imagePostsRequest(input);
    render(<PendingImagePosts projectId="p1" onDone={jest.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: /dismiss/i }));
    expect(pendingImagePostsRequests('p1')).toEqual([]);
    expect(screen.queryByText(/may not have been created/i)).not.toBeInTheDocument();
  });
});

describe('PendingImagePosts with two unfinished requests', () => {
  it('finishes them one at a time', async () => {
    imagePostsRequest(input);
    imagePostsRequest({ ...input, count: 5 });
    create.mockResolvedValue({ run: { id: 'r' }, post_ids: [], replayed: true });
    render(<PendingImagePosts projectId="p1" onDone={jest.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: /finish image posts/i }));
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
    expect(await screen.findByRole('button', { name: /finish image posts/i })).toBeInTheDocument();
    expect(pendingImagePostsRequests('p1')).toHaveLength(1);
  });
});
