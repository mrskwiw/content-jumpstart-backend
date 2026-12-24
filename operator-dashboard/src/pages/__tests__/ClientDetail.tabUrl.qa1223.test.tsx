/** QA-1223 (#342): the Client detail tab lives in the URL (?tab=), so reload and Back keep it. */
import { describe, it, expect, beforeEach } from '@jest/globals';
import { screen } from '@testing-library/react';
import { Routes, Route, useLocation } from 'react-router-dom';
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

const client = { id: 'client-1', name: 'Acme Corp', email: 'a@acme.com', createdAt: '2024-01-15T10:00:00Z' };
const emptyPage = { items: [], total: 0, page: 1, pageSize: 20, totalPages: 1 };

function Where() {
  const loc = useLocation();
  return <output data-testid="where">{loc.pathname + loc.search}</output>;
}

function renderPage(entry: string) {
  return renderWithRouter(
    <>
      <Routes>
        <Route path="/dashboard/clients/:clientId" element={<ClientDetail />} />
      </Routes>
      <Where />
    </>,
    { initialEntries: [entry] },
  );
}

describe('Client detail tab in the URL', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    (clientsApi.get as jest.Mock).mockResolvedValue(client);
    (clientsApi.list as jest.Mock).mockResolvedValue([]);
    (projectsApi.list as jest.Mock).mockResolvedValue(emptyPage);
    (postsApi.list as jest.Mock).mockResolvedValue(emptyPage);
    (deliverablesApi.list as jest.Mock).mockResolvedValue([]);
    (researchApi.getClientResearchResults as jest.Mock).mockResolvedValue({ results: [], total: 0, clientId: 'client-1' });
    (communicationsApi.listClientCommunications as jest.Mock).mockResolvedValue([]);
    (storiesApi.listClientStories as jest.Mock).mockResolvedValue({ stories: [], total: 0 });
  });

  it('opens on the tab named in ?tab=', async () => {
    renderPage('/dashboard/clients/client-1?tab=communication');
    expect(await screen.findByText('No communication history')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /^communication/i })).toHaveAttribute('aria-current', 'true');
  });

  it('writes the chosen tab to the URL, and Overview clears it', async () => {
    const user = userEvent.setup();
    renderPage('/dashboard/clients/client-1');
    await user.click(await screen.findByRole('button', { name: /communication/i }));
    expect(screen.getByTestId('where')).toHaveTextContent('/dashboard/clients/client-1?tab=communication');
    await user.click(screen.getByRole('button', { name: /overview/i }));
    expect(screen.getByTestId('where')).toHaveTextContent(/^\/dashboard\/clients\/client-1$/);
  });

  it('falls back to Overview for an unknown tab value', async () => {
    renderPage('/dashboard/clients/client-1?tab=nonsense');
    expect(await screen.findByRole('button', { name: /overview/i })).toHaveAttribute('aria-current', 'true');
  });
});
