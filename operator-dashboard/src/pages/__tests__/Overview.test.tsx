/**
 * Smoke tests for Overview page
 */
import { describe, it, expect, jest } from '@jest/globals';
import { screen, waitFor, fireEvent } from '@testing-library/react';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import Overview from '../Overview';
import { projectsApi } from '@/api/projects';
import { clientsApi } from '@/api/clients';
import { deliverablesApi } from '@/api/deliverables';
import { runsApi } from '@/api/runs';

// Mock API modules
jest.mock('@/api/projects');
jest.mock('@/api/clients');
jest.mock('@/api/deliverables');
jest.mock('@/api/runs');
jest.mock('@/api/posts');

describe('Overview Page', () => {
  beforeEach(() => {
    jest.clearAllMocks();

    // Mock empty responses
    jest.mocked(projectsApi.list).mockResolvedValue({ items: [], total: 0, page: 1, pageSize: 10, totalPages: 0 });
    jest.mocked(clientsApi.list).mockResolvedValue([]);
  });

  it('derives its metrics from up to 100 projects, not the default page of 20 (BUGS #267)', () => {
    renderWithProviders(<Overview />);
    expect(projectsApi.list).toHaveBeenCalledWith({ page_size: 100 });
  });

  it('should render without crashing', () => {
    const { container } = renderWithProviders(<Overview />);
    expect(container).toBeInTheDocument();
  });

  it('should render overview header', () => {
    const { container } = renderWithProviders(<Overview />);
    expect(container).toHaveTextContent('Overview');
  });

  it('should render stat cards', () => {
    const { container } = renderWithProviders(<Overview />);
    // Should render metric cards
    const cards = container.querySelectorAll('[class*="rounded"]');
    expect(cards.length).toBeGreaterThan(0);
  });
});

describe('Overview Page - query failures (Bug #301)', () => {
  const rateLimited = Object.assign(new Error('Request failed with status code 429'), {
    response: {
      status: 429,
      headers: {},
      data: { error: { code: 'RATE_LIMIT_EXCEEDED', retry_after: 120 } },
    },
  });

  beforeEach(() => {
    jest.clearAllMocks();
    jest.mocked(clientsApi.list).mockResolvedValue([]);
    jest.mocked(deliverablesApi.list).mockResolvedValue([]);
    jest.mocked(runsApi.list).mockResolvedValue([]);
  });

  it('shows an error with Retry instead of zero stats when the projects query fails', async () => {
    jest.mocked(projectsApi.list).mockRejectedValue(rateLimited);
    renderWithProviders(<Overview />);

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(/couldn't load/i);
    expect(alert).toHaveTextContent('Too many requests. Please try again in 2 minutes.');

    const activeCard = screen.getByText('Active Projects', { selector: 'p' }).parentElement as HTMLElement;
    expect(activeCard).not.toHaveTextContent(/\b0\b/);
    expect(activeCard).toHaveTextContent('—');
    expect(screen.queryByText('No active projects')).not.toBeInTheDocument();
    expect(screen.queryByText('All caught up!')).not.toBeInTheDocument();
  });

  it('Retry refetches the failed query and renders real data once it succeeds', async () => {
    jest
      .mocked(projectsApi.list)
      .mockRejectedValueOnce(rateLimited)
      .mockResolvedValue({ items: [], total: 0, page: 1, pageSize: 10, totalPages: 0 });
    renderWithProviders(<Overview />);

    const retry = await screen.findByRole('button', { name: /retry/i });
    fireEvent.click(retry);

    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument());
    expect(projectsApi.list).toHaveBeenCalledTimes(2);
    const activeCard = screen.getByText('Active Projects', { selector: 'p' }).parentElement as HTMLElement;
    expect(activeCard).toHaveTextContent('0');
  });
});
