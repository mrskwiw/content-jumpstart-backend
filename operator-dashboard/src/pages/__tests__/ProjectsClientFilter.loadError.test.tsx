/** Bug #341: client-filtered Projects with a failing list is an error + Retry, not an endless "Loading projects...". */
import { render, screen, fireEvent } from '@testing-library/react';
import '@testing-library/jest-dom';
import Projects from '@/pages/Projects';
import { renderWithProviders } from '@/test-utils';
import { projectsApi } from '@/api/projects';
import { serverError, rateLimited } from '@/__tests__/setup/httpErrors';

jest.mock('@/api/projects', () => ({ projectsApi: { list: jest.fn() } }));
jest.mock('@/api/generator', () => ({ generatorApi: { generateAll: jest.fn() } }));
jest.mock('@/api/clients', () => ({ clientsApi: { list: jest.fn().mockResolvedValue([]) } }));

const list = projectsApi.list as jest.Mock;
const emptyPage = { items: [], total: 0, page: 1, limit: 10, hasNextPage: false };

function renderPage() {
  const { wrapper } = renderWithProviders(['/dashboard/projects?clientId=c1']);
  render(<Projects />, { wrapper });
}

describe('Projects (client-filtered) load failure (#341)', () => {
  beforeEach(() => jest.clearAllMocks());

  it('500: error + Retry, no endless Loading, no empty copy; Retry reloads', async () => {
    list.mockRejectedValueOnce(serverError()).mockResolvedValue(emptyPage);
    renderPage();
    expect(await screen.findByText(/couldn't load projects/i)).toBeInTheDocument();
    expect(screen.queryByText(/loading projects/i)).not.toBeInTheDocument();
    expect(list).toHaveBeenCalledWith(expect.objectContaining({ clientId: 'c1' }));
    fireEvent.click(screen.getByRole('button', { name: /retry/i }));
    expect(await screen.findByText(/no projects/i)).toBeInTheDocument();
  });

  it('429 with Retry-After: 30 says when to retry', async () => {
    list.mockRejectedValue(rateLimited(30));
    renderPage();
    expect(await screen.findByText(/try again in 30 seconds/i)).toBeInTheDocument();
  });
});
