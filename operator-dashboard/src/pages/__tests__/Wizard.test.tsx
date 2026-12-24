import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import Wizard from '@/pages/Wizard';
import { renderWithProviders } from '@/test-utils';
import { clientsApi } from '@/api/clients';
import { projectsApi } from '@/api/projects';

jest.mock('@/api/projects', () => ({
  projectsApi: {
    get: jest.fn().mockResolvedValue({
      id: 'p1',
      clientId: 'c1',
      name: 'Demo Project',
      status: 'qa',
      templates: ['t1'],
      platforms: ['linkedin'],
    }),
    create: jest.fn(),
    update: jest.fn().mockResolvedValue({ id: 'p1', clientId: 'c1', name: 'Demo Project' }),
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

jest.mock('@/api/runs', () => ({
  runsApi: {
    list: jest.fn().mockResolvedValue([]),
  },
}));

jest.mock('@/api/posts', () => ({
  postsApi: {
    // The component reads postsResponse.items (paginated shape), not a bare array.
    list: jest.fn().mockResolvedValue({
      items: [
        {
          id: 'post1',
          projectId: 'p1',
          runId: 'r1',
          content: 'foo',
          status: 'flagged',
          flags: ['too short', 'missing CTA'],
          createdAt: new Date().toISOString(),
        },
      ],
      total: 1,
      page: 1,
      pageSize: 500,
      totalPages: 1,
    }),
  },
}));

jest.mock('@/api/generator', () => ({
  generatorApi: {
    generateAll: jest.fn().mockResolvedValue({ id: 'run1', projectId: 'p1', startedAt: new Date().toISOString() }),
    regenerate: jest.fn().mockResolvedValue({ id: 'run2', projectId: 'p1', startedAt: new Date().toISOString() }),
    exportPackage: jest.fn().mockResolvedValue({
      id: 'd1',
      projectId: 'p1',
      clientId: 'c1',
      format: 'docx',
      path: 'outputs/doc.docx',
      createdAt: new Date().toISOString(),
      status: 'ready',
    }),
  },
}));

jest.mock('@/components/wizard/VisualsPanel', () => ({
  VisualsPanel: ({ onSkip }: { onSkip: () => void }) => (
    <div>
      <p>Visuals step</p>
      <button onClick={onSkip}>Skip visuals</button>
    </div>
  ),
}));

const WIZARD_STORAGE_KEY = 'wizard_state_v1';

describe('Wizard page', () => {
  afterEach(() => {
    localStorage.clear();
  });

  it('surfaces the flagged post count in the wizard status panel', async () => {
    const { wrapper } = renderWithProviders([
      { pathname: '/dashboard/wizard', state: { projectId: 'p1', clientId: 'c1' } },
    ]);
    render(<Wizard />, { wrapper });

    // Project + posts queries resolve and populate the always-visible status panel.
    // The labels ("Flagged:", "Generated:") live in a <strong> with the value in a
    // sibling text node, so assert against the containing paragraph's text content.
    await screen.findByText(/Demo Project/);
    await waitFor(() => {
      expect(screen.getByText('Flagged:').parentElement).toHaveTextContent('Flagged: 1');
    });
    expect(screen.getByText('Generated:').parentElement).toHaveTextContent('Generated: 1 posts');
  });

  it('Bug #250: persists the in-progress project to localStorage so it survives navigating away', async () => {
    const { wrapper } = renderWithProviders([
      { pathname: '/dashboard/wizard', state: { projectId: 'p1', clientId: 'c1' } },
    ]);
    render(<Wizard />, { wrapper });

    await screen.findByText(/Demo Project/);
    await waitFor(() => {
      const saved = localStorage.getItem(WIZARD_STORAGE_KEY);
      expect(saved).not.toBeNull();
      expect(JSON.parse(saved as string)).toMatchObject({ projectId: 'p1', clientId: 'c1' });
    });
  });

  it('Bug #250: resumes from persisted state when the wizard is opened with no navigation state', async () => {
    localStorage.setItem(
      WIZARD_STORAGE_KEY,
      JSON.stringify({
        projectId: 'p1',
        clientId: 'c1',
        activeStep: 'quality',
        maxReachedStep: 'quality',
        isCreatingNewClient: false,
        templateQuantities: {},
        includeResearch: false,
        totalPrice: 0,
        customTopics: [],
        targetPlatform: 'linkedin',
      })
    );

    const { wrapper } = renderWithProviders(['/dashboard/wizard']); // no location.state
    render(<Wizard />, { wrapper });

    // Resuming from storage means the project query fires for the persisted
    // projectId even though this navigation carried no state at all.
    await screen.findByText(/Demo Project/);
  });

  it('Codex review (branch diff against 4bcb4ab): never resumes into "creating new client" when a clientId was persisted', async () => {
    // Simulates the stale combo createClientMutation.onSuccess used to leave behind:
    // clientId set, isCreatingNewClient still true. Left uncorrected, the Profile
    // step would render an empty (unhydrated) form and re-create the client on save.
    localStorage.setItem(
      WIZARD_STORAGE_KEY,
      JSON.stringify({
        projectId: 'p1',
        clientId: 'c1',
        activeStep: 'profile',
        maxReachedStep: 'profile',
        isCreatingNewClient: true,
        templateQuantities: {},
        includeResearch: false,
        totalPrice: 0,
        customTopics: [],
        targetPlatform: 'linkedin',
      })
    );

    const { wrapper } = renderWithProviders(['/dashboard/wizard']); // no location.state
    render(<Wizard />, { wrapper });

    // The client-fetch query is gated on `!isCreatingNewClient` — it firing proves
    // resume normalized the flag to false and will hydrate clientBrief from it,
    // instead of leaving the form empty and heading back down the create-new path.
    await waitFor(() => {
      expect(clientsApi.get).toHaveBeenCalledWith('c1');
    });
  });

  it('MEDIA-WIZARD-01: has a Visuals step between Quality Gate and Export, and skipping goes to Export', async () => {
    localStorage.setItem(
      WIZARD_STORAGE_KEY,
      JSON.stringify({
        projectId: 'p1',
        clientId: 'c1',
        activeStep: 'visuals',
        maxReachedStep: 'visuals',
        isCreatingNewClient: false,
        templateQuantities: {},
        includeResearch: false,
        totalPrice: 0,
        customTopics: [],
        targetPlatform: 'linkedin',
      })
    );
    const { wrapper } = renderWithProviders(['/dashboard/wizard']);
    render(<Wizard />, { wrapper });

    const labels = screen.getAllByRole('button').map((b) => b.textContent ?? '');
    const quality = labels.findIndex((t) => /Quality Gate/.test(t));
    const visuals = labels.findIndex((t) => /Visuals/.test(t));
    const exportIdx = labels.findIndex((t) => /^.*Export$/.test(t));
    expect(quality).toBeGreaterThanOrEqual(0);
    expect(visuals).toBeGreaterThan(quality);
    expect(exportIdx).toBeGreaterThan(visuals);

    expect(await screen.findByText('Visuals step')).toBeInTheDocument();
    screen.getByRole('button', { name: /skip visuals/i }).click();
    await waitFor(() => expect(screen.queryByText('Visuals step')).not.toBeInTheDocument());
  });

  it('Bug #301: "Use Existing Client" shows an error + Retry when the clients list fails, not an empty dropdown', async () => {
    const rateLimited = Object.assign(new Error('Request failed with status code 429'), {
      response: { status: 429, headers: {}, data: { error: { retry_after: 60 } } },
    });
    jest
      .mocked(clientsApi.list)
      .mockRejectedValueOnce(rateLimited)
      .mockResolvedValue([]);
    const { wrapper } = renderWithProviders(['/dashboard/wizard']);
    render(<Wizard />, { wrapper });
    fireEvent.click(screen.getByRole('button', { name: 'Use Existing Client' }));

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(/couldn't load your clients/i);
    expect(alert).toHaveTextContent('Too many requests. Please try again in 1 minute.');

    const callsBeforeRetry = jest.mocked(clientsApi.list).mock.calls.length;
    fireEvent.click(screen.getByRole('button', { name: /retry/i }));
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument());
    expect(jest.mocked(clientsApi.list).mock.calls.length).toBe(callsBeforeRetry + 1);
  });
  describe('QA-1223 wizard context (issue-032 / issue-054)', () => {
    beforeEach(() => {
      jest.mocked(projectsApi.create).mockClear();
      jest.mocked(projectsApi.update).mockClear();
      jest.mocked(clientsApi.get).mockClear();
      jest.mocked(clientsApi.get).mockResolvedValue({ id: 'c1', name: 'Client c1' } as never);
    });

    it('issue-054: a ?clientId= query string preselects that client in "Use Existing Client" mode', async () => {
      const { wrapper } = renderWithProviders(['/dashboard/wizard?clientId=c1']);
      render(<Wizard />, { wrapper });

      await waitFor(() => expect(clientsApi.get).toHaveBeenCalledWith('c1'));
      expect(screen.queryByText(/a new client will be created/i)).not.toBeInTheDocument();
      expect(await screen.findByRole('button', { name: 'Continue to Research' })).toBeInTheDocument();
    });

    it('issue-054: a ?projectId= query string resumes that project and derives its client', async () => {
      const { wrapper } = renderWithProviders(['/dashboard/wizard?projectId=p1']);
      render(<Wizard />, { wrapper });

      await screen.findByText(/Demo Project/);
      await waitFor(() => expect(clientsApi.get).toHaveBeenCalledWith('c1'));
    });

    it('issue-054: a fresh client query string is not overridden by a stale persisted session', async () => {
      localStorage.setItem(
        WIZARD_STORAGE_KEY,
        JSON.stringify({ projectId: 'old', clientId: 'other', activeStep: 'quality', maxReachedStep: 'quality', isCreatingNewClient: false }),
      );
      const { wrapper } = renderWithProviders(['/dashboard/wizard?clientId=c1']);
      render(<Wizard />, { wrapper });

      await waitFor(() => expect(clientsApi.get).toHaveBeenCalledWith('c1'));
      expect(clientsApi.get).not.toHaveBeenCalledWith('other');
    });

    it('issue-032: saving again for the same client PATCHes the wizard project instead of POSTing a new one', async () => {
      localStorage.setItem(
        WIZARD_STORAGE_KEY,
        JSON.stringify({ projectId: 'p1', clientId: 'c1', activeStep: 'profile', maxReachedStep: 'profile', isCreatingNewClient: false }),
      );
      const { wrapper } = renderWithProviders(['/dashboard/wizard']);
      render(<Wizard />, { wrapper });

      fireEvent.click(await screen.findByRole('button', { name: 'Continue to Research' }));
      await waitFor(() => expect(projectsApi.update).toHaveBeenCalledWith('p1', expect.any(Object)));
      expect(projectsApi.create).not.toHaveBeenCalled();
    });

    it('issue-062: the research step explains the 5-keyword rule up front, before Skip Research is clicked', async () => {
      jest.mocked(clientsApi.get).mockResolvedValue({ id: 'c1', name: 'Client c1', keywords: ['a', 'b'] } as never);
      localStorage.setItem(
        WIZARD_STORAGE_KEY,
        JSON.stringify({ projectId: 'p1', clientId: 'c1', activeStep: 'research', maxReachedStep: 'research', isCreatingNewClient: false }),
      );
      const { wrapper } = renderWithProviders(['/dashboard/wizard']);
      render(<Wizard />, { wrapper });

      const note = await screen.findByTestId('keyword-requirement');
      expect(note).toHaveTextContent(/at least 5 keywords/i);
      expect(note).toHaveTextContent(/skip/i);
      expect(note).toHaveTextContent(/2 keywords/i);
    });

    it('issue-062: no keyword banner once the client has 5 keywords', async () => {
      jest.mocked(clientsApi.get).mockResolvedValue({ id: 'c1', name: 'Client c1', keywords: ['a', 'b', 'c', 'd', 'e'] } as never);
      localStorage.setItem(
        WIZARD_STORAGE_KEY,
        JSON.stringify({ projectId: 'p1', clientId: 'c1', activeStep: 'research', maxReachedStep: 'research', isCreatingNewClient: false }),
      );
      const { wrapper } = renderWithProviders(['/dashboard/wizard']);
      render(<Wizard />, { wrapper });

      await screen.findByText(/Demo Project/);
      await waitFor(() => expect(clientsApi.get).toHaveBeenCalled());
      expect(screen.queryByTestId('keyword-requirement')).not.toBeInTheDocument();
    });

    it('Create New Client sticks after a project is loaded (query-string project)', async () => {
      const { wrapper } = renderWithProviders(['/dashboard/wizard?projectId=p1']);
      render(<Wizard />, { wrapper });

      await screen.findByText(/Demo Project/);
      await waitFor(() => expect(clientsApi.get).toHaveBeenCalledWith('c1'));
      fireEvent.click(screen.getByRole('button', { name: 'Create New Client' }));

      expect(await screen.findByText(/a new client will be created/i)).toBeInTheDocument();
      // Let any follow-up renders / query refetches settle; the choice must not be undone.
      await new Promise((resolve) => setTimeout(resolve, 50));
      expect(screen.getByText(/a new client will be created/i)).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: 'Continue to Research' })).not.toBeInTheDocument();
      await waitFor(() => {
        const saved = JSON.parse(localStorage.getItem(WIZARD_STORAGE_KEY) ?? '{}');
        expect(saved.clientId ?? null).toBeNull();
        expect(saved.isCreatingNewClient).toBe(true);
      });
    });

    describe('reuse lookup error handling', () => {
      const seed = () => localStorage.setItem(
        WIZARD_STORAGE_KEY,
        JSON.stringify({ projectId: 'p1', clientId: 'c1', activeStep: 'profile', maxReachedStep: 'profile', isCreatingNewClient: false }),
      );
      // Called after the page has loaded, so the next projectsApi.get is the reuse lookup.
      const failLookupWith = (status: number) => {
        const get = jest.mocked(projectsApi.get);
        const ok = { id: 'p1', clientId: 'c1', name: 'Demo Project', status: 'qa', templates: ['t1'], platforms: ['linkedin'] } as never;
        get.mockReset();
        get.mockRejectedValueOnce({ response: { status } }); // reuse lookup
        get.mockResolvedValue(ok);
      };
      afterEach(() => {
        jest.mocked(projectsApi.get).mockReset();
        jest.mocked(projectsApi.get).mockResolvedValue({
          id: 'p1', clientId: 'c1', name: 'Demo Project', status: 'qa', templates: ['t1'], platforms: ['linkedin'],
        } as never);
      });

      it('404 on the reuse lookup falls through to POST', async () => {
        jest.mocked(projectsApi.create).mockResolvedValue({ id: 'p9', clientId: 'c1', name: 'x' } as never);
        seed();
        const { wrapper } = renderWithProviders(['/dashboard/wizard']);
        render(<Wizard />, { wrapper });
        const btn = await screen.findByRole('button', { name: 'Continue to Research' });
        await waitFor(() => expect(projectsApi.get).toHaveBeenCalled());
        failLookupWith(404);
        fireEvent.click(btn);
        await waitFor(() => expect(projectsApi.create).toHaveBeenCalled());
        expect(projectsApi.update).not.toHaveBeenCalled();
      });

      it('500 on the reuse lookup does not POST and shows a friendly error', async () => {
        seed();
        const { wrapper } = renderWithProviders(['/dashboard/wizard']);
        render(<Wizard />, { wrapper });
        const btn = await screen.findByRole('button', { name: 'Continue to Research' });
        await waitFor(() => expect(projectsApi.get).toHaveBeenCalled());
        failLookupWith(500);
        fireEvent.click(btn);
        const alert = await screen.findByTestId('project-save-error');
        expect(alert).toHaveTextContent(/server error/i);
        expect(projectsApi.create).not.toHaveBeenCalled();
        expect(projectsApi.update).not.toHaveBeenCalled();
      });
    });

    it('issue-032: a different client gets its own new project', async () => {
      jest.mocked(projectsApi.create).mockResolvedValue({ id: 'p2', clientId: 'c2', name: 'x' } as never);
      localStorage.setItem(
        WIZARD_STORAGE_KEY,
        JSON.stringify({ projectId: 'p1', clientId: 'c2', activeStep: 'profile', maxReachedStep: 'profile', isCreatingNewClient: false }),
      );
      const { wrapper } = renderWithProviders(['/dashboard/wizard']);
      render(<Wizard />, { wrapper });

      fireEvent.click(await screen.findByRole('button', { name: 'Continue to Research' }));
      await waitFor(() => expect(projectsApi.create).toHaveBeenCalled());
      expect(projectsApi.update).not.toHaveBeenCalled();
    });
  });
});
