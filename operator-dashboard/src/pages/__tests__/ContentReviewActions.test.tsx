/**
 * Content Review actions hit the real API (BUGS #330, #331; QA issue-008/009/030/031/064).
 *
 * The HTTP client is mocked, not the posts/generator API modules, so these tests assert the
 * exact request bodies the page sends.
 */
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import ContentReview from '../ContentReview';
import apiClient from '@/api/client';
import { projectsApi } from '@/api/projects';
import { clientsApi } from '@/api/clients';
import { toast } from 'sonner';
import {
  approvalSummary,
  approvePosts,
  regenerationCost,
  resultsCountLabel,
  reviewActionError,
  type PostWithContext,
} from '../contentReviewHelpers';

jest.mock('@/api/client', () => ({
  __esModule: true,
  default: { get: jest.fn(), post: jest.fn(), patch: jest.fn(), put: jest.fn() },
}));
jest.mock('@/api/projects', () => ({ projectsApi: { list: jest.fn() } }));
jest.mock('@/api/clients', () => ({ clientsApi: { list: jest.fn() } }));
jest.mock('@/contexts/AuthContext', () => ({
  useAuth: () => ({ logout: jest.fn(), user: { id: 'u', isSuperuser: false } }),
  AuthProvider: ({ children }: { children: unknown }) => children,
}));
jest.mock('@/components/media/PostVisualButton', () => ({
  PostVisualButton: () => null,
}));
jest.mock('@/components/review/PostReviewPanel', () => ({
  __esModule: true,
  default: () => null,
}));
jest.mock('sonner', () => ({
  toast: { success: jest.fn(), error: jest.fn(), info: jest.fn(), warning: jest.fn() },
}));

const api = apiClient as jest.Mocked<typeof apiClient>;

interface WirePost {
  id: string;
  project_id: string;
  run_id: string;
  content: string;
  status: string;
  target_platform: string;
  created_at: string;
  post_format?: string;
}

function wire(id: string, projectId: string, status: string, content: string): WirePost {
  return {
    id,
    project_id: projectId,
    run_id: 'run-1',
    content,
    status,
    target_platform: 'linkedin',
    created_at: '2026-12-20T10:00:00Z',
  };
}

const LONG_TAIL = 'This sentence only appears at the very end of a long post.';
const LONG_CONTENT = `${'Opening line of the post. '.repeat(40)}\n\n${LONG_TAIL}`;

let serverPosts: WirePost[];

function setPosts(posts: WirePost[]) {
  serverPosts = posts;
}

const RUN = {
  id: 'run-9',
  project_id: 'proj1',
  projectId: 'proj1',
  isBatch: false,
  startedAt: '2026-12-20T10:00:00Z',
  status: 'succeeded',
};

beforeEach(() => {
  window.history.replaceState({}, '', '/'); // the page keeps its filters in the URL; do not leak them between tests
  jest.clearAllMocks();
  setPosts([
    wire('p1', 'proj1', 'pending', 'PENDING POST ONE'),
    wire('p2', 'proj1', 'flagged', 'FLAGGED POST TWO'),
    wire('p3', 'proj1', 'approved', 'APPROVED POST THREE'),
    wire('p4', 'proj2', 'flagged', 'FLAGGED POST FOUR'),
  ]);
  api.get.mockImplementation(async (url: string) => {
    if (url === '/api/posts/') return { data: { items: serverPosts, metadata: {} } };
    throw new Error(`unexpected GET ${url}`);
  });
  api.patch.mockImplementation(async (url: string, body: { content?: string }) => {
    const id = url.split('/').pop() as string;
    const post = serverPosts.find(p => p.id === id);
    return { data: { ...post, content: body.content ?? post?.content } };
  });
  api.post.mockResolvedValue({ data: RUN });
  jest.mocked(projectsApi.list).mockResolvedValue({
    items: [
      { id: 'proj1', name: 'Proj One', clientId: 'c1', status: 'qa' },
      { id: 'proj2', name: 'Proj Two', clientId: 'c1', status: 'qa' },
    ],
  } as unknown as Awaited<ReturnType<typeof projectsApi.list>>);
  jest.mocked(clientsApi.list).mockResolvedValue([
    { id: 'c1', name: 'Acme' },
  ] as unknown as Awaited<ReturnType<typeof clientsApi.list>>);
});

/** The grid card that holds the given text. */
async function card(text: string): Promise<HTMLElement> {
  const node = await screen.findByText(text);
  const el = node.closest('[data-testid="review-card"]');
  if (!(el instanceof HTMLElement)) throw new Error(`no card for ${text}`);
  return el;
}

function patchCalls(): Array<[string, unknown]> {
  return api.patch.mock.calls.map(c => [c[0] as string, c[1]]);
}

describe('Save (inline edit)', () => {
  it('Save sends the edit and the card shows it', async () => {
    const user = userEvent.setup();
    renderWithProviders(<ContentReview />);
    const c = await card('PENDING POST ONE');
    await user.click(within(c).getByRole('button', { name: /^edit$/i }));

    const box = within(c).getByRole('textbox');
    await user.clear(box);
    await user.type(box, 'new text');
    // The server now holds the edit; the page must refetch to show it.
    api.patch.mockImplementationOnce(async () => {
      serverPosts = serverPosts.map(p => (p.id === 'p1' ? { ...p, content: 'new text' } : p));
      return { data: serverPosts[0] };
    });
    await user.click(within(c).getByRole('button', { name: /^save$/i }));

    await waitFor(() => expect(api.patch).toHaveBeenCalledWith('/api/posts/p1', { content: 'new text' }));
    expect(await screen.findByText('new text')).toBeInTheDocument();
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
    // The posts list was fetched again after the save.
    expect(api.get.mock.calls.filter(call => call[0] === '/api/posts/').length).toBeGreaterThanOrEqual(2);
  });

  it('Save failure keeps the editor open with an error', async () => {
    const user = userEvent.setup();
    api.patch.mockRejectedValueOnce({ response: { status: 500, data: { detail: 'Traceback: KeyError foo' } } });
    renderWithProviders(<ContentReview />);
    const c = await card('PENDING POST ONE');
    await user.click(within(c).getByRole('button', { name: /^edit$/i }));
    const box = within(c).getByRole('textbox');
    await user.clear(box);
    await user.type(box, 'unsaved edit');
    await user.click(within(c).getByRole('button', { name: /^save$/i }));

    const alert = await within(c).findByRole('alert');
    expect(alert).toHaveTextContent(/could not save/i);
    expect(alert).not.toHaveTextContent(/Traceback|KeyError/);
    expect(within(c).getByRole('textbox')).toHaveValue('unsaved edit');
  });
});

describe('Approve', () => {
  it('per-card Approve approves one post', async () => {
    const user = userEvent.setup();
    renderWithProviders(<ContentReview />);
    const c = await card('PENDING POST ONE');
    await user.click(within(c).getByRole('button', { name: /^approve$/i }));

    await waitFor(() => expect(api.patch).toHaveBeenCalledTimes(1));
    expect(api.patch).toHaveBeenCalledWith('/api/posts/p1', {
      content: 'PENDING POST ONE',
      approve_override: true,
    });
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('1 approved'));
  });

  it('bulk approve reports partial failure', async () => {
    const user = userEvent.setup();
    api.patch.mockImplementation(async (url: string) => {
      if (url === '/api/posts/p2') throw { response: { status: 500, data: {} } };
      return { data: {} };
    });
    renderWithProviders(<ContentReview />);
    for (const text of ['PENDING POST ONE', 'FLAGGED POST TWO', 'APPROVED POST THREE']) {
      await user.click(within(await card(text)).getByRole('checkbox'));
    }
    const bar = screen.getByText('3 posts selected').parentElement!.parentElement!;
    await user.click(within(bar).getByRole('button', { name: /^approve$/i }));

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('1 approved, 1 failed'));
    // The already-approved post is skipped: exactly two PATCHes.
    expect(api.patch).toHaveBeenCalledTimes(2);
    expect(patchCalls().map(c => c[0]).sort()).toEqual(['/api/posts/p1', '/api/posts/p2']);
    for (const [, body] of patchCalls()) {
      expect(body).toEqual(expect.objectContaining({ approve_override: true }));
    }
  });
});

describe('Regenerate', () => {
  it("Regen calls regenerate for the post's project", async () => {
    const user = userEvent.setup();
    renderWithProviders(<ContentReview />);
    const c = await card('FLAGGED POST TWO');
    await user.click(within(c).getByRole('button', { name: /regen/i }));

    // A confirm states the credit cost (social post = 5 credits) before anything is charged.
    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent('5 credits');
    expect(api.post).not.toHaveBeenCalled();
    await user.click(within(dialog).getByRole('button', { name: /regenerate \(5 credits\)/i }));

    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith('/api/generator/regenerate', {
        project_id: 'proj1',
        post_ids: ['p2'],
        reason: undefined,
      })
    );
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  it('Cancel in the confirm does not regenerate', async () => {
    const user = userEvent.setup();
    renderWithProviders(<ContentReview />);
    await user.click(within(await card('FLAGGED POST TWO')).getByRole('button', { name: /regen/i }));
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /cancel/i }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(api.post).not.toHaveBeenCalled();
  });

  it('bulk Regenerate groups by project', async () => {
    const user = userEvent.setup();
    renderWithProviders(<ContentReview />);
    for (const text of ['PENDING POST ONE', 'FLAGGED POST TWO', 'FLAGGED POST FOUR']) {
      await user.click(within(await card(text)).getByRole('checkbox'));
    }
    const bar = screen.getByText('3 posts selected').parentElement!.parentElement!;
    await user.click(within(bar).getByRole('button', { name: /regenerate/i }));

    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent('15 credits');
    await user.click(within(dialog).getByRole('button', { name: /regenerate \(15 credits\)/i }));

    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
    const bodies = api.post.mock.calls.map(c => c[1] as { project_id: string; post_ids: string[] });
    expect(bodies).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ project_id: 'proj1', post_ids: ['p1', 'p2'] }),
        expect.objectContaining({ project_id: 'proj2', post_ids: ['p4'] }),
      ])
    );
  });

  it('a rate-limited regenerate shows the friendly 429 message', async () => {
    const user = userEvent.setup();
    api.post.mockRejectedValueOnce({ response: { status: 429, data: {} } });
    renderWithProviders(<ContentReview />);
    await user.click(within(await card('FLAGGED POST TWO')).getByRole('button', { name: /regen/i }));
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: /regenerate \(5 credits\)/i }));
    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        'Too many requests — try again shortly. No credits were charged.'
      )
    );
  });
});

describe('View Full', () => {
  it('View Full opens a dialog with the full content', async () => {
    const user = userEvent.setup();
    setPosts([wire('p1', 'proj1', 'pending', LONG_CONTENT)]);
    renderWithProviders(<ContentReview />);
    const c = await screen.findByTestId('review-card');
    await user.click(within(c).getByRole('button', { name: /view full/i }));

    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent(LONG_TAIL);
    expect(dialog).toHaveTextContent('Proj One');
    await user.click(within(dialog).getByRole('button', { name: /close/i }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });
});

describe('Header count (issue-064)', () => {
  it('header count wording follows the filter', async () => {
    const user = userEvent.setup();
    renderWithProviders(<ContentReview />);
    await screen.findByText('APPROVED POST THREE');
    await user.click(screen.getByRole('button', { name: /^approved$/i }));
    expect(screen.getByText('Showing 1 approved post')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /^flagged$/i }));
    expect(screen.getByText('Showing 2 flagged posts')).toBeInTheDocument();
  });
});

describe('Dead actions are gone', () => {
  it('has no bulk Flag or Export button (no endpoint exists)', async () => {
    const user = userEvent.setup();
    renderWithProviders(<ContentReview />);
    await user.click(within(await card('PENDING POST ONE')).getByRole('checkbox'));
    const bar = screen.getByText('1 post selected').parentElement!.parentElement!;
    expect(within(bar).getByRole('button', { name: /^approve$/i })).toBeInTheDocument();
    expect(within(bar).queryByRole('button', { name: /^flag$/i })).not.toBeInTheDocument();
    expect(within(bar).queryByRole('button', { name: /export/i })).not.toBeInTheDocument();
  });

  it('full view wires Approve and has no dead Flag button', async () => {
    const user = userEvent.setup();
    setPosts([wire('p1', 'proj1', 'pending', 'PENDING POST ONE')]);
    renderWithProviders(<ContentReview />);
    await screen.findByText('PENDING POST ONE');
    await user.click(screen.getByRole('button', { name: /full view/i }));
    expect(screen.queryByRole('button', { name: /^flag$/i })).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /^approve$/i }));
    await waitFor(() =>
      expect(api.patch).toHaveBeenCalledWith('/api/posts/p1', {
        content: 'PENDING POST ONE',
        approve_override: true,
      })
    );
  });
});

describe('Regenerate outcomes', () => {
  it('a failed run never claims a refund it cannot confirm', async () => {
    const user = userEvent.setup();
    api.post.mockResolvedValueOnce({ data: { ...RUN, status: 'failed' } });
    renderWithProviders(<ContentReview />);
    await user.click(within(await card('FLAGGED POST TWO')).getByRole('button', { name: /regen/i }));
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /regenerate \(/i }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(expect.stringMatching(/check your balance/i)));
    expect(jest.mocked(toast.error).mock.calls[0][0]).not.toMatch(/(were|are) refunded/i);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('a failure in one project still reports the projects already regenerated', async () => {
    const user = userEvent.setup();
    api.post.mockImplementation(async (_url: string, body: { project_id: string }) => {
      if (body.project_id === 'proj2') {
        throw { response: { status: 402, data: { detail: 'Insufficient credits. Please purchase more credits.' } } };
      }
      return { data: RUN };
    });
    renderWithProviders(<ContentReview />);
    await user.click(within(await card('FLAGGED POST TWO')).getByRole('checkbox'));
    await user.click(within(await card('FLAGGED POST FOUR')).getByRole('checkbox'));
    const bar = screen.getByText('2 posts selected').parentElement!.parentElement!;
    await user.click(within(bar).getByRole('button', { name: /regenerate/i }));
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /regenerate \(10 credits\)/i }));
    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        'Insufficient credits. Please purchase more credits. (1 of 2 projects regenerated)'
      )
    );
    expect(api.post).toHaveBeenCalledTimes(2);
  });

  it('bulk Regenerate leaves image posts out and says so', async () => {
    const user = userEvent.setup();
    setPosts([
      wire('p1', 'proj1', 'flagged', 'TEXT POST'),
      { ...wire('p2', 'proj1', 'flagged', 'IMAGE CAPTION'), post_format: 'image' },
    ]);
    renderWithProviders(<ContentReview />);
    await user.click(within(await card('TEXT POST')).getByRole('checkbox'));
    await user.click(within(await card('IMAGE CAPTION')).getByRole('checkbox'));
    const bar = screen.getByText('2 posts selected').parentElement!.parentElement!;
    await user.click(within(bar).getByRole('button', { name: /regenerate/i }));
    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent('1 image post is left out');
    await user.click(within(dialog).getByRole('button', { name: /regenerate \(5 credits\)/i }));
    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith('/api/generator/regenerate', expect.objectContaining({ post_ids: ['p1'] }))
    );
  });
});

describe('Content Review helpers', () => {
  const post = (id: string, projectId: string, platform?: string): PostWithContext => ({
    id,
    projectId,
    content: 'x',
    platform,
  });

  it('regenerationCost bills each project at its lowest-id post platform rate', () => {
    // proj1: lowest id is a blog post → 2 × 20; proj2: social → 1 × 5.
    expect(
      regenerationCost([post('b', 'proj1', 'linkedin'), post('a', 'proj1', 'blog'), post('c', 'proj2')])
    ).toBe(45);
  });

  it('approvalSummary and resultsCountLabel wording', () => {
    expect(approvalSummary({ ok: 3, failed: 0 })).toBe('3 approved');
    expect(resultsCountLabel(1, 'all')).toBe('Showing 1 post needing review');
    expect(resultsCountLabel(2, 'pending')).toBe('Showing 2 pending posts');
  });

  it('reviewActionError never surfaces unknown error text', () => {
    expect(reviewActionError({ response: { status: 402, data: { detail: 'Insufficient credits.' } } }, 'fb')).toBe(
      'Insufficient credits.'
    );
    expect(reviewActionError({ response: { status: 403 } }, 'fb')).toMatch(/permission/);
    expect(reviewActionError({ response: { status: 404 } }, 'fb')).toMatch(/no longer exists/);
    expect(reviewActionError(new Error('KeyError: boom'), 'fb')).toBe('fb');
  });

  it('approvePosts sends nothing for already-approved posts', async () => {
    const result = await approvePosts([{ ...post('a', 'proj1'), status: 'approved' }]);
    expect(result).toEqual({ ok: 0, failed: 0 });
    expect(api.patch).not.toHaveBeenCalled();
  });
});

describe('Failure copy and double-submit (#341)', () => {
  /** Clicks Regenerate on the flagged post with `api.post` rejecting, and returns the toast text. */
  const regenerateRejecting = async (rejection: unknown): Promise<string> => {
    const user = userEvent.setup();
    api.post.mockRejectedValueOnce(rejection);
    renderWithProviders(<ContentReview />);
    await user.click(within(await card('FLAGGED POST TWO')).getByRole('button', { name: /regen/i }));
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /regenerate \(5 credits\)/i }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
    return jest.mocked(toast.error).mock.calls[0][0] as string;
  };

  it('a 500 on Regenerate does not claim a refund the server did not confirm', async () => {
    const message = await regenerateRejecting({
      response: { status: 500, data: { detail: 'Regeneration failed: KeyError' } },
    });
    expect(message).toMatch(/regeneration failed/i);
    expect(message).toMatch(/if credits were charged, check your balance/i);
    expect(message).not.toMatch(/(were|are) refunded/i);
    expect(message).not.toMatch(/KeyError/);
  });

  it.each([502, 504])('a %i on Regenerate says the outcome is unconfirmed', async status => {
    const message = await regenerateRejecting({ response: { status, data: {} } });
    expect(message).toMatch(/couldn.t confirm whether regeneration finished/i);
    expect(message).toMatch(/check the post and your credit balance before retrying/i);
    expect(message).not.toMatch(/refunded/i);
  });

  it('a network error on Regenerate says the outcome is unconfirmed', async () => {
    const message = await regenerateRejecting(Object.assign(new Error('Network Error'), { code: 'ERR_NETWORK' }));
    expect(message).toMatch(/couldn.t confirm whether regeneration finished/i);
    expect(message).not.toMatch(/refunded/i);
  });

  it('a 402 on Regenerate says no credits were charged', async () => {
    const user = userEvent.setup();
    api.post.mockRejectedValueOnce({ response: { status: 402, data: { detail: 'Insufficient credits.' } } });
    renderWithProviders(<ContentReview />);
    await user.click(within(await card('FLAGGED POST TWO')).getByRole('button', { name: /regen/i }));
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /regenerate \(5 credits\)/i }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
    expect(jest.mocked(toast.error).mock.calls[0][0]).toMatch(/Insufficient credits\. No credits were charged\./);
  });

  it('double-clicking the Regenerate confirm sends one request', async () => {
    api.post.mockImplementationOnce(() => new Promise(resolve => setTimeout(() => resolve({ data: RUN }), 100)));
    renderWithProviders(<ContentReview />);
    const user = userEvent.setup();
    await user.click(within(await card('FLAGGED POST TWO')).getByRole('button', { name: /regen/i }));
    const btn = within(await screen.findByRole('dialog')).getByRole('button', { name: /regenerate \(5 credits\)/i });
    await user.dblClick(btn);
    await waitFor(() => expect(api.post).toHaveBeenCalled());
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  it('a Save failure says the edit was not saved', async () => {
    const user = userEvent.setup();
    api.patch.mockRejectedValueOnce({ response: { status: 500, data: {} } });
    renderWithProviders(<ContentReview />);
    const c = await card('PENDING POST ONE');
    await user.click(within(c).getByRole('button', { name: /^edit$/i }));
    await user.type(within(c).getByRole('textbox'), ' more');
    await user.click(within(c).getByRole('button', { name: /^save$/i }));
    expect(await within(c).findByRole('alert')).toHaveTextContent(/your edit was not saved/i);
  });

  it('double-clicking Save sends one PATCH', async () => {
    const user = userEvent.setup();
    renderWithProviders(<ContentReview />);
    const c = await card('PENDING POST ONE');
    await user.click(within(c).getByRole('button', { name: /^edit$/i }));
    await user.type(within(c).getByRole('textbox'), ' more');
    await user.dblClick(within(c).getByRole('button', { name: /^save$/i }));
    await waitFor(() => expect(api.patch).toHaveBeenCalled());
    expect(api.patch).toHaveBeenCalledTimes(1);
  });
});
