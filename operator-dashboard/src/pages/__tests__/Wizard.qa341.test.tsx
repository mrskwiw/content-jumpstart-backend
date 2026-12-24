/** QA #341: Wizard Save Profile reports failure with a toast (no alert) and never double-submits. */
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { toast } from 'sonner';
import Wizard from '@/pages/Wizard';
import { renderWithProviders } from '@/test-utils';
import { clientsApi } from '@/api/clients';
import { projectsApi } from '@/api/projects';
import { serverError, rateLimited } from '@/__tests__/setup/httpErrors';

jest.mock('sonner', () => ({ toast: Object.assign(jest.fn(), { success: jest.fn(), error: jest.fn() }) }));
jest.mock('@/api/projects', () => ({
  projectsApi: {
    get: jest.fn().mockResolvedValue({ id: 'p1', clientId: 'c1', name: 'Demo', status: 'qa', templates: [], platforms: [] }),
    create: jest.fn(),
    update: jest.fn(),
  },
}));
jest.mock('@/api/clients', () => ({
  clientsApi: {
    list: jest.fn().mockResolvedValue([]),
    get: jest.fn().mockResolvedValue({ id: 'c1', name: 'Client c1' }),
    create: jest.fn(),
    update: jest.fn(),
  },
}));
jest.mock('@/api/runs', () => ({ runsApi: { list: jest.fn().mockResolvedValue([]), listByProject: jest.fn().mockResolvedValue([]) } }));
jest.mock('@/api/posts', () => ({
  postsApi: { list: jest.fn().mockResolvedValue({ items: [], total: 0, page: 1, pageSize: 500, totalPages: 0 }) },
}));
jest.mock('@/api/generator', () => ({ generatorApi: {} }));
jest.mock('@/components/wizard/ClientProfilePanel', () => ({
  ClientProfilePanel: ({ onSave }: { onSave: (b: unknown) => Promise<void> }) => (
    <button
      onClick={() =>
        void onSave({ companyName: 'Acme', businessDescription: 'd', idealCustomer: 'i', platforms: [] }).catch(() => undefined)
      }
    >
      Save Profile
    </button>
  ),
}));

const KEY = 'wizard_state_v1';
const seed = () =>
  localStorage.setItem(
    KEY,
    JSON.stringify({ projectId: 'p1', clientId: 'c1', activeStep: 'profile', maxReachedStep: 'profile', isCreatingNewClient: false }),
  );

function renderWizard() {
  const { wrapper } = renderWithProviders(['/dashboard/wizard']);
  render(<Wizard />, { wrapper });
}

describe('Wizard Save Profile (#341)', () => {
  let alertSpy: jest.SpyInstance;
  beforeEach(() => {
    jest.clearAllMocks();
    alertSpy = jest.spyOn(window, 'alert').mockImplementation(() => undefined);
    seed();
  });
  afterEach(() => {
    alertSpy.mockRestore();
    localStorage.clear();
  });

  it('a 500 on the client update toasts a friendly error (no alert) and Save is usable again', async () => {
    jest.mocked(clientsApi.update).mockRejectedValue(serverError());
    renderWizard();
    fireEvent.click(await screen.findByRole('button', { name: 'Save Profile' }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
    expect(alertSpy).not.toHaveBeenCalled();
    expect(String(jest.mocked(toast.error).mock.calls[0][0])).not.toMatch(/status code|console/i);
    expect(projectsApi.create).not.toHaveBeenCalled();
  });

  it('a 429 says when to retry', async () => {
    jest.mocked(clientsApi.update).mockRejectedValue(rateLimited(20));
    renderWizard();
    fireEvent.click(await screen.findByRole('button', { name: 'Save Profile' }));
    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect(String(jest.mocked(toast.error).mock.calls[0][0])).toMatch(/try again in 20 seconds/i);
  });

  it('a failed project save toasts that the client was saved; the inline error stays the detail', async () => {
    jest.mocked(clientsApi.update).mockResolvedValue({ id: 'c1' } as never);
    jest.mocked(projectsApi.get).mockRejectedValueOnce(serverError());
    renderWizard();
    const btn = await screen.findByRole('button', { name: 'Save Profile' });
    await waitFor(() => expect(projectsApi.get).toHaveBeenCalled());
    jest.mocked(projectsApi.get).mockRejectedValue(serverError());
    fireEvent.click(btn);
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
    expect(String(jest.mocked(toast.error).mock.calls[0][0])).toMatch(/client was saved/i);
    expect(alertSpy).not.toHaveBeenCalled();
    expect(await screen.findByTestId('project-save-error')).toBeInTheDocument();
  });

  it('double-click saves once', async () => {
    jest.mocked(clientsApi.update).mockResolvedValue({ id: 'c1' } as never);
    jest.mocked(projectsApi.update).mockResolvedValue({ id: 'p1', clientId: 'c1', name: 'x' } as never);
    renderWizard();
    const btn = await screen.findByRole('button', { name: 'Save Profile' });
    fireEvent.click(btn);
    fireEvent.click(btn);
    await waitFor(() => expect(clientsApi.update).toHaveBeenCalledTimes(1));
  });
});

jest.mock('@/components/wizard/TemplateQuantitySelector', () => ({
  TemplateQuantitySelector: ({ initialQuantities }: { initialQuantities: Record<number, number> }) => (
    <div data-testid="tqs">{JSON.stringify(initialQuantities)}</div>
  ),
}));

describe('Wizard template preselection from the Template Library (QA-1223)', () => {
  afterEach(() => localStorage.clear());

  it('?template=7 preselects that template on the Templates step', async () => {
    localStorage.setItem(
      KEY,
      JSON.stringify({ projectId: 'p1', clientId: 'c1', activeStep: 'templates', maxReachedStep: 'templates', isCreatingNewClient: false }),
    );
    const { wrapper } = renderWithProviders(['/dashboard/wizard?template=7']);
    render(<Wizard />, { wrapper });
    expect((await screen.findByTestId('tqs')).textContent).toBe('{"7":1}');
  });

  it('Use in Wizard (no saved wizard state) opens on the Templates step with the template selected', async () => {
    localStorage.clear();
    const { wrapper } = renderWithProviders(['/dashboard/wizard?template=7']);
    render(<Wizard />, { wrapper });
    expect((await screen.findByTestId('tqs')).textContent).toBe('{"7":1}');
  });

  it('Use in Wizard overrides a saved Profile step', async () => {
    localStorage.setItem(
      KEY,
      JSON.stringify({ projectId: 'p1', clientId: 'c1', activeStep: 'profile', maxReachedStep: 'profile', isCreatingNewClient: false }),
    );
    const { wrapper } = renderWithProviders(['/dashboard/wizard?template=7']);
    render(<Wizard />, { wrapper });
    expect((await screen.findByTestId('tqs')).textContent).toBe('{"7":1}');
  });
});
