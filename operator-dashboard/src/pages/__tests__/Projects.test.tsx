import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import Projects from '@/pages/Projects';
import { renderWithProviders } from '@/test-utils';
import '@testing-library/jest-dom';
import { projectsApi } from '@/api/projects';

jest.mock('@/api/projects', () => ({
  projectsApi: {
    list: jest.fn().mockResolvedValue({
      items: [
        {
          id: 'p1',
          clientId: 'c1',
          name: 'Demo Project',
          status: 'ready',
          templates: ['t1', 't2'],
          platforms: ['linkedin'],
          lastRunAt: new Date().toISOString(),
        },
      ],
      total: 1,
      page: 1,
      limit: 10,
      hasNextPage: false,
    }),
  },
}));

describe('Projects page', () => {
  it('renders projects from API', async () => {
    const { wrapper } = renderWithProviders();
    render(<Projects />, { wrapper });

    await waitFor(() => {
      expect(screen.getByText(/Demo Project/)).toBeInTheDocument();
    });

    // Check for status - getAllByText since "ready" appears in filter dropdown too
    expect(screen.getAllByText(/ready/i).length).toBeGreaterThan(0);
    expect(screen.getByText(/ID: p1/i)).toBeInTheDocument();
  });

  it('debounces search, queries the API from page 1, and shows the empty state (#297)', async () => {
    const listMock = projectsApi.list as jest.Mock;
    listMock.mockImplementation(async (params?: { search?: string }) => ({
      items: params?.search
        ? []
        : [{ id: 'p1', clientId: 'c1', name: 'Demo Project', status: 'ready', templates: [], platforms: ['linkedin'] }],
      metadata: { strategy: 'offset', page: 1, page_size: 20, total: params?.search ? 0 : 1 },
    }));
    const { wrapper } = renderWithProviders();
    render(<Projects />, { wrapper });
    await screen.findByText(/Demo Project/);

    const box = screen.getByPlaceholderText(/Search projects/i);
    fireEvent.change(box, { target: { value: 'z' } });
    fireEvent.change(box, { target: { value: 'zz' } });

    expect(await screen.findByText(/No projects found/i)).toBeInTheDocument();
    const searched = listMock.mock.calls.map((c) => c[0]).filter((p) => p?.search);
    // Debounced: only the final term reaches the API, never the intermediate 'z'.
    expect(searched.map((p) => p.search)).toEqual(['zz']);
    expect(searched[0].page).toBe(1);
  });
});
