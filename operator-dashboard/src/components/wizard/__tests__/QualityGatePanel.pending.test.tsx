/**
 * QualityGatePanel: a regeneration the server is still confirming (HTTP 202,
 * run still running) is shown as pending, and the server's 409 explanation is
 * shown instead of Axios's generic message (Codex review of ff9c1d2).
 */
import { describe, it, expect, jest, beforeEach } from '@jest/globals';
import { render, screen, fireEvent, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { QualityGatePanel } from '../QualityGatePanel';
import { generatorApi } from '@/api/generator';
import type { PostDraft } from '@/types/domain';

jest.mock('@/api/posts', () => ({
  postsApi: { update: jest.fn() },
}));

jest.mock('@/api/generator', () => ({
  generatorApi: { regenerate: jest.fn() },
}));

const regenerate = generatorApi.regenerate as unknown as jest.Mock<(...args: unknown[]) => Promise<unknown>>;

const flaggedPost = {
  id: 'post-1',
  projectId: 'proj-1',
  content: 'Needs work',
  status: 'flagged',
  flags: ['too_long'],
} as unknown as PostDraft;

function renderPanel(onRegenerated = jest.fn()) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={queryClient}>
      <QualityGatePanel posts={[flaggedPost]} projectId="proj-1" onRegenerated={onRegenerated} />
    </QueryClientProvider>
  );
  return onRegenerated;
}

/** Opens the cost confirm and accepts it. */
function regenerateAllFlagged() {
  fireEvent.click(screen.getByRole('button', { name: /regenerate all flagged/i }));
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: /^regenerate \(/i }));
}

describe('QualityGatePanel regeneration outcomes', () => {
  beforeEach(() => {
    regenerate.mockReset();
  });

  it('shows a pending notice when the run is still being confirmed', async () => {
    regenerate.mockResolvedValue({
      id: 'run-1',
      status: 'running',
      errorMessage: 'The outcome of this regeneration is being confirmed.',
    });
    renderPanel();
    regenerateAllFlagged();
    expect(await screen.findByRole('status')).toHaveTextContent(
      'The outcome of this regeneration is being confirmed.'
    );
  });

  it('shows no pending notice for a finished regeneration', async () => {
    regenerate.mockResolvedValue({ id: 'run-2', status: 'succeeded' });
    const onRegenerated = renderPanel();
    regenerateAllFlagged();
    await screen.findByRole('button', { name: /regenerate all flagged/i });
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(onRegenerated).toHaveBeenCalled();
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
  });

  it("shows the server's explanation for a refused regeneration", async () => {
    regenerate.mockRejectedValue(
      Object.assign(new Error('Request failed with status code 409'), {
        response: { status: 409, data: { detail: 'Some of these posts are still being regenerated.' } },
      })
    );
    renderPanel();
    regenerateAllFlagged();
    expect(await screen.findByText('Some of these posts are still being regenerated.')).toBeInTheDocument();
  });
});
