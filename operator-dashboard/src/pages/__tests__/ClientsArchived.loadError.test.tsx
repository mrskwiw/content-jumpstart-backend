/** Bug #341: Show Archived with a failing archived list is an error + Retry, not "No archived clients". */
import { describe, it, expect, beforeEach } from '@jest/globals';
import { screen } from '@testing-library/react';
import { renderWithProviders, userEvent } from '@/__tests__/setup/test-utils';
import { serverError, rateLimited } from '@/__tests__/setup/httpErrors';
import Clients from '../Clients';
import { clientsApi } from '@/api/clients';
import { projectsApi } from '@/api/projects';

jest.mock('@/api/clients');
jest.mock('@/api/projects');
jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

const live = { id: 'c1', name: 'Live Co', email: 'l@x.com', createdAt: '2024-01-15T10:00:00Z' };
const archived = { id: 'c9', name: 'Old Co', email: 'o@x.com', createdAt: '2024-01-15T10:00:00Z' };

describe('Clients > Show Archived load failure (#341)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    (projectsApi.list as jest.Mock).mockResolvedValue({ items: [], total: 0, page: 1, pageSize: 100, totalPages: 1 });
  });

  it('500 on the archived list: error + Retry, no "No archived clients"; Retry shows them', async () => {
    (clientsApi.list as jest.Mock).mockImplementation((isArchived?: boolean) =>
      isArchived ? Promise.reject(serverError()) : Promise.resolve([live]),
    );
    const user = userEvent.setup();
    renderWithProviders(<Clients />);
    await user.click(await screen.findByRole('button', { name: /show archived/i }));
    expect(await screen.findByText(/couldn't load your clients/i)).toBeInTheDocument();
    expect(screen.queryByText('No archived clients')).not.toBeInTheDocument();

    (clientsApi.list as jest.Mock).mockImplementation((isArchived?: boolean) =>
      Promise.resolve(isArchived ? [archived] : [live]),
    );
    await user.click(screen.getByRole('button', { name: /retry/i }));
    expect(await screen.findByText('Old Co')).toBeInTheDocument();
  });

  it('429 with Retry-After: 30 says when to retry', async () => {
    (clientsApi.list as jest.Mock).mockImplementation((isArchived?: boolean) =>
      isArchived ? Promise.reject(rateLimited(30)) : Promise.resolve([live]),
    );
    const user = userEvent.setup();
    renderWithProviders(<Clients />);
    await user.click(await screen.findByRole('button', { name: /show archived/i }));
    expect(await screen.findByText(/try again in 30 seconds/i)).toBeInTheDocument();
    expect(screen.queryByText('No archived clients')).not.toBeInTheDocument();
  });
});
