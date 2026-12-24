/**
 * Archive/restore UI for clients (BUGS #327, #329): archived rows offer Restore,
 * and an archived client's detail page offers a restore banner instead of "not found".
 */
import { describe, it, expect, beforeEach } from '@jest/globals';
import { screen, waitFor } from '@testing-library/react';
import { Routes, Route } from 'react-router-dom';
import { renderWithProviders, renderWithRouter, userEvent } from '@/__tests__/setup/test-utils';
import Clients from '../Clients';
import ClientDetail from '../ClientDetail';
import { clientsApi } from '@/api/clients';
import { projectsApi } from '@/api/projects';
import { postsApi } from '@/api/posts';
import { deliverablesApi } from '@/api/deliverables';
import { researchApi } from '@/api/research';
import { communicationsApi } from '@/api/communications';
import { storiesApi } from '@/api/stories';
import { toast } from 'sonner';

jest.mock('@/api/clients');
jest.mock('@/api/projects');
jest.mock('@/api/posts');
jest.mock('@/api/deliverables');
jest.mock('@/api/research');
jest.mock('@/api/communications');
jest.mock('@/api/stories');
jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

const archivedClient = {
  id: 'client-9',
  name: 'Old Co',
  email: 'old@example.com',
  createdAt: '2024-01-15T10:00:00Z',
};

const emptyPage = { items: [], total: 0, page: 1, pageSize: 100, totalPages: 1 };

describe('Clients archive UI', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    (clientsApi.list as jest.Mock).mockResolvedValue([archivedClient]);
    (clientsApi.unarchive as jest.Mock).mockResolvedValue(undefined);
    (projectsApi.list as jest.Mock).mockResolvedValue(emptyPage);
    (postsApi.list as jest.Mock).mockResolvedValue(emptyPage);
    (deliverablesApi.list as jest.Mock).mockResolvedValue([]);
    (researchApi.getClientResearchResults as jest.Mock).mockResolvedValue({ results: [], total: 0, clientId: 'client-9' });
    (communicationsApi.listClientCommunications as jest.Mock).mockResolvedValue([]);
    (storiesApi.listClientStories as jest.Mock).mockResolvedValue({ stories: [], total: 0 });
  });

  it('archived rows offer Restore, not Archive', async () => {
    const user = userEvent.setup();
    renderWithProviders(<Clients />);

    await user.click(await screen.findByRole('button', { name: /show archived/i }));
    await screen.findByText('Old Co');
    await user.click(screen.getByTitle('More actions'));

    expect(screen.getByText('Restore')).toBeInTheDocument();
    expect(screen.queryByText('Archive Client')).not.toBeInTheDocument();

    await user.click(screen.getByText('Restore'));
    await waitFor(() => expect(clientsApi.unarchive).toHaveBeenCalledWith('client-9'));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Client restored'));
  });

  it('shows a permission toast when restore is forbidden', async () => {
    (clientsApi.unarchive as jest.Mock).mockRejectedValue({ response: { status: 403 } });
    const user = userEvent.setup();
    renderWithProviders(<Clients />);

    await user.click(await screen.findByRole('button', { name: /show archived/i }));
    await screen.findByText('Old Co');
    await user.click(screen.getByTitle('More actions'));
    await user.click(screen.getByText('Restore'));

    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith("You don't have permission to restore this client."),
    );
  });

  it('archived client detail shows a restore banner', async () => {
    (clientsApi.get as jest.Mock).mockRejectedValue({ response: { status: 404 } });
    const user = userEvent.setup();
    renderWithRouter(
      <Routes>
        <Route path="/dashboard/clients/:clientId" element={<ClientDetail />} />
      </Routes>,
      { initialEntries: ['/dashboard/clients/client-9'] },
    );

    expect(await screen.findByText('This client is archived')).toBeInTheDocument();
    expect(screen.queryByText(/client not found/i)).not.toBeInTheDocument();
    expect(clientsApi.list).toHaveBeenCalledWith(true);

    await user.click(screen.getByRole('button', { name: 'Restore' }));
    await waitFor(() => expect(clientsApi.unarchive).toHaveBeenCalledWith('client-9'));
  });

  it('disables Restore while pending so a double click sends one POST', async () => {
    let resolve!: () => void;
    (clientsApi.unarchive as jest.Mock).mockReturnValue(new Promise<void>((r) => { resolve = r; }));
    const user = userEvent.setup();
    renderWithProviders(<Clients />);
    await user.click(await screen.findByRole('button', { name: /show archived/i }));
    await screen.findByText('Old Co');
    await user.click(screen.getByTitle('More actions'));
    await user.click(screen.getByText('Restore'));
    await waitFor(() => expect(clientsApi.unarchive).toHaveBeenCalledTimes(1));
    await user.click(screen.getByTitle('More actions'));
    await user.click(screen.getByText('Restore'));
    expect(clientsApi.unarchive).toHaveBeenCalledTimes(1);
    resolve();
  });

  it('detail Restore button is disabled while pending (one POST)', async () => {
    (clientsApi.get as jest.Mock).mockRejectedValue({ response: { status: 404 } });
    let resolve!: () => void;
    (clientsApi.unarchive as jest.Mock).mockReturnValue(new Promise<void>((r) => { resolve = r; }));
    const user = userEvent.setup();
    renderWithRouter(
      <Routes>
        <Route path="/dashboard/clients/:clientId" element={<ClientDetail />} />
      </Routes>,
      { initialEntries: ['/dashboard/clients/client-9'] },
    );
    const btn = await screen.findByRole('button', { name: 'Restore' });
    await user.click(btn);
    await waitFor(() => expect(btn).toBeDisabled());
    await user.click(btn);
    expect(clientsApi.unarchive).toHaveBeenCalledTimes(1);
    resolve();
  });

  it('a non-archived 404 still shows "Client not found"', async () => {
    (clientsApi.get as jest.Mock).mockRejectedValue({ response: { status: 404 } });
    (clientsApi.list as jest.Mock).mockResolvedValue([]);
    renderWithRouter(
      <Routes>
        <Route path="/dashboard/clients/:clientId" element={<ClientDetail />} />
      </Routes>,
      { initialEntries: ['/dashboard/clients/client-9'] },
    );
    expect(await screen.findByText(/client not found/i)).toBeInTheDocument();
    expect(screen.queryByText('This client is archived')).not.toBeInTheDocument();
  });

  it('shows "Client not found" (no crash) when the archived lookup fails', async () => {
    (clientsApi.get as jest.Mock).mockRejectedValue({ response: { status: 404 } });
    (clientsApi.list as jest.Mock).mockRejectedValue(new Error('network'));
    renderWithRouter(
      <Routes>
        <Route path="/dashboard/clients/:clientId" element={<ClientDetail />} />
      </Routes>,
      { initialEntries: ['/dashboard/clients/client-9'] },
    );
    expect(await screen.findByText(/client not found/i)).toBeInTheDocument();
  });
});
