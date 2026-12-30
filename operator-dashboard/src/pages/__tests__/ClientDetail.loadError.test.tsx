/**
 * Bug #341: a failed client / communications / stories load is an error with Retry,
 * never "Client not found" or an empty-tab message.
 */
import { describe, it, expect, beforeEach } from '@jest/globals';
import { screen, fireEvent } from '@testing-library/react';
import { Routes, Route } from 'react-router-dom';
import { renderWithRouter, userEvent } from '@/__tests__/setup/test-utils';
import { serverError, rateLimited } from '@/__tests__/setup/httpErrors';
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

function renderPage() {
  return renderWithRouter(
    <Routes>
      <Route path="/dashboard/clients/:clientId" element={<ClientDetail />} />
    </Routes>,
    { initialEntries: ['/dashboard/clients/client-1'] },
  );
}

describe('ClientDetail load failures (#341)', () => {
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

  it('client 500: error + Retry, not "Client not found"; Retry loads the client', async () => {
    (clientsApi.get as jest.Mock).mockRejectedValueOnce(serverError()).mockResolvedValue(client);
    renderPage();
    expect(await screen.findByText(/couldn't load this client/i)).toBeInTheDocument();
    expect(screen.queryByText(/client not found/i)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /retry/i }));
    expect(await screen.findByRole('heading', { name: 'Acme Corp' })).toBeInTheDocument();
  });

  it('client 429 with Retry-After: 30 says when to retry', async () => {
    (clientsApi.get as jest.Mock).mockRejectedValue(rateLimited(30));
    renderPage();
    expect(await screen.findByText(/try again in 30 seconds/i)).toBeInTheDocument();
    expect(screen.queryByText(/client not found/i)).not.toBeInTheDocument();
  });

  it('a real 404 still says "Client not found"', async () => {
    (clientsApi.get as jest.Mock).mockRejectedValue({ response: { status: 404 } });
    renderPage();
    expect(await screen.findByText(/client not found/i)).toBeInTheDocument();
  });

  it('Communication tab 500: error + Retry, not "No communication history"', async () => {
    (communicationsApi.listClientCommunications as jest.Mock)
      .mockRejectedValueOnce(serverError())
      .mockResolvedValue([]);
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole('button', { name: /communication/i }));
    expect(await screen.findByText(/couldn't load communications/i)).toBeInTheDocument();
    expect(screen.queryByText('No communication history')).not.toBeInTheDocument();
    expect(screen.queryByText(/All \(0\)/)).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /retry/i }));
    expect(await screen.findByText('No communication history')).toBeInTheDocument();
  });

  it('Communication tab 429 with Retry-After: 30 says when to retry', async () => {
    (communicationsApi.listClientCommunications as jest.Mock).mockRejectedValue(rateLimited(30));
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole('button', { name: /communication/i }));
    expect(await screen.findByText(/try again in 30 seconds/i)).toBeInTheDocument();
    expect(screen.queryByText('No communication history')).not.toBeInTheDocument();
  });

  it('Stories tab 500: error + Retry, not "No stories yet"', async () => {
    (storiesApi.listClientStories as jest.Mock)
      .mockRejectedValueOnce(serverError())
      .mockResolvedValue({ stories: [], total: 0 });
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole('button', { name: /^stories/i }));
    expect(await screen.findByText(/couldn't load stories/i)).toBeInTheDocument();
    expect(screen.queryByText('No stories yet')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /retry/i }));
    expect(await screen.findByText('No stories yet')).toBeInTheDocument();
  });

  it('Stories tab 429 with Retry-After: 30 says when to retry', async () => {
    (storiesApi.listClientStories as jest.Mock).mockRejectedValue(rateLimited(30));
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole('button', { name: /^stories/i }));
    expect(await screen.findByText(/try again in 30 seconds/i)).toBeInTheDocument();
    expect(screen.queryByText('No stories yet')).not.toBeInTheDocument();
  });
});

describe('ClientDetail Google listing (#359)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    (clientsApi.get as jest.Mock).mockResolvedValue({
      ...client,
      googleListing: { status: 'confirmed', placeId: 'ChIJ-x', name: 'Acme Corp', address: '1 Main St' },
    });
    (clientsApi.list as jest.Mock).mockResolvedValue([]);
    (projectsApi.list as jest.Mock).mockResolvedValue(emptyPage);
    (postsApi.list as jest.Mock).mockResolvedValue(emptyPage);
    (deliverablesApi.list as jest.Mock).mockResolvedValue([]);
    (researchApi.getClientResearchResults as jest.Mock).mockResolvedValue({ results: [], total: 0, clientId: 'client-1' });
    (communicationsApi.listClientCommunications as jest.Mock).mockResolvedValue([]);
    (storiesApi.listClientStories as jest.Mock).mockResolvedValue({ stories: [], total: 0 });
  });

  it('shows the confirmed listing on the client profile, with Change and Clear', async () => {
    renderPage();
    const region = await screen.findByRole('region', { name: 'Google listing' });
    expect(region).toHaveTextContent('Confirmed: Acme Corp — 1 Main St.');
    expect(screen.getByRole('button', { name: 'Change listing' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Clear' })).toBeInTheDocument();
  });
});
