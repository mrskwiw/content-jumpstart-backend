/**
 * QA-1223 (#342): Content Review keeps its status filter, Pending-review toggle and view
 * mode in the URL, and its empty state says nothing is awaiting review when no filter is on.
 */
import { describe, it, expect, beforeEach } from '@jest/globals';
import { screen, waitFor, within } from '@testing-library/react';
import { useLocation } from 'react-router-dom';
import { renderWithRouter, userEvent } from '@/__tests__/setup/test-utils';
import ContentReview from '../ContentReview';
import { postsApi } from '@/api/posts';
import { projectsApi } from '@/api/projects';
import { clientsApi } from '@/api/clients';

jest.mock('@/api/posts', () => ({ postsApi: { list: jest.fn() } }));
jest.mock('@/api/projects', () => ({ projectsApi: { list: jest.fn() } }));
jest.mock('@/api/clients', () => ({ clientsApi: { list: jest.fn() } }));
jest.mock('@/components/media/PostVisualButton', () => ({ PostVisualButton: () => null }));

const mockedPosts = postsApi.list as jest.Mock;
const mockedProjects = projectsApi.list as jest.Mock;
const mockedClients = clientsApi.list as jest.Mock;

function Where() {
  const loc = useLocation();
  return <output data-testid="where">{loc.pathname + loc.search}</output>;
}

function renderPage(entry = '/dashboard/content-review') {
  return renderWithRouter(
    <>
      <ContentReview />
      <Where />
    </>,
    { initialEntries: [entry] },
  );
}

beforeEach(() => {
  mockedPosts.mockResolvedValue({
    items: [
      { id: 'p-flag', content: 'FLAGGED ONE', projectId: 'proj1', status: 'flagged' },
      { id: 'p-ok', content: 'APPROVED ONE', projectId: 'proj1', status: 'approved' },
    ],
    metadata: {},
  });
  mockedProjects.mockResolvedValue({ items: [{ id: 'proj1', name: 'Proj', clientId: 'c1', status: 'qa' }] });
  mockedClients.mockResolvedValue([{ id: 'c1', name: 'Client' }]);
});

describe('Content Review state in the URL', () => {
  it('opens on the status filter and view named in the URL', async () => {
    renderPage('/dashboard/content-review?status=flagged&view=list');
    const table = await screen.findByRole('table'); // list view renders a table of status badges
    expect(await within(table).findByText('flagged')).toBeInTheDocument();
    expect(within(table).queryByText('approved')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'List view' })).toHaveAttribute('aria-pressed', 'true');
  });

  it('opens with Pending review on when ?review=pending', async () => {
    renderPage('/dashboard/content-review?review=pending');
    await waitFor(() =>
      expect(screen.getByRole('button', { name: /pending review/i })).toHaveAttribute('aria-pressed', 'true'),
    );
  });

  it('writes status, review and view to the URL and drops the defaults', async () => {
    const user = userEvent.setup();
    renderPage();
    await screen.findByText('FLAGGED ONE');
    await user.click(screen.getByRole('button', { name: /^flagged$/i }));
    await user.click(screen.getByRole('button', { name: 'List view' }));
    await user.click(screen.getByRole('button', { name: /pending review/i }));
    const where = screen.getByTestId('where').textContent ?? '';
    expect(where).toContain('status=flagged');
    expect(where).toContain('view=list');
    expect(where).toContain('review=pending');
    await user.click(screen.getByRole('button', { name: /^all$/i }));
    await user.click(screen.getByRole('button', { name: 'Grid view' }));
    await user.click(screen.getByRole('button', { name: /pending review/i }));
    expect(screen.getByTestId('where')).toHaveTextContent(/^\/dashboard\/content-review$/);
  });

  it('ignores unknown values', async () => {
    renderPage('/dashboard/content-review?status=bogus&view=huge');
    expect(await screen.findByText('FLAGGED ONE')).toBeInTheDocument();
    expect(screen.getByText('APPROVED ONE')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Grid view' })).toHaveAttribute('aria-pressed', 'true');
  });

  it('a double click on the list-view toggle is a single, idempotent change', async () => {
    const user = userEvent.setup();
    renderPage();
    await screen.findByText('FLAGGED ONE');
    await user.dblClick(screen.getByRole('button', { name: 'List view' }));
    expect(screen.getByRole('button', { name: 'List view' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('button', { name: /pending review/i })).toHaveAttribute('aria-pressed', 'false');
  });
});

describe('Content Review empty state', () => {
  it('with no filter applied and nothing in QA, says nothing is awaiting review', async () => {
    mockedPosts.mockResolvedValue({ items: [], metadata: {} });
    renderPage();
    expect(await screen.findByText(/nothing is awaiting review/i)).toBeInTheDocument();
    expect(screen.queryByText(/try adjusting your filters/i)).not.toBeInTheDocument();
  });

  it('with a filter that matches nothing, still says to adjust the filters', async () => {
    const user = userEvent.setup();
    renderPage();
    await screen.findByText('FLAGGED ONE');
    await user.click(screen.getByRole('button', { name: /pending review/i }));
    expect(await screen.findByText(/try adjusting your filters/i)).toBeInTheDocument();
  });
});
