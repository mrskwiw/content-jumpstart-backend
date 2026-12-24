/**
 * QualityGatePanel: "Regenerate all flagged" states its credit cost and only charges after
 * the user confirms (issue-034). The cost is the same creditsPerPost() the single-post confirm uses.
 */
import { describe, it, expect, jest, beforeEach } from '@jest/globals';
import { render, screen, fireEvent, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { QualityGatePanel } from '../QualityGatePanel';
import { generatorApi } from '@/api/generator';
import { regenerationBatchCredits } from '@/config/pricing';
import type { PostDraft } from '@/types/domain';

jest.mock('@/api/posts', () => ({ postsApi: { update: jest.fn() } }));
jest.mock('@/api/generator', () => ({ generatorApi: { regenerate: jest.fn() } }));

const regenerate = generatorApi.regenerate as unknown as jest.Mock<(...args: unknown[]) => Promise<unknown>>;

const posts = [
  { id: 'p1', projectId: 'proj-1', content: 'a', status: 'flagged', flags: ['x'], targetPlatform: 'linkedin' },
  { id: 'p2', projectId: 'proj-1', content: 'b', status: 'flagged', flags: ['x'], targetPlatform: 'blog' },
  { id: 'p3', projectId: 'proj-1', content: 'c', status: 'flagged', flags: ['x'], targetPlatform: 'linkedin' },
] as unknown as PostDraft[];

const flaggedAt = (id: string, targetPlatform: string) =>
  ({ id, projectId: 'proj-1', content: id, status: 'flagged', flags: ['x'], targetPlatform }) as unknown as PostDraft;

function renderPanel(list: PostDraft[] = posts) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={queryClient}>
      <QualityGatePanel posts={list} projectId="proj-1" />
    </QueryClientProvider>
  );
}

describe('QualityGatePanel regenerate-all confirm (issue-034)', () => {
  beforeEach(() => {
    regenerate.mockReset();
    regenerate.mockResolvedValue({ id: 'run-1', status: 'completed' });
  });

  it('costs shown before charge: the confirm states the credits and nothing is charged yet', () => {
    renderPanel();
    fireEvent.click(screen.getByRole('button', { name: /regenerate all flagged/i }));
    // billed like the backend: batch size x the rate of the lowest-id post (linkedin: 5)
    const expected = regenerationBatchCredits(posts);
    expect(expected).toBe(3 * 5);
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getAllByText(new RegExp(`${expected} credits`)).length).toBeGreaterThan(0);
    expect(regenerate).not.toHaveBeenCalled();
  });

  it('regenerates only after the confirm button is pressed', async () => {
    renderPanel();
    fireEvent.click(screen.getByRole('button', { name: /regenerate all flagged/i }));
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: /regenerate \(15 credits\)/i }));
    await screen.findByRole('button', { name: /regenerate all flagged/i });
    expect(regenerate).toHaveBeenCalledWith(
      expect.objectContaining({ postIds: ['p1', 'p2', 'p3'] })
    );
  });

  it('cancel charges nothing', () => {
    renderPanel();
    fireEvent.click(screen.getByRole('button', { name: /regenerate all flagged/i }));
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: /cancel/i }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(regenerate).not.toHaveBeenCalled();
  });

  it('quotes the whole batch at the lowest-id post rate, whatever order the posts arrive in', () => {
    // blog has the lowest id: the backend bills 2 x 20, not 20 + 5
    renderPanel([flaggedAt('b-2', 'linkedin'), flaggedAt('a-1', 'blog')]);
    fireEvent.click(screen.getByRole('button', { name: /regenerate all flagged/i }));
    expect(within(screen.getByRole('dialog')).getByRole('button', { name: /regenerate \(40 credits\)/i })).toBeInTheDocument();
  });

  it('quotes linkedin-first batches at the social rate', () => {
    renderPanel([flaggedAt('b-2', 'blog'), flaggedAt('a-1', 'linkedin')]);
    fireEvent.click(screen.getByRole('button', { name: /regenerate all flagged/i }));
    expect(within(screen.getByRole('dialog')).getByRole('button', { name: /regenerate \(10 credits\)/i })).toBeInTheDocument();
  });
});
