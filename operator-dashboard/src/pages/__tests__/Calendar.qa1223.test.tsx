/** QA-1223: Calendar Ready to deliver come from deliverables; Team hidden until it has data; view/date/filters in the URL. */
import { describe, it, expect, jest, beforeEach } from '@jest/globals';
import { screen, fireEvent, waitFor } from '@testing-library/react';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import Calendar from '../Calendar';
import { distributionApi } from '@/api/distribution';
import { deliverablesApi } from '@/api/deliverables';
import { clientsApi } from '@/api/clients';
import { projectsApi } from '@/api/projects';

jest.mock('sonner', () => ({ toast: { success: jest.fn(), info: jest.fn(), error: jest.fn() } }));
jest.mock('@/api/distribution', () => ({
  ...jest.requireActual('@/api/distribution'),
  distributionApi: { queue: jest.fn(), attachMedia: jest.fn() },
}));
jest.mock('@/api/deliverables', () => ({ deliverablesApi: { list: jest.fn() } }));
jest.mock('@/api/clients', () => ({ clientsApi: { list: jest.fn() } }));
jest.mock('@/api/projects', () => ({ projectsApi: { list: jest.fn() } }));
jest.mock('@/components/media/VisualComposer', () => ({ VisualComposer: () => <div>composer</div> }));

const d = (id: string, status: string, projectId = 'p', clientId = 'c') => ({
  id,
  projectId,
  clientId,
  format: 'docx',
  path: 'x',
  createdAt: '2026-12-01T10:00:00Z',
  status,
});

describe('Calendar (QA-1223)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    window.history.replaceState(null, '', '/');
    (distributionApi.queue as jest.Mock).mockImplementation(() => Promise.resolve([]));
    (clientsApi.list as jest.Mock).mockImplementation(() => Promise.resolve([{ id: 'c', name: 'Acme Co' }]));
    (projectsApi.list as jest.Mock).mockImplementation(() =>
      Promise.resolve({ items: [{ id: 'p', name: 'Spring Launch' }], total: 1, page: 1, pageSize: 100, totalPages: 1 }),
    );
    (deliverablesApi.list as jest.Mock).mockImplementation(() =>
      Promise.resolve([d('d1', 'ready'), d('d2', 'ready'), d('d3', 'delivered')]),
    );
  });

  it('Ready to deliver counts the ready deliverables the Dashboard calls "Deliveries Due Today"', async () => {
    renderWithProviders(<Calendar />);
    const row = (await screen.findByText('Ready to deliver', { selector: 'span.text-sm' })).closest('div')!.parentElement!;
    await waitFor(() => expect(row.textContent).toMatch(/Ready to deliver\s*2/));
  });

  it('hides Team (chip and counter) while there are no team events', async () => {
    renderWithProviders(<Calendar />);
    await screen.findAllByText('Ready to deliver');
    expect(screen.queryByRole('button', { name: /^team$/i })).toBeNull();
    expect(screen.queryByText('Team Events')).toBeNull();
  });

  it('keeps view, month and filters in the URL', async () => {
    renderWithProviders(<Calendar />);
    fireEvent.click(await screen.findByRole('button', { name: /^list view$/i }));
    expect(window.location.search).toContain('view=list');
    fireEvent.click(screen.getByRole('button', { name: /next month/i }));
    expect(window.location.search).toMatch(/date=\d{4}-\d{2}-\d{2}/);
    fireEvent.click(screen.getByRole('button', { name: /^posts$/i }));
    expect(decodeURIComponent(window.location.search)).toContain('types=deadline');
  });

  it('restores view and month from the URL on load', async () => {
    window.history.replaceState(null, '', '/?view=week&date=2027-03-10&types=post');
    renderWithProviders(<Calendar />);
    expect(await screen.findByText(/Mar 7 – Mar 13, 2027/)).toBeTruthy();
    expect(screen.getByRole('button', { name: /^week view$/i }).getAttribute('aria-pressed')).toBe('true');
    expect(screen.getByRole('button', { name: /^ready to deliver$/i }).getAttribute('aria-pressed')).toBe('false');
  });

  it('ready deliverables show a date only (no fake time) and name the client and project', async () => {
    window.history.replaceState(null, '', '/?view=list');
    renderWithProviders(<Calendar />);
    const titles = await screen.findAllByRole('heading', { name: /Acme Co.*Spring Launch/ });
    expect(titles).toHaveLength(2);
    expect(screen.queryByText(/12:00\s*AM/)).toBeNull();
    expect(screen.queryByText(/Deadlines/)).toBeNull();
    expect(screen.getAllByText(/ready to deliver/i).length).toBeGreaterThan(0);
  });
});
