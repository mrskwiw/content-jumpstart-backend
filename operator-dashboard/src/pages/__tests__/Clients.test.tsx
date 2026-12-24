/**
 * Tests for Clients page component
 */
import { describe, it, expect, beforeEach } from 'vitest';
import { screen, waitFor, fireEvent } from '@testing-library/react';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import Clients from '../Clients';
import * as clientsApi from '@/api/clients';
import * as projectsApi from '@/api/projects';
import * as deliverablesApi from '@/api/deliverables';

// Mock API modules
jest.mock('@/api/clients');
jest.mock('@/api/projects');
jest.mock('@/api/deliverables');

// Mock navigate
const mockNavigate = jest.fn();
jest.mock('react-router-dom', () => {
  const actual = jest.requireActual('react-router-dom');
  return {
    ...actual,
    useNavigate: () => mockNavigate,
  };
});

describe('Clients Page', () => {
  beforeEach(() => {
    jest.clearAllMocks();

    // Setup default mocks (each API module exposes a namespaced client object)
    jest.mocked(clientsApi.clientsApi.list).mockResolvedValue([
      {
        id: 'client-1',
        name: 'Acme Corp',
        email: 'contact@acme.com',
        createdAt: new Date().toISOString(),
      },
      {
        id: 'client-2',
        name: 'StartupXYZ',
        email: 'hello@startupxyz.com',
        createdAt: new Date().toISOString(),
      },
    ]);

    jest.mocked(projectsApi.projectsApi.list).mockResolvedValue({
      items: [
        {
          id: 'proj-1',
          clientId: 'client-1',
          name: 'Q1 Campaign',
          status: 'generating',
          platforms: ['linkedin'],
          createdAt: new Date().toISOString(),
        },
      ],
      total: 1,
      page: 1,
      pageSize: 100,
      totalPages: 1,
    });

    jest.mocked(deliverablesApi.deliverablesApi.list).mockResolvedValue([]);
  });

  it('should render clients page header', async () => {
    renderWithProviders(<Clients />);

    await waitFor(() => {
      expect(screen.getByText('Clients')).toBeInTheDocument();
    });
  });

  it('should render search and filter controls', async () => {
    renderWithProviders(<Clients />);

    await waitFor(() => {
      expect(screen.getByPlaceholderText(/search clients/i)).toBeInTheDocument();
    });
  });

  it('should display client list when data loads', async () => {
    renderWithProviders(<Clients />);

    await waitFor(() => {
      expect(screen.getByText('Acme Corp')).toBeInTheDocument();
      expect(screen.getByText('StartupXYZ')).toBeInTheDocument();
    });
  });

  it('should display add client button', async () => {
    renderWithProviders(<Clients />);

    await waitFor(() => {
      // Copy is "Add Client" (was previously "New Client").
      const newButton = screen.getByRole('button', { name: /add client/i });
      expect(newButton).toBeInTheDocument();
    });
  });

  it('should handle loading state', () => {
    jest.mocked(clientsApi.clientsApi.list).mockImplementation(
      () => new Promise(() => {}) // Never resolves
    );

    renderWithProviders(<Clients />);

    // Header renders immediately (page shell is not gated on the query).
    // Use an exact match to avoid colliding with "Total Clients"/"Active Clients".
    expect(screen.getByText('Clients')).toBeInTheDocument();
  });

  it('Bug #301: a failed clients query shows an error + Retry, not the "No clients found" empty state', async () => {
    const rateLimited = Object.assign(new Error('Request failed with status code 429'), {
      response: { status: 429, headers: {}, data: { error: { retry_after: 45 } } },
    });
    jest
      .mocked(clientsApi.clientsApi.list)
      .mockRejectedValueOnce(rateLimited)
      .mockResolvedValue([
        { id: 'client-1', name: 'Acme Corp', email: 'contact@acme.com', createdAt: new Date().toISOString() },
      ]);

    renderWithProviders(<Clients />);

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('Too many requests. Please try again in 45 seconds.');
    expect(screen.queryByText('No clients found')).not.toBeInTheDocument();
    expect(screen.queryByText('Total Clients')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /retry/i }));
    expect(await screen.findByText('Acme Corp')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('Bug #301: a failed projects query keeps the client list but shows metrics as unavailable, not 0', async () => {
    const rateLimited = Object.assign(new Error('Request failed with status code 429'), {
      response: { status: 429, headers: {}, data: { error: { retry_after: 600 } } },
    });
    jest.mocked(projectsApi.projectsApi.list).mockRejectedValue(rateLimited);

    renderWithProviders(<Clients />);

    expect(await screen.findByText('Acme Corp')).toBeInTheDocument();
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent("Couldn't load project metrics");
    expect(alert).toHaveTextContent('Too many requests. Please try again in 10 minutes.');
    const activeClients = screen.getByText('Active Clients').parentElement as HTMLElement;
    expect(activeClients).toHaveTextContent('—');
    expect(activeClients).not.toHaveTextContent(/\b0\b/);
    expect(screen.queryByText('No activity')).not.toBeInTheDocument();
  });

  it('labels the search box and status filter for assistive tech (#305)', async () => {
    renderWithProviders(<Clients />);
    expect(await screen.findByRole('textbox', { name: /search clients/i })).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: /filter by status/i })).toBeInTheDocument();
  });

  it('Bug #307: stat cards show totals, not the search-filtered view', async () => {
    renderWithProviders(<Clients />);
    await screen.findByText('Acme Corp');
    const totalCard = screen.getByText('Total Clients').parentElement as HTMLElement;
    expect(totalCard).toHaveTextContent('2');

    fireEvent.change(screen.getByRole('textbox', { name: /search clients/i }), { target: { value: 'Acme' } });
    await waitFor(() => expect(screen.queryByText('StartupXYZ')).not.toBeInTheDocument());
    expect(screen.getByText('Total Clients').parentElement).toHaveTextContent('2');
  });

  it('Bug #307: an empty Archived view says "No archived clients"', async () => {
    jest.mocked(clientsApi.clientsApi.list).mockImplementation(async (archived?: boolean) =>
      archived ? [] : [{ id: 'client-1', name: 'Acme Corp', createdAt: new Date().toISOString() }]
    );
    renderWithProviders(<Clients />);
    await screen.findByText('Acme Corp');
    fireEvent.click(screen.getByRole('button', { name: /show archived/i }));
    expect(await screen.findByText('No archived clients')).toBeInTheDocument();
    expect(screen.queryByText(/add your first client/i)).not.toBeInTheDocument();
  });

  describe('status filter and loading state (issue-024, issue-053)', () => {
    const mockProjects = (items: Array<{ id: string; clientId: string; status: string }>) =>
      jest.mocked(projectsApi.projectsApi.list).mockResolvedValue({
        items: items.map((i) => ({ ...i, name: 'P', platforms: [], createdAt: new Date().toISOString() })),
        total: items.length,
        page: 1,
        pageSize: 100,
        totalPages: 1,
      } as never);

    it('Active shows clients with ongoing work, Inactive shows the rest', async () => {
      // Acme has a generating project (active); StartupXYZ has none (inactive).
      renderWithProviders(<Clients />);
      await screen.findByText('Acme Corp');
      const select = screen.getByRole('combobox', { name: /filter by status/i });

      fireEvent.change(select, { target: { value: 'active' } });
      await waitFor(() => expect(screen.queryByText('StartupXYZ')).not.toBeInTheDocument());
      expect(screen.getByText('Acme Corp')).toBeInTheDocument();

      fireEvent.change(select, { target: { value: 'inactive' } });
      await waitFor(() => expect(screen.queryByText('Acme Corp')).not.toBeInTheDocument());
      expect(screen.getByText('StartupXYZ')).toBeInTheDocument();
      expect(screen.queryByText(/no clients found/i)).not.toBeInTheDocument();
    });

    it('the Status column renders a text label per row', async () => {
      renderWithProviders(<Clients />);
      await screen.findByText('Acme Corp');
      const rows = screen.getAllByRole('row');
      expect(rows.find((r) => r.textContent?.includes('Acme Corp'))).toHaveTextContent(/active/i);
      expect(rows.find((r) => r.textContent?.includes('StartupXYZ'))).toHaveTextContent(/inactive/i);
    });

    it('does not label clients active/inactive when project metrics failed to load', async () => {
      jest.mocked(projectsApi.projectsApi.list).mockRejectedValue(new Error('boom'));
      renderWithProviders(<Clients />);
      await screen.findByText('Acme Corp');
      const rows = screen.getAllByRole('row');
      expect(rows.find((r) => r.textContent?.includes('Acme Corp'))).not.toHaveTextContent(/inactive/i);
    });

    it('shows a loading state, not the empty state, while the list loads', async () => {
      let resolve!: (v: never[]) => void;
      jest.mocked(clientsApi.clientsApi.list).mockReturnValue(new Promise((r) => { resolve = r as never; }));
      mockProjects([]);
      renderWithProviders(<Clients />);
      expect(await screen.findByText(/loading clients/i)).toBeInTheDocument();
      expect(screen.queryByText(/no clients found/i)).not.toBeInTheDocument();
      expect(screen.queryByText(/add your first client/i)).not.toBeInTheDocument();
      resolve([]);
      expect(await screen.findByText(/no clients found/i)).toBeInTheDocument();
    });
  });
});
