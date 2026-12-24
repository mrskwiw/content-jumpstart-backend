/** QA #341: ProjectDetail deliverable download reports failure with a toast, not alert(). */
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { toast } from 'sonner';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import ProjectDetail from '../ProjectDetail';
import { projectsApi } from '@/api/projects';
import { clientsApi } from '@/api/clients';
import { postsApi } from '@/api/posts';
import { deliverablesApi } from '@/api/deliverables';
import { runsApi } from '@/api/runs';
import { mockDeliverables } from '@/__tests__/setup/fixtures';
import { serverError } from '@/__tests__/setup/httpErrors';

jest.mock('@/api/projects');
jest.mock('@/api/clients');
jest.mock('@/api/posts');
jest.mock('@/api/deliverables');
jest.mock('@/api/runs');
jest.mock('@/api/costs');
jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn(), info: jest.fn() } }));
jest.mock('react-router-dom', () => ({
  ...jest.requireActual('react-router-dom'),
  useParams: () => ({ projectId: 'proj-1' }),
  useNavigate: () => jest.fn(),
}));

describe('ProjectDetail deliverable download (#341)', () => {
  it('a failed download toasts instead of alert()', async () => {
    const alertSpy = jest.spyOn(window, 'alert').mockImplementation(() => undefined);
    jest.mocked(projectsApi.get).mockResolvedValue({
      id: 'proj-1', clientId: 'c1', name: 'Q1', status: 'ready', templates: [], platforms: [],
      createdAt: new Date().toISOString(),
    } as never);
    jest.mocked(clientsApi.list).mockResolvedValue([]);
    jest.mocked(postsApi.list).mockResolvedValue({ items: [], metadata: { total: 0 } } as never);
    jest.mocked(runsApi.listByProject).mockResolvedValue([]);
    jest.mocked(deliverablesApi.list).mockResolvedValue([mockDeliverables[0]]);
    jest.mocked(deliverablesApi.download).mockRejectedValue(serverError());

    renderWithProviders(<ProjectDetail />);
    await userEvent.click(await screen.findByRole('button', { name: /^deliverables/i }));
    await userEvent.click(await screen.findByRole('button', { name: /download txt deliverable/i }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
    expect(alertSpy).not.toHaveBeenCalled();
    alertSpy.mockRestore();
  });
});
