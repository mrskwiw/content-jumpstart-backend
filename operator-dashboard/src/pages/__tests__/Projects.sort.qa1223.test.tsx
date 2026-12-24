/** QA-1223: Projects sort is requested from the server (across pages) and headers expose aria-sort. */
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import '@testing-library/jest-dom';
import Projects from '@/pages/Projects';
import { renderWithProviders } from '@/test-utils';
import { projectsApi } from '@/api/projects';

jest.mock('@/api/projects', () => ({ projectsApi: { list: jest.fn() } }));
jest.mock('@/api/clients', () => ({ clientsApi: { list: jest.fn().mockResolvedValue([]) } }));
jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn(), info: jest.fn() } }));

const project = (id: string, name: string) => ({
  id, clientId: 'c1', name, status: 'ready', templates: [], platforms: ['linkedin'],
});

describe('Projects server-side sort (QA-1223)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    (projectsApi.list as jest.Mock).mockResolvedValue({
      items: [project('p1', 'Alpha'), project('p2', 'Beta')],
      metadata: { total: 2, page: 1, page_size: 20, total_pages: 1, has_next: false, has_prev: false, strategy: 'offset' },
    });
  });

  it('clicking Project asks the server to sort by name, then flips to descending', async () => {
    const { wrapper } = renderWithProviders();
    render(<Projects />, { wrapper });
    const header = await screen.findByRole('button', { name: /^project$/i });
    fireEvent.click(header);
    await waitFor(() =>
      expect(projectsApi.list).toHaveBeenLastCalledWith(expect.objectContaining({ sort: 'name', order: 'asc', page: 1 })),
    );
    fireEvent.click(header);
    await waitFor(() =>
      expect(projectsApi.list).toHaveBeenLastCalledWith(expect.objectContaining({ sort: 'name', order: 'desc' })),
    );
  });

  it('exposes aria-sort on the sorted column only', async () => {
    const { wrapper } = renderWithProviders();
    render(<Projects />, { wrapper });
    const header = await screen.findByRole('button', { name: /^project$/i });
    const th = header.closest('th') as HTMLElement;
    expect(th).toHaveAttribute('aria-sort', 'none');
    fireEvent.click(header);
    await waitFor(() => expect(th).toHaveAttribute('aria-sort', 'ascending'));
    fireEvent.click(header);
    await waitFor(() => expect(th).toHaveAttribute('aria-sort', 'descending'));
    expect(screen.getByRole('button', { name: /^status$/i }).closest('th')).toHaveAttribute('aria-sort', 'none');
  });
});
