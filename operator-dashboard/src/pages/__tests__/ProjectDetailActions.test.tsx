/**
 * Tests for the ProjectDetail header actions: Edit, Clone, Archive (BUGS #328).
 */
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import ProjectDetail from '../ProjectDetail';
import { projectsApi } from '@/api/projects';
import { clientsApi } from '@/api/clients';
import { postsApi } from '@/api/posts';
import { deliverablesApi } from '@/api/deliverables';
import { runsApi } from '@/api/runs';
import { cloneName } from '@/utils/projectActions';
import { toast } from 'sonner';

jest.mock('@/api/projects');
jest.mock('@/api/clients');
jest.mock('@/api/posts');
jest.mock('@/api/deliverables');
jest.mock('@/api/runs');
jest.mock('@/api/costs');
jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn(), info: jest.fn() } }));

const mockNavigate = jest.fn();
jest.mock('react-router-dom', () => ({
  ...jest.requireActual('react-router-dom'),
  useParams: () => ({ projectId: 'project-123' }),
  useNavigate: () => mockNavigate,
}));

const PROJECT = {
  id: 'project-123',
  clientId: 'client-1',
  name: 'Q1 Campaign',
  status: 'ready',
  templates: ['1', '2'],
  templateQuantities: { '1': 3, '2': 5 },
  numPosts: 8,
  platforms: ['linkedin', 'twitter'],
  targetPlatform: 'linkedin',
  tone: 'professional',
  createdAt: new Date().toISOString(),
};

describe('ProjectDetail header actions', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    jest.mocked(projectsApi.get).mockResolvedValue(PROJECT);
    jest.mocked(clientsApi.list).mockResolvedValue([]);
    jest.mocked(postsApi.list).mockResolvedValue({
      items: [],
      metadata: { total: 0 },
    } as unknown as Awaited<ReturnType<typeof postsApi.list>>);
    jest.mocked(deliverablesApi.list).mockResolvedValue([]);
    jest.mocked(runsApi.listByProject).mockResolvedValue([]);
  });

  it('Edit opens a dialog and PATCHes the new name', async () => {
    jest.mocked(projectsApi.update).mockResolvedValue({ ...PROJECT, name: 'Renamed Campaign' });
    renderWithProviders(<ProjectDetail />);
    await userEvent.click(await screen.findByRole('button', { name: /edit/i }));

    const input = await screen.findByLabelText('Project name');
    await userEvent.clear(input);
    await userEvent.type(input, 'Renamed Campaign');
    await userEvent.click(screen.getByRole('button', { name: /save changes/i }));

    await waitFor(() =>
      expect(projectsApi.update).toHaveBeenCalledWith(
        'project-123',
        expect.objectContaining({ name: 'Renamed Campaign', tone: 'professional' })
      )
    );
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Project updated'));
  });

  it('Clone creates a project with the same client, templates and platforms and navigates to it', async () => {
    jest.mocked(projectsApi.create).mockResolvedValue({ ...PROJECT, id: 'project-456', name: 'Copy of Q1 Campaign' });
    renderWithProviders(<ProjectDetail />);
    await userEvent.click(await screen.findByRole('button', { name: /clone/i }));

    await waitFor(() =>
      expect(projectsApi.create).toHaveBeenCalledWith(
        expect.objectContaining({
          clientId: 'client-1',
          name: 'Copy of Q1 Campaign',
          templates: ['1', '2'],
          templateQuantities: { 1: 3, 2: 5 },
          platforms: ['linkedin', 'twitter'],
          numPosts: 8,
        })
      )
    );
    await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith('/dashboard/projects/project-456'));
  });

  it('clone name is truncated to the name limit', () => {
    expect(cloneName('x'.repeat(255)).length).toBe(255);
    expect(cloneName('Q1')).toBe('Copy of Q1');
  });

  it('Clone shows a friendly rate-limit toast on 429', async () => {
    jest.mocked(projectsApi.create).mockRejectedValue({ response: { status: 429 } });
    renderWithProviders(<ProjectDetail />);
    await userEvent.click(await screen.findByRole('button', { name: /clone/i }));
    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith('Too many requests — try again shortly')
    );
    expect(mockNavigate).not.toHaveBeenCalled();
  });

  it('Archive asks for confirmation, then archives (status PATCH, no delete) and returns to the list', async () => {
    jest.mocked(projectsApi.update).mockResolvedValue({ ...PROJECT, status: 'archived' });
    renderWithProviders(<ProjectDetail />);
    await userEvent.click(await screen.findByRole('button', { name: /^archive$/i }));

    expect(projectsApi.update).not.toHaveBeenCalled();
    expect(await screen.findByText('Archive this project?')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: /archive project/i }));

    await waitFor(() =>
      expect(projectsApi.update).toHaveBeenCalledWith('project-123', { status: 'archived' })
    );
    await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith('/dashboard/projects'));
    expect(toast.success).toHaveBeenCalledWith('Project archived');
  });

  it('Archive Cancel does nothing', async () => {
    renderWithProviders(<ProjectDetail />);
    await userEvent.click(await screen.findByRole('button', { name: /^archive$/i }));
    await userEvent.click(await screen.findByRole('button', { name: /cancel/i }));
    expect(projectsApi.update).not.toHaveBeenCalled();
    expect(mockNavigate).not.toHaveBeenCalled();
  });

  it('Generate Report button is absent (no project-level report endpoint exists)', async () => {
    renderWithProviders(<ProjectDetail />);
    await screen.findByRole('button', { name: /edit/i });
    expect(screen.queryByRole('button', { name: /generate report/i })).not.toBeInTheDocument();
  });
});
