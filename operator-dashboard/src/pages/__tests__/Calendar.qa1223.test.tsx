/** QA-1223: Calendar Deadlines come from deliverables; Team hidden until it has data; view/date/filters in the URL. */
import { describe, it, expect, jest, beforeEach } from '@jest/globals';
import { screen, fireEvent, waitFor } from '@testing-library/react';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import Calendar from '../Calendar';
import { distributionApi } from '@/api/distribution';
import { deliverablesApi } from '@/api/deliverables';

jest.mock('sonner', () => ({ toast: { success: jest.fn(), info: jest.fn(), error: jest.fn() } }));
jest.mock('@/api/distribution', () => ({
  ...jest.requireActual('@/api/distribution'),
  distributionApi: { queue: jest.fn(), attachMedia: jest.fn() },
}));
jest.mock('@/api/deliverables', () => ({ deliverablesApi: { list: jest.fn() } }));
jest.mock('@/components/media/VisualComposer', () => ({ VisualComposer: () => <div>composer</div> }));

const d = (id: string, status: string) => ({
  id,
  projectId: 'p',
  clientId: 'c',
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
    (deliverablesApi.list as jest.Mock).mockImplementation(() =>
      Promise.resolve([d('d1', 'ready'), d('d2', 'ready'), d('d3', 'delivered')]),
    );
  });

  it('Deadlines counts the ready deliverables the Dashboard calls "Deliveries Due Today"', async () => {
    renderWithProviders(<Calendar />);
    const row = (await screen.findByText('Deadlines', { selector: 'span.text-sm' })).closest('div')!.parentElement!;
    await waitFor(() => expect(row.textContent).toMatch(/Deadlines\s*2/));
  });

  it('hides Team (chip and counter) while there are no team events', async () => {
    renderWithProviders(<Calendar />);
    await screen.findAllByText('Deadlines');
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
    expect(screen.getByRole('button', { name: /^deadlines$/i }).getAttribute('aria-pressed')).toBe('false');
  });
});
