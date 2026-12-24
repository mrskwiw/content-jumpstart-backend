/** Bug #341: a failed schedule load is an error + Retry, zero counts/empty copy absent, Export ICS disabled. */
import { toast } from 'sonner';
import { describe, it, expect, jest, beforeEach } from '@jest/globals';
import { screen, fireEvent } from '@testing-library/react';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import { serverError, rateLimited } from '@/__tests__/setup/httpErrors';
import Calendar from '../Calendar';
import { distributionApi } from '@/api/distribution';
import { downloadIcs } from '@/utils/ics';

jest.mock('sonner', () => ({ toast: { success: jest.fn(), info: jest.fn(), error: jest.fn() } }));
jest.mock('@/api/distribution', () => ({
  ...jest.requireActual('@/api/distribution'),
  distributionApi: { queue: jest.fn(), attachMedia: jest.fn() },
}));
jest.mock('@/utils/ics', () => ({ ...jest.requireActual('@/utils/ics'), downloadIcs: jest.fn() }));
jest.mock('@/api/deliverables', () => ({ deliverablesApi: { list: jest.fn().mockResolvedValue([]) } }));
jest.mock('@/api/clients', () => ({ clientsApi: { list: jest.fn().mockResolvedValue([]) } }));
jest.mock('@/api/projects', () => ({ projectsApi: { list: jest.fn().mockResolvedValue({ items: [], total: 0, page: 1, pageSize: 100, totalPages: 0 }) } }));
jest.mock('@/components/media/VisualComposer', () => ({ VisualComposer: () => <div>composer</div> }));

const queue = distributionApi.queue as jest.MockedFunction<typeof distributionApi.queue>;

describe('Calendar load failure (#341)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    window.history.replaceState(null, '', '/');
  });

  it('500: error + Retry, no "No upcoming events", Export ICS disabled; Retry reloads', async () => {
    queue.mockRejectedValueOnce(serverError()).mockResolvedValue([]);
    renderWithProviders(<Calendar />);
    expect(await screen.findByText(/couldn't load the posting schedule/i)).toBeInTheDocument();
    expect(screen.queryByText('No upcoming events')).not.toBeInTheDocument();
    const exportBtn = screen.getByRole('button', { name: /export ics/i });
    expect(exportBtn).toBeDisabled();
    fireEvent.click(exportBtn);
    expect(downloadIcs).not.toHaveBeenCalled();
    expect(toast.info).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: /retry/i }));
    expect(await screen.findByText('No upcoming events')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /export ics/i })).toBeEnabled();
  });

  it('429 with Retry-After: 30 says when to retry', async () => {
    queue.mockRejectedValue(rateLimited(30));
    renderWithProviders(<Calendar />);
    expect(await screen.findByText(/try again in 30 seconds/i)).toBeInTheDocument();
    expect(screen.queryByText('No upcoming events')).not.toBeInTheDocument();
  });
});
