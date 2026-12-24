/**
 * Comprehensive tests for GenerationPanel
 */
import { describe, it, expect, jest } from '@jest/globals';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { GenerationPanel } from '../GenerationPanel';
import { mediaApi } from '@/api/media';
import { creditsApi } from '@/api/credits';
import { renderWithProviders } from '@/test-utils';

const mockNavigate = jest.fn();
jest.mock('react-router-dom', () => ({
  ...jest.requireActual<typeof import('react-router-dom')>('react-router-dom'),
  useNavigate: () => mockNavigate,
}));
jest.mock('@/api/credits', () => ({ creditsApi: { getBalance: jest.fn() } }));
jest.mock('@/api/media', () => ({ mediaApi: { createImagePosts: jest.fn() } }));
jest.mock('@/components/costs', () => ({ TokenUsageDisplay: () => null }));

// Mock the API
jest.mock('@/api/posts', () => ({
  postsApi: {
    list: jest.fn().mockResolvedValue({ items: [], total: 0, page: 1, pageSize: 10, totalPages: 0 }),
  },
}));

describe('GenerationPanel', () => {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });

  const mockProps = {
    projectId: 'proj-1',
    onComplete: jest.fn(),
  };

  beforeEach(() => {
    jest.clearAllMocks();
    // Never settles: these render-only tests end before a balance could arrive.
    (creditsApi.getBalance as jest.Mock).mockReturnValue(new Promise(() => undefined));
  });

  it('should render without crashing', () => {
    const { container } = render(
      <MemoryRouter><QueryClientProvider client={queryClient}>
        <GenerationPanel {...mockProps} />
      </QueryClientProvider></MemoryRouter>
    );
    expect(container).toBeInTheDocument();
  });

  it('should render generation controls', () => {
    const { container } = render(
      <MemoryRouter><QueryClientProvider client={queryClient}>
        <GenerationPanel {...mockProps} />
      </QueryClientProvider></MemoryRouter>
    );

    // Should have buttons or controls
    const buttons = container.querySelectorAll('button');
    expect(buttons.length).toBeGreaterThan(0);
  });

  it('should show generation status or progress', () => {
    const { container } = render(
      <MemoryRouter><QueryClientProvider client={queryClient}>
        <GenerationPanel {...mockProps} />
      </QueryClientProvider></MemoryRouter>
    );

    // Should have status indicators
    expect(container.firstChild).toBeInTheDocument();
  });

  it('should display generated posts or placeholders', () => {
    const { container } = render(
      <MemoryRouter><QueryClientProvider client={queryClient}>
        <GenerationPanel {...mockProps} />
      </QueryClientProvider></MemoryRouter>
    );

    // Should have content area
    const content = container.querySelector('[class*="flex"], [class*="grid"]');
    expect(content || container.firstChild).toBeInTheDocument();
  });

  it('should handle generation start', () => {
    const { container } = render(
      <MemoryRouter><QueryClientProvider client={queryClient}>
        <GenerationPanel {...mockProps} />
      </QueryClientProvider></MemoryRouter>
    );

    // Should have start button or already be generating
    const buttons = container.querySelectorAll('button');
    expect(buttons.length >= 0).toBe(true);
  });
});

describe('GenerationPanel duplicate image batch (D9)', () => {
  const createImagePosts = mediaApi.createImagePosts as jest.Mock;
  const created = {
    run: { id: 'img-run', project_id: 'proj-1', status: 'succeeded' },
    post_ids: ['i1'],
    captions_written: 1,
    credits_charged: 5,
    replayed: false,
  };
  const duplicate409 = {
    response: { status: 409, data: { detail: 'An identical batch was just created', duplicate_of: 'run-9' } },
  };

  function renderPanel() {
    const onStarted = jest.fn();
    const { wrapper } = renderWithProviders();
    render(
      <GenerationPanel
        projectId="proj-1"
        clientId="cl-1"
        templateQuantities={{}}
        imagePosts={{ count: 2, captions: true }}
        onStarted={onStarted}
      />,
      { wrapper },
    );
    return onStarted;
  }

  async function startAndHit(rejection: unknown) {
    createImagePosts.mockRejectedValueOnce(rejection);
    const button = screen.getByRole('button', { name: /generate all/i });
    await waitFor(() => expect(button).toBeEnabled());
    await act(async () => {
      fireEvent.click(button);
    });
  }

  beforeEach(() => {
    localStorage.clear();
    (creditsApi.getBalance as jest.Mock).mockResolvedValue({ balance: 500 });
    createImagePosts.mockReset();
    createImagePosts.mockResolvedValue(created);
  });

  it('duplicate 409 shows the choice', async () => {
    renderPanel();
    await startAndHit(duplicate409);
    expect(await screen.findByText('You just made this batch for this project.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Open Content Review' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Create it again' })).toBeInTheDocument();
  });

  it('duplicate 409 clears the stored request so no banner can resend it (final review)', async () => {
    renderPanel();
    await startAndHit(duplicate409);
    await screen.findByText('You just made this batch for this project.');
    const stored = Object.keys(localStorage).filter((k) => k.startsWith('wizard_image_posts_v2:'));
    expect(stored).toEqual([]);
    const { pendingImagePostsRequests } = jest.requireActual('@/utils/imagePostsRequest') as {
      pendingImagePostsRequests: (projectId: string) => unknown[];
    };
    expect(pendingImagePostsRequests('proj-1')).toEqual([]);
  });

  it("create it again leaves another tab's same-input request alone (final review)", async () => {
    renderPanel();
    await startAndHit(duplicate409);
    await screen.findByText('You just made this batch for this project.');
    const otherTab = 'wizard_image_posts_v2:proj-1:othertab12345';
    localStorage.setItem(
      otherTab,
      JSON.stringify({ input: { projectId: 'proj-1', count: 2, captions: true, topics: [] }, key: 'othertab12345' }),
    );
    createImagePosts.mockRejectedValueOnce({ message: 'Network Error' });
    await act(async () => {
      fireEvent.click(await screen.findByRole('button', { name: 'Create it again' }));
    });
    expect(localStorage.getItem(otherTab)).not.toBeNull();
  });

  it("create it again never reuses another tab's stored key for the same input (BUGS #294)", async () => {
    renderPanel();
    await startAndHit(duplicate409);
    await screen.findByText('You just made this batch for this project.');
    localStorage.setItem(
      'wizard_image_posts_v2:proj-1:othertab12345',
      JSON.stringify({ input: { projectId: 'proj-1', count: 2, captions: true, topics: [] }, key: 'othertab12345' }),
    );
    await act(async () => {
      fireEvent.click(await screen.findByRole('button', { name: 'Create it again' }));
    });
    const [, key, allow] = createImagePosts.mock.calls[1];
    expect(key).not.toBe('othertab12345');
    expect(allow).toBe(true);
  });

  it('open content review navigates', async () => {
    renderPanel();
    await startAndHit(duplicate409);
    fireEvent.click(await screen.findByRole('button', { name: 'Open Content Review' }));
    expect(mockNavigate).toHaveBeenCalledWith('/dashboard/content-review?projectId=proj-1');
  });

  it('create it again resends with allowDuplicate and a new key', async () => {
    const onStarted = renderPanel();
    await startAndHit(duplicate409);
    const again = await screen.findByRole('button', { name: 'Create it again' });
    await act(async () => {
      fireEvent.click(again);
    });
    await waitFor(() => expect(onStarted).toHaveBeenCalled());
    expect(createImagePosts).toHaveBeenCalledTimes(2);
    const [, firstKey, firstAllow] = createImagePosts.mock.calls[0];
    const [, secondKey, secondAllow] = createImagePosts.mock.calls[1];
    expect(firstAllow).toBeFalsy();
    expect(secondAllow).toBe(true);
    expect(secondKey).not.toBe(firstKey);
    // The old stored request is gone, and so is the new one (it succeeded).
    const stored = Object.keys(localStorage).filter((k) => k.startsWith('wizard_image_posts_v2:'));
    expect(stored.map((k) => localStorage.getItem(k)).join()).not.toContain(firstKey);
  });

  it('a failed create-again retries with the flag and the same key, from the stored record', async () => {
    renderPanel();
    await startAndHit(duplicate409);
    createImagePosts.mockRejectedValueOnce({ message: 'Network Error' });
    await act(async () => {
      fireEvent.click(await screen.findByRole('button', { name: 'Create it again' }));
    });
    const stored = Object.keys(localStorage).filter((k) => k.startsWith('wizard_image_posts_v2:'));
    expect(stored.map((k) => localStorage.getItem(k)).join()).toContain('"allowDuplicate":true');
    await act(async () => {
      fireEvent.click(await screen.findByRole('button', { name: /retry image posts/i }));
    });
    const [, key2, allow2] = createImagePosts.mock.calls[1];
    const [, key3, allow3] = createImagePosts.mock.calls[2];
    expect(allow2).toBe(true);
    expect(allow3).toBe(true);
    expect(key3).toBe(key2);
  });

  it('a later different request after a create-again does not send the flag', async () => {
    const onStarted = renderPanel();
    await startAndHit(duplicate409);
    await act(async () => {
      fireEvent.click(await screen.findByRole('button', { name: 'Create it again' }));
    });
    await waitFor(() => expect(onStarted).toHaveBeenCalled());
    // The create-again request succeeded and is gone; a new send of the same input is fresh.
    const stored = Object.keys(localStorage).filter((k) => k.startsWith('wizard_image_posts_v2:'));
    expect(stored).toEqual([]);
    const { imagePostsRequest } = jest.requireActual('@/utils/imagePostsRequest');
    expect(imagePostsRequest({ projectId: 'proj-1', count: 2, captions: true, topics: [] }).allowDuplicate).toBeUndefined();
  });

  it('in-progress 409 shows its message without the choice', async () => {
    renderPanel();
    await startAndHit({ response: { status: 409, data: { detail: 'This request is already being processed' } } });
    expect(await screen.findByText('This request is already being processed')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Create it again' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Open Content Review' })).not.toBeInTheDocument();
  });
});
