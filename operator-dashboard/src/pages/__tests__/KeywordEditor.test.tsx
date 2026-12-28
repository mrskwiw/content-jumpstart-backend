/**
 * Tests for the KeywordEditor page — loads user-scoped keywords, renders the four
 * type tabs, and switches tabs. Research "Refresh" button appears only when a
 * completed SEO research result exists.
 */
import { describe, it, expect, jest, beforeEach } from '@jest/globals';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Routes, Route } from 'react-router-dom';
import KeywordEditor from '../KeywordEditor';

jest.mock('sonner', () => ({
  toast: Object.assign(jest.fn(), { success: jest.fn(), error: jest.fn() }),
}));
jest.mock('@/api/keywords', () => ({
  keywordsApi: {
    getKeywords: jest.fn(),
    addKeyword: jest.fn(),
    updateKeyword: jest.fn(),
    deleteKeyword: jest.fn(),
    importFromResult: jest.fn(),
  },
}));
jest.mock('@/api/clients', () => ({
  clientsApi: { get: jest.fn(), update: jest.fn() },
}));
jest.mock('@/api/research', () => ({
  researchApi: { getClientHistory: jest.fn() },
}));

import { keywordsApi } from '@/api/keywords';
import { researchApi } from '@/api/research';
import { clientsApi } from '@/api/clients';
const mockKw = keywordsApi as jest.Mocked<typeof keywordsApi>;
const mockResearch = researchApi as jest.Mocked<typeof researchApi>;
const mockClients = clientsApi as jest.Mocked<typeof clientsApi>;

const PROFILE_CLIENT = {
  id: 'client-1',
  name: 'Acme',
  keywords: ['kanban boards', 'sprint planning'],
  createdAt: '2026-01-01T00:00:00Z',
};

const EMPTY_LIST = { primary: [], secondary: [], negative: [], quick_win: [], total: 0 };

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={['/dashboard/clients/client-1/keywords']}>
        <Routes>
          <Route path="/dashboard/clients/:clientId/keywords" element={<KeywordEditor />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>
  );
}

describe('KeywordEditor', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockKw.getKeywords.mockResolvedValue(EMPTY_LIST);
    mockClients.get.mockResolvedValue(PROFILE_CLIENT as never);
    mockClients.update.mockResolvedValue(PROFILE_CLIENT as never);
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    mockResearch.getClientHistory.mockResolvedValue({ results: [] } as any);
  });

  it('loads keywords for the routed client', async () => {
    renderPage();
    expect(screen.getByRole('heading', { name: /keyword editor/i })).toBeInTheDocument();
    await waitFor(() => expect(mockKw.getKeywords).toHaveBeenCalledWith('client-1'));
  });

  it('renders all four keyword-type tabs', async () => {
    renderPage();
    for (const label of ['Primary', 'Secondary', 'Negative', 'Quick Wins']) {
      expect(screen.getByRole('button', { name: new RegExp(label, 'i') })).toBeInTheDocument();
    }
    await waitFor(() => expect(mockKw.getKeywords).toHaveBeenCalled());
  });

  it('switches the active tab on click', async () => {
    renderPage();
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: /negative/i }));
    await waitFor(() => expect(screen.getByText(/to avoid/i)).toBeInTheDocument());
  });

  describe('accessible names on keyword-type tabs (#358)', () => {
    const PRIMARY_KW = {
      id: 7,
      clientId: 'client-1',
      keyword: 'project management software',
      keywordType: 'primary',
      source: 'manual',
      isActive: true,
    };

    it('names the add input and the icon-only add button after the tab', async () => {
      renderPage();
      const user = userEvent.setup();
      await user.click(screen.getByRole('button', { name: /^primary/i }));
      expect(
        await screen.findByRole('textbox', { name: 'Add primary keyword' }),
      ).toBeInTheDocument();
      // Codex review: the field's name matches its visible prompt (label-in-name, for
      // voice control), and the icon button has a different name so the two never collide.
      expect(screen.getByRole('button', { name: 'Save new primary keyword' })).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: 'Add primary keyword' })).not.toBeInTheDocument();
    });

    it('names the inline edit input after the keyword being edited', async () => {
      mockKw.getKeywords.mockResolvedValue({
        ...EMPTY_LIST,
        primary: [PRIMARY_KW],
        total: 1,
      } as never);
      renderPage();
      const user = userEvent.setup();
      await user.click(screen.getByRole('button', { name: /^primary/i }));
      await user.click(await screen.findByRole('button', { name: 'Edit keyword' }));
      expect(
        screen.getByRole('textbox', { name: 'Edit keyword project management software' }),
      ).toBeInTheDocument();
    });
  });

  describe('profile keywords (issue-029)', () => {
    it('shows the keywords stored on the client profile', async () => {
      renderPage();
      expect(await screen.findByText('kanban boards')).toBeInTheDocument();
      expect(screen.getByText('sprint planning')).toBeInTheDocument();
      expect(mockClients.get).toHaveBeenCalledWith('client-1');
      expect(screen.getByRole('button', { name: /^profile/i })).toHaveTextContent('2');
    });

    it('adds a keyword by writing the same client.keywords field', async () => {
      renderPage();
      const user = userEvent.setup();
      await screen.findByText('kanban boards');
      await user.type(screen.getByPlaceholderText(/add a profile keyword/i), 'remote teams{enter}');
      await waitFor(() =>
        expect(mockClients.update).toHaveBeenCalledWith('client-1', {
          keywords: ['kanban boards', 'sprint planning', 'remote teams'],
        }),
      );
    });

    it('rejects a keyword that differs only in case', async () => {
      renderPage();
      const user = userEvent.setup();
      await screen.findByText('kanban boards');
      await user.type(screen.getByPlaceholderText(/add a profile keyword/i), 'Kanban Boards{enter}');
      expect(await screen.findByText(/already in the list/i)).toBeInTheDocument();
      expect(mockClients.update).not.toHaveBeenCalled();
    });

    it('names the profile keyword input for screen readers (#358)', async () => {
      renderPage();
      await screen.findByText('kanban boards');
      expect(screen.getByRole('textbox', { name: 'Add a profile keyword' })).toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Save new profile keyword' })).toBeInTheDocument();
    });

    it('removes a keyword from the profile list', async () => {
      renderPage();
      const user = userEvent.setup();
      await screen.findByText('kanban boards');
      await user.click(screen.getByRole('button', { name: /remove kanban boards/i }));
      await waitFor(() =>
        expect(mockClients.update).toHaveBeenCalledWith('client-1', { keywords: ['sprint planning'] }),
      );
    });
  });
});
