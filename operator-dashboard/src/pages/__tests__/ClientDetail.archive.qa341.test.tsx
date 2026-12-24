/** QA #341: Archive client uses one confirm, sends one request, and reports failure with a toast. */
import { describe, it, expect, beforeEach } from '@jest/globals';
import { screen, waitFor, within, fireEvent } from '@testing-library/react';
import { Routes, Route } from 'react-router-dom';
import { toast } from 'sonner';
import { renderWithRouter } from '@/__tests__/setup/test-utils';
import ClientDetail from '../ClientDetail';
import { clientsApi } from '@/api/clients';
import { projectsApi } from '@/api/projects';
import { postsApi } from '@/api/posts';
import { deliverablesApi } from '@/api/deliverables';
import { researchApi } from '@/api/research';
import { communicationsApi } from '@/api/communications';
import { storiesApi } from '@/api/stories';

jest.mock('sonner', () => ({ toast: Object.assign(jest.fn(), { success: jest.fn(), error: jest.fn() }) }));
jest.mock('@/api/clients');
jest.mock('@/api/projects');
jest.mock('@/api/posts');
jest.mock('@/api/deliverables');
jest.mock('@/api/research');
jest.mock('@/api/communications');
jest.mock('@/api/stories');

function renderPage() {
  return renderWithRouter(
    <Routes>
      <Route path="/dashboard/clients/:clientId" element={<ClientDetail />} />
    </Routes>,
    { initialEntries: ['/dashboard/clients/client-1'] },
  );
}

async function openArchive() {
  renderPage();
  fireEvent.click(await screen.findByRole('button', { name: /^archive$/i }));
  const dialog = await screen.findByRole('dialog');
  return within(dialog).getByRole('button', { name: /archive client/i });
}

describe('ClientDetail Archive (#341)', () => {
  let alertSpy: jest.SpiedFunction<typeof window.alert>;
  let confirmSpy: jest.SpiedFunction<typeof window.confirm>;
  beforeEach(() => {
    jest.clearAllMocks();
    alertSpy = jest.spyOn(window, 'alert').mockImplementation(() => undefined);
    confirmSpy = jest.spyOn(window, 'confirm').mockImplementation(() => true);
    (clientsApi.get as jest.Mock).mockResolvedValue({ id: 'client-1', name: 'Acme Corp', createdAt: '2024-01-15T10:00:00Z' });
    (projectsApi.list as jest.Mock).mockResolvedValue({ items: [], total: 0 });
    (postsApi.list as jest.Mock).mockResolvedValue({ items: [], total: 0 });
    (deliverablesApi.list as jest.Mock).mockResolvedValue([]);
    (researchApi.getClientResearchResults as jest.Mock).mockResolvedValue({ results: [], total: 0, clientId: 'client-1' });
    (communicationsApi.listClientCommunications as jest.Mock).mockResolvedValue([]);
    (storiesApi.listClientStories as jest.Mock).mockResolvedValue({ stories: [], total: 0 });
  });

  it('Archive opens the one styled confirm (no native confirm) and a double-click archives once', async () => {
    (clientsApi.archive as jest.Mock).mockImplementation(() => new Promise((r) => setTimeout(() => r(undefined), 50)));
    const confirmBtn = await openArchive();
    expect(confirmSpy).not.toHaveBeenCalled();
    fireEvent.click(confirmBtn);
    fireEvent.click(confirmBtn);
    await waitFor(() => expect(clientsApi.archive).toHaveBeenCalledTimes(1));
    expect(alertSpy).not.toHaveBeenCalled();
  });

  it('a failed archive toasts (no alert), keeps the dialog usable', async () => {
    (clientsApi.archive as jest.Mock).mockRejectedValue({ response: { status: 500, data: {} } });
    const confirmBtn = await openArchive();
    fireEvent.click(confirmBtn);
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
    expect(alertSpy).not.toHaveBeenCalled();
    await waitFor(() => expect(confirmBtn).toBeEnabled());
  });
});
