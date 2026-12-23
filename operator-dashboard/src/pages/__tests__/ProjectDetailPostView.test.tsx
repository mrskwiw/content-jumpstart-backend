/**
 * Bug #304: the project Content tab's per-post "View" opened nothing, and a post
 * edited elsewhere (or in the dialog) did not show its new text on the tab.
 */
import { describe, it, expect, beforeEach } from 'vitest';
import { screen, waitFor, within, fireEvent } from '@testing-library/react';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import ProjectDetail from '../ProjectDetail';
import * as projectsApi from '@/api/projects';
import * as clientsApi from '@/api/clients';
import * as postsApi from '@/api/posts';
import * as deliverablesApi from '@/api/deliverables';
import * as runsApi from '@/api/runs';
import * as generatorApi from '@/api/generator';
import type { Post } from '@/types/domain';

jest.mock('@/api/projects');
jest.mock('@/api/clients');
jest.mock('@/api/posts');
jest.mock('@/api/deliverables');
jest.mock('@/api/runs');
jest.mock('@/api/generator');
// Cost panels are unrelated to this bug and would fetch through the (auto-mocked) costs API.
jest.mock('@/components/costs', () => ({
  ProjectCostSummary: () => null,
  RunCostBreakdown: () => null,
}));

jest.mock('react-router-dom', () => {
  const actual = jest.requireActual('react-router-dom');
  return {
    ...actual,
    useParams: () => ({ projectId: 'project-123' }),
    useNavigate: () => jest.fn(),
  };
});

const OLD_TEXT = 'Old post copy.';
const FULL_TEXT = 'Old post copy. And a long tail only the full view shows.';
const NEW_TEXT = 'Brand new edited copy.';

function listOf(content: string) {
  return {
    items: [
      {
        id: 'post-1',
        projectId: 'project-123',
        runId: 'run-1',
        content,
        targetPlatform: 'linkedin' as const,
        wordCount: content.split(' ').length,
        status: 'approved' as const,
      },
    ],
    total: 1,
    page: 1,
    pageSize: 500,
    totalPages: 1,
  };
}

describe('ProjectDetail Content tab post View/edit (Bug #304)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    jest.mocked(projectsApi.projectsApi.get).mockResolvedValue({
      id: 'project-123',
      clientId: 'client-1',
      name: 'Q1 Campaign',
      status: 'ready',
      platforms: ['linkedin'],
      createdAt: new Date().toISOString(),
    });
    jest.mocked(clientsApi.clientsApi.list).mockResolvedValue([]);
    jest.mocked(deliverablesApi.deliverablesApi.list).mockResolvedValue([]);
    jest.mocked(runsApi.runsApi.listByProject).mockResolvedValue([]);
    jest.mocked(postsApi.postsApi.list).mockResolvedValue(listOf(OLD_TEXT));
    jest.mocked(postsApi.postsApi.get).mockResolvedValue({
      id: 'post-1',
      projectId: 'project-123',
      runId: 'run-1',
      content: FULL_TEXT,
      status: 'approved',
    } as unknown as Post);
  });

  async function openContentTab() {
    renderWithProviders(<ProjectDetail />);
    fireEvent.click(await screen.findByRole('button', { name: /^Content/ }));
    await screen.findByText(OLD_TEXT);
  }

  it('View opens the full post in a dialog', async () => {
    await openContentTab();
    fireEvent.click(screen.getByRole('button', { name: /View/ }));

    const dialog = await screen.findByRole('dialog');
    expect(postsApi.postsApi.get).toHaveBeenCalledWith('post-1');
    expect(await within(dialog).findByDisplayValue(FULL_TEXT)).toBeInTheDocument();
  });

  it('saving an edit in the dialog refreshes the Content tab with the new text', async () => {
    jest.mocked(postsApi.postsApi.update).mockImplementation(async () => {
      jest.mocked(postsApi.postsApi.list).mockResolvedValue(listOf(NEW_TEXT));
      return {} as Post;
    });
    await openContentTab();
    fireEvent.click(screen.getByRole('button', { name: /View/ }));
    const dialog = await screen.findByRole('dialog');
    const textarea = await within(dialog).findByDisplayValue(FULL_TEXT);
    fireEvent.change(textarea, { target: { value: NEW_TEXT } });
    fireEvent.click(within(dialog).getByRole('button', { name: /Save Changes/i }));

    await waitFor(() =>
      expect(postsApi.postsApi.update).toHaveBeenCalledWith('post-1', {
        content: NEW_TEXT,
        approve_override: false,
      })
    );
    expect(await screen.findByText(NEW_TEXT)).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });
});

describe('ProjectDetail Content tab Regen (carried from Task 12a)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    jest.mocked(projectsApi.projectsApi.get).mockResolvedValue({
      id: 'project-123',
      clientId: 'client-1',
      name: 'Q1 Campaign',
      status: 'ready',
      platforms: ['linkedin'],
      createdAt: new Date().toISOString(),
    });
    jest.mocked(clientsApi.clientsApi.list).mockResolvedValue([]);
    jest.mocked(deliverablesApi.deliverablesApi.list).mockResolvedValue([]);
    jest.mocked(runsApi.runsApi.listByProject).mockResolvedValue([]);
    jest.mocked(postsApi.postsApi.list).mockResolvedValue(listOf(OLD_TEXT));
    jest.mocked(generatorApi.generatorApi.regenerate).mockResolvedValue({ status: 'succeeded' } as never);
  });

  async function openContentTab() {
    renderWithProviders(<ProjectDetail />);
    fireEvent.click(await screen.findByRole('button', { name: /^Content/ }));
    await screen.findByText(OLD_TEXT);
  }

  it('asks for confirmation (with the credit cost) before regenerating, and does not spend if cancelled', async () => {
    await openContentTab();
    fireEvent.click(screen.getByRole('button', { name: /Regen/ }));
    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent(/5 credits/);
    expect(generatorApi.generatorApi.regenerate).not.toHaveBeenCalled();

    fireEvent.click(within(dialog).getByRole('button', { name: /cancel/i }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(generatorApi.generatorApi.regenerate).not.toHaveBeenCalled();
  });

  it('regenerates the single post on confirm and refreshes the list', async () => {
    await openContentTab();
    fireEvent.click(screen.getByRole('button', { name: /Regen/ }));
    const dialog = await screen.findByRole('dialog');
    jest.mocked(postsApi.postsApi.list).mockResolvedValue(listOf(NEW_TEXT));
    fireEvent.click(within(dialog).getByRole('button', { name: /regenerate/i }));

    await waitFor(() =>
      expect(generatorApi.generatorApi.regenerate).toHaveBeenCalledWith(
        expect.objectContaining({ projectId: 'project-123', postIds: ['post-1'] })
      )
    );
    expect(await screen.findByText(NEW_TEXT)).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('says when to retry a rate-limited regeneration (final review F3)', async () => {
    const { toast } = await import('sonner');
    const errorSpy = jest.spyOn(toast, 'error');
    try {
      jest.mocked(generatorApi.generatorApi.regenerate).mockRejectedValue({ response: { status: 429, data: { error: { message: 'Rate limit exceeded', retry_after: 30 } } } });
      await openContentTab();
      fireEvent.click(screen.getByRole('button', { name: /Regen/ }));
      const dialog = await screen.findByRole('dialog');
      fireEvent.click(within(dialog).getByRole('button', { name: /regenerate/i }));
      await waitFor(() => expect(errorSpy).toHaveBeenCalledWith(expect.stringMatching(/try again in 30 seconds/i)));
    } finally {
      errorSpy.mockRestore();
    }
  });

  it('refreshes the credit balance after a regeneration (final review F7)', async () => {
    const { QueryClient } = await import('@tanstack/react-query');
    const spy = jest.spyOn(QueryClient.prototype, 'invalidateQueries');
    try {
      await openContentTab();
      fireEvent.click(screen.getByRole('button', { name: /Regen/ }));
      const dialog = await screen.findByRole('dialog');
      fireEvent.click(within(dialog).getByRole('button', { name: /regenerate/i }));
      await waitFor(() => expect(spy).toHaveBeenCalledWith({ queryKey: ['credits'] }));
    } finally {
      spy.mockRestore();
    }
  });
});
