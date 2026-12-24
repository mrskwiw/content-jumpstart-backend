/**
 * BUGS #337: the client page's "Save Notes" persists the notes (PATCH notes) and
 * shows the outcome; saved notes come back on reload.
 */

import { describe, it, expect, beforeEach } from '@jest/globals';
import { screen, waitFor } from '@testing-library/react';
import { Routes, Route } from 'react-router-dom';
import { toast } from 'sonner';
import { renderWithRouter, userEvent } from '@/__tests__/setup/test-utils';
import ClientDetail from '../ClientDetail';
import { clientsApi } from '@/api/clients';
import { projectsApi } from '@/api/projects';
import { postsApi } from '@/api/posts';
import { deliverablesApi } from '@/api/deliverables';
import { researchApi } from '@/api/research';
import { communicationsApi } from '@/api/communications';
import { storiesApi } from '@/api/stories';

jest.mock('@/api/clients');
jest.mock('@/api/projects');
jest.mock('@/api/posts');
jest.mock('@/api/deliverables');
jest.mock('@/api/research');
jest.mock('@/api/communications');
jest.mock('@/api/stories');
jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn(), info: jest.fn() } }));

const baseClient = {
  id: 'client-1',
  name: 'Acme Corp',
  email: 'acme@example.com',
  createdAt: '2024-01-15T10:00:00Z',
};

function renderPage() {
  return renderWithRouter(
    <Routes>
      <Route path="/dashboard/clients/:clientId" element={<ClientDetail />} />
    </Routes>,
    { initialEntries: ['/dashboard/clients/client-1'] }
  );
}

/** An axios-shaped error with the given status and body. */
function httpError(status: number, data: unknown = {}) {
  return Object.assign(new Error(`Request failed with status code ${status}`), {
    response: { status, data, headers: {} },
  });
}

describe('ClientDetail Save Notes (#337)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    (clientsApi.get as jest.Mock).mockResolvedValue(baseClient);
    (projectsApi.list as jest.Mock).mockResolvedValue({ items: [], total: 0 });
    (postsApi.list as jest.Mock).mockResolvedValue({ items: [], total: 0 });
    (deliverablesApi.list as jest.Mock).mockResolvedValue([]);
    (researchApi.getClientResearchResults as jest.Mock).mockResolvedValue({
      results: [],
      total: 0,
      clientId: 'client-1',
    });
    (communicationsApi.listClientCommunications as jest.Mock).mockResolvedValue([]);
    (storiesApi.listClientStories as jest.Mock).mockResolvedValue({ stories: [], total: 0 });
  });

  it('shows the saved notes when the page loads (survives reload)', async () => {
    (clientsApi.get as jest.Mock).mockResolvedValue({ ...baseClient, notes: 'Prefers Tuesday calls.' });
    renderPage();
    expect(await screen.findByLabelText(/custom notes/i)).toHaveValue('Prefers Tuesday calls.');
  });

  it('Save Notes PATCHes the notes and confirms', async () => {
    (clientsApi.update as jest.Mock).mockResolvedValue({ ...baseClient, notes: 'New note' });
    const user = userEvent.setup();
    renderPage();
    const box = await screen.findByLabelText(/custom notes/i);
    await user.type(box, 'New note');
    await user.click(screen.getByRole('button', { name: /save notes/i }));

    await waitFor(() =>
      expect(clientsApi.update).toHaveBeenCalledWith('client-1', { notes: 'New note' })
    );
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Notes saved'));
    expect(toast.error).not.toHaveBeenCalled();
  });

  it('disables the button while saving, so a double-click saves once', async () => {
    let resolve: (v: unknown) => void = () => {};
    (clientsApi.update as jest.Mock).mockImplementation(
      () => new Promise((r) => { resolve = r; })
    );
    const user = userEvent.setup();
    renderPage();
    await user.type(await screen.findByLabelText(/custom notes/i), 'x');
    const button = screen.getByRole('button', { name: /save notes/i });
    await user.dblClick(button);

    await waitFor(() => expect(screen.getByRole('button', { name: /saving/i })).toBeDisabled());
    expect(clientsApi.update).toHaveBeenCalledTimes(1);
    resolve({ ...baseClient, notes: 'x' });
    await waitFor(() => expect(screen.getByRole('button', { name: /save notes/i })).toBeEnabled());
  });

  it('a failed save shows an error toast without internals and keeps the typed notes', async () => {
    (clientsApi.update as jest.Mock).mockRejectedValue(
      httpError(500, { detail: "psycopg2.errors.UndefinedColumn: column clients.notes" })
    );
    const user = userEvent.setup();
    renderPage();
    const box = await screen.findByLabelText(/custom notes/i);
    await user.type(box, 'Keep me');
    await user.click(screen.getByRole('button', { name: /save notes/i }));

    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
    const message = String((toast.error as jest.Mock).mock.calls[0][0]);
    expect(message).toMatch(/couldn.t save the notes/i);
    expect(message).not.toMatch(/psycopg2|column|status code/i);
    expect(toast.success).not.toHaveBeenCalled();
    expect(box).toHaveValue('Keep me');
  });

  it('a 422 (too long) says so', async () => {
    (clientsApi.update as jest.Mock).mockRejectedValue(httpError(422, { detail: [] }));
    const user = userEvent.setup();
    renderPage();
    await user.type(await screen.findByLabelText(/custom notes/i), 'x');
    await user.click(screen.getByRole('button', { name: /save notes/i }));
    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith('Notes are too long — the limit is 10,000 characters.')
    );
  });
});
