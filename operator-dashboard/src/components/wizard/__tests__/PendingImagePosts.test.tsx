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
    expect(create).toHaveBeenCalledWith(input, key, false);
    expect(pendingImagePostsRequests('p1')).toEqual([]);
    expect(screen.queryByRole('button', { name: /finish image posts/i })).not.toBeInTheDocument();
  });

  it('sends allow_duplicate for a stored create-again request (reload mid-flow)', async () => {
    const { key } = imagePostsRequest(input, true);
    create.mockResolvedValue({ run: { id: 'r' }, post_ids: ['a', 'b'], replayed: false });
    const onDone = jest.fn();
    render(<PendingImagePosts projectId="p1" onDone={onDone} />);
    fireEvent.click(screen.getByRole('button', { name: /finish image posts/i }));
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(create).toHaveBeenCalledWith(input, key, true);
  });

  it('treats an old stored record without the field as not create-again', async () => {
    localStorage.setItem('wizard_image_posts_v2:p1:oldkey12345', JSON.stringify({ input, key: 'oldkey12345' }));
    create.mockResolvedValue({ run: { id: 'r' }, post_ids: ['a', 'b'], replayed: true });
    const onDone = jest.fn();
    render(<PendingImagePosts projectId="p1" onDone={onDone} />);
    fireEvent.click(screen.getByRole('button', { name: /finish image posts/i }));
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(create).toHaveBeenCalledWith(input, 'oldkey12345', false);
  });

  it('shows the error and keeps the request on failure', async () => {
    imagePostsRequest(input);
    create.mockRejectedValue({ response: { status: 402, data: { detail: 'Insufficient credits' } } });
    render(<PendingImagePosts projectId="p1" onDone={jest.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: /finish image posts/i }));
    expect(await screen.findByText(/insufficient credits/i)).toBeInTheDocument();
    expect(pendingImagePostsRequests('p1')).toHaveLength(1);
  });

  it('treats a duplicate 409 as already made: clears the request and says so (final review)', async () => {
    imagePostsRequest(input);
    create.mockRejectedValue({
      response: { status: 409, data: { detail: 'An identical batch was just created', duplicate_of: 'run-9' } },
    });
    render(<PendingImagePosts projectId="p1" onDone={jest.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: /finish image posts/i }));
    expect(await screen.findByText('Another request already made these image posts, or is making them now.')).toBeInTheDocument();
    expect(pendingImagePostsRequests('p1')).toEqual([]);
    expect(screen.queryByRole('button', { name: /finish image posts/i })).not.toBeInTheDocument();
    expect(screen.queryByText(/identical batch/i)).not.toBeInTheDocument();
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

describe('PendingImagePosts notice scoping (BUGS #294)', () => {
  it("keeps the 'already made' notice out of the next request's banner", async () => {
    imagePostsRequest(input);
    imagePostsRequest({ ...input, count: 5 });
    create.mockRejectedValueOnce({
      response: { status: 409, data: { detail: 'dup', duplicate_of: 'run-9' } },
    });
    render(<PendingImagePosts projectId="p1" onDone={jest.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: /finish image posts/i }));
    const notice = await screen.findByText('Another request already made these image posts, or is making them now.');
    // The next request's banner is still offered, and the notice is not part of it.
    const banner = screen.getByText(/may not have been created/i).closest('[role="status"]');
    expect(banner).not.toBeNull();
    expect(banner).not.toContainElement(notice);
  });

  it("drops the notice once the user acts on the next request", async () => {
    imagePostsRequest(input);
    imagePostsRequest({ ...input, count: 5 });
    create
      .mockRejectedValueOnce({ response: { status: 409, data: { detail: 'dup', duplicate_of: 'run-9' } } })
      .mockResolvedValueOnce({ run: { id: 'r' }, post_ids: [], replayed: true });
    render(<PendingImagePosts projectId="p1" onDone={jest.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: /finish image posts/i }));
    await screen.findByText(/already made these image posts/i);
    fireEvent.click(screen.getByRole('button', { name: /finish image posts/i }));
    await waitFor(() => expect(screen.queryByText(/already made these image posts/i)).not.toBeInTheDocument());
  });
});
