import { screen } from '@testing-library/react';
import '@testing-library/jest-dom';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import ProjectDetail from '../ProjectDetail';
import * as projectsApi from '@/api/projects';
import * as clientsApi from '@/api/clients';
import * as postsApi from '@/api/posts';
import * as deliverablesApi from '@/api/deliverables';
import * as runsApi from '@/api/runs';

jest.mock('@/api/projects');
jest.mock('@/api/clients');
jest.mock('@/api/posts');
jest.mock('@/api/deliverables');
jest.mock('@/api/runs');
jest.mock('@/api/costs');

jest.mock('react-router-dom', () => {
  const actual = jest.requireActual('react-router-dom');
  return { ...actual, useParams: () => ({ projectId: 'proj-doesnotexist' }), useNavigate: () => jest.fn() };
});

describe('ProjectDetail for a missing project (issue-058)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    jest.mocked(clientsApi.clientsApi.list).mockResolvedValue([]);
    jest.mocked(postsApi.postsApi.list).mockResolvedValue({ items: [], total: 0 } as never);
    jest.mocked(deliverablesApi.deliverablesApi.list).mockResolvedValue([]);
    jest.mocked(runsApi.runsApi.list).mockResolvedValue([] as never);
  });

  it('says Project not found with a link back to Projects on a 404', async () => {
    jest.mocked(projectsApi.projectsApi.get).mockRejectedValue({ response: { status: 404 } });
    renderWithProviders(<ProjectDetail />);
    expect(await screen.findByText('Project not found')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /back to projects/i })).toHaveAttribute('href', '/dashboard/projects');
    expect(screen.queryByText(/failed to load project/i)).not.toBeInTheDocument();
  });

  it('keeps the refresh message for a real load failure', async () => {
    jest.mocked(projectsApi.projectsApi.get).mockRejectedValue({ response: { status: 500 } });
    renderWithProviders(<ProjectDetail />);
    expect(await screen.findByText(/failed to load project/i)).toBeInTheDocument();
    expect(screen.queryByText('Project not found')).not.toBeInTheDocument();
  });
});
