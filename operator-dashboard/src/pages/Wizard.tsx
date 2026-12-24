import { useState, useEffect, useCallback, useRef } from 'react';
import { useLocation, useSearchParams } from 'react-router-dom';
import { useQuery, useQueryClient, useMutation } from '@tanstack/react-query';
import { WizardStepper } from '@/components/wizard/WizardStepper';
import { ClientProfilePanel } from '@/components/wizard/ClientProfilePanel';
import { ResearchPanel } from '@/components/wizard/ResearchPanel';
import { TemplateQuantitySelector } from '@/components/wizard/TemplateQuantitySelector';
import { GenerationPanel } from '@/components/wizard/GenerationPanel';
import { QualityGatePanel } from '@/components/wizard/QualityGatePanel';
import { ExportPanel } from '@/components/wizard/ExportPanel';
import { VisualsPanel } from '@/components/wizard/VisualsPanel';
import type { ImagePostsChoice } from '@/components/wizard/ImagePostsSelector';
import { PendingImagePosts } from '@/components/wizard/PendingImagePosts';
import { postsApi } from '@/api/posts';
import { runsApi } from '@/api/runs';
import { projectsApi } from '@/api/projects';
import { clientsApi, type CreateClientInput, type UpdateClientInput } from '@/api/clients';
import type { ClientBrief, PostDraft, Platform, Project, Run } from '@/types/domain';
import { getHttpStatus } from '@/api/errors';
import type { CreateProjectInput } from '@/api/projects';
import type { PaginatedResponse } from '@/types/pagination';
import { Button, Card, CardContent, QueryErrorState, Select, SelectTrigger, SelectValue, SelectContent, SelectItem } from '@/components/ui';
import { getApiErrorMessage } from '@/utils/apiError';
import { toast } from 'sonner';
import { failureMessage } from '@/utils/mutationError';
import { LoadingSpinner } from '@/components/ui/LoadingSpinner';
import { SUBSCRIPTION_CREDIT_RATE_USD } from '@/config/pricing';

type StepKey = 'profile' | 'research' | 'templates' | 'quality' | 'visuals' | 'export';

const steps: { key: StepKey; label: string }[] = [
  { key: 'profile', label: 'Client Profile' },
  { key: 'research', label: 'Research' },
  { key: 'templates', label: 'Templates' },
  { key: 'quality', label: 'Quality Gate' },
  { key: 'visuals', label: 'Visuals' },
  { key: 'export', label: 'Export' },
];

const STEP_KEYS = new Set<StepKey>(steps.map((s) => s.key));
const isStepKey = (v: unknown): v is StepKey => typeof v === 'string' && STEP_KEYS.has(v as StepKey);

// Bug #250: wizard step progress used to live only in React state — navigating
// away (even accidentally) lost the in-progress project with no way back short
// of the URL's location.state, which a reload or a fresh nav link doesn't carry.
// `wizard_state_v1` persists the resumable slice of wizard state to localStorage.
const STORAGE_KEY = 'wizard_state_v1';

interface PersistedWizardState {
  projectId: string | null;
  clientId: string | null;
  activeStep: StepKey;
  maxReachedStep: StepKey;
  isCreatingNewClient: boolean;
  templateQuantities: Record<number, number>;
  includeResearch: boolean;
  totalPrice: number;
  customTopics: string[];
  targetPlatform: string;
  imagePosts: ImagePostsChoice;
}

/** A restored image-posts choice, or none (a corrupt or pre-MEDIA-WIZARD-02 save). */
function readImagePosts(raw: unknown): ImagePostsChoice {
  const v = raw as Partial<ImagePostsChoice> | null | undefined;
  const count = typeof v?.count === 'number' && Number.isFinite(v.count) ? Math.max(0, Math.floor(v.count)) : 0;
  return { count, captions: v?.captions !== false };
}

function readPersistedWizardState(): PersistedWizardState | null {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<PersistedWizardState>;
    if (!parsed.projectId) return null; // nothing to resume without a real project
    return {
      projectId: parsed.projectId,
      clientId: parsed.clientId ?? null,
      activeStep: isStepKey(parsed.activeStep) ? parsed.activeStep : 'profile',
      maxReachedStep: isStepKey(parsed.maxReachedStep) ? parsed.maxReachedStep : 'profile',
      // A persisted clientId means a client was already created for this project —
      // never resume into "creating new" (would re-run createClientMutation and
      // duplicate the client/project on the next Profile save).
      isCreatingNewClient: parsed.clientId ? false : (parsed.isCreatingNewClient ?? false),
      templateQuantities: parsed.templateQuantities ?? {},
      includeResearch: parsed.includeResearch ?? false,
      totalPrice: parsed.totalPrice ?? 0,
      customTopics: parsed.customTopics ?? [],
      targetPlatform: parsed.targetPlatform ?? 'generic',
      imagePosts: readImagePosts(parsed.imagePosts),
    };
  } catch {
    return null; // corrupt/unavailable storage — fall back to a fresh wizard
  }
}

/** The later of two steps in wizard order (an unset step counts as the first). */
function furthestStep(a: StepKey | undefined, b: StepKey): StepKey {
  const idx = (k: StepKey | undefined) => (k ? steps.findIndex((s) => s.key === k) : 0);
  return idx(a) >= idx(b) ? (a ?? b) : b;
}

export default function Wizard() {
  const location = useLocation();
  const qc = useQueryClient();

  // Explicit navigation context (e.g. "New Project" from a client page) always wins;
  // otherwise resume whatever was last persisted so leaving the wizard mid-flow
  // (reload, back button, a bare /dashboard/wizard link) doesn't strand the project.
  // Context travels in the query string (?clientId= / ?projectId=) so it survives a
  // reload and a shared link; router state is still read for older callers.
  const [searchParams] = useSearchParams();
  const navState = (location.state as { projectId?: string; clientId?: string } | null) ?? null;
  const navProjectId = searchParams.get('projectId') ?? navState?.projectId ?? null;
  const navClientId = searchParams.get('clientId') ?? navState?.clientId ?? null;
  const hasNavContext = !!(navProjectId || navClientId);
  const [persisted] = useState(() => (hasNavContext ? null : readPersistedWizardState()));

  const [projectId, setProjectId] = useState<string | null>(navProjectId ?? persisted?.projectId ?? null);
  const [clientId, setClientId] = useState<string | null>(navClientId ?? persisted?.clientId ?? null);

  // `?template=<id>` ("Use in Wizard" on the Template Library) lands on the Templates step.
  const templateParam = Number(searchParams.get('template'));
  const startOnTemplates = Number.isInteger(templateParam) && templateParam > 0;

  const [activeStep, setActiveStep] = useState<StepKey>(startOnTemplates ? 'templates' : persisted?.activeStep ?? 'profile');
  const [maxReachedStep, setMaxReachedStep] = useState<StepKey>(
    startOnTemplates ? furthestStep(persisted?.maxReachedStep, 'templates') : persisted?.maxReachedStep ?? 'profile',
  );
  const [clientBrief, setClientBrief] = useState<ClientBrief | null>(null);
  const [selectedTemplates] = useState<number[]>([]);
  const [showKeywordError, setShowKeywordError] = useState(false);
  const [isCreatingNewClient, setIsCreatingNewClient] = useState<boolean>(
    hasNavContext ? false : persisted ? persisted.isCreatingNewClient : true,
  );

  // Template quantities state (new pricing model)
  // `?template=<id>` comes from the Template Library's "Use in Wizard": start that template
  // at one post unless a saved choice already has a quantity for it.
  const preselectedTemplateId = Number(searchParams.get('template'));
  const [templateQuantities, setTemplateQuantities] = useState<Record<number, number>>(() => {
    const saved = persisted?.templateQuantities ?? {};
    if (Number.isInteger(preselectedTemplateId) && preselectedTemplateId > 0 && !(preselectedTemplateId in saved)) {
      return { ...saved, [preselectedTemplateId]: 1 };
    }
    return saved;
  });
  const [includeResearch, setIncludeResearch] = useState<boolean>(persisted?.includeResearch ?? false);
  const [totalPrice, setTotalPrice] = useState<number>(persisted?.totalPrice ?? 0);
  const [customTopics, setCustomTopics] = useState<string[]>(persisted?.customTopics ?? []);  // NEW: topic override for generation
  const [targetPlatform, setTargetPlatform] = useState<string>(persisted?.targetPlatform ?? 'generic');  // NEW: target platform for generation
  // MEDIA-WIZARD-02: image posts chosen on the templates page.
  const [imagePosts, setImagePosts] = useState<ImagePostsChoice>(persisted?.imagePosts ?? { count: 0, captions: true });

  // Persist the resumable slice on every change. Gated on projectId so we never
  // write (or overwrite a real in-progress session with) an empty fresh-wizard state.
  useEffect(() => {
    if (!projectId) return;
    const toSave: PersistedWizardState = {
      projectId,
      clientId,
      activeStep,
      maxReachedStep,
      isCreatingNewClient,
      templateQuantities,
      includeResearch,
      totalPrice,
      customTopics,
      targetPlatform,
      imagePosts,
    };
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(toSave));
    } catch {
      // best-effort — private browsing / storage full / disabled: resuming just won't work
    }
  }, [
    projectId,
    clientId,
    activeStep,
    maxReachedStep,
    isCreatingNewClient,
    templateQuantities,
    includeResearch,
    totalPrice,
    customTopics,
    targetPlatform,
    imagePosts,
  ]);


  // Query to list existing clients
  const existingClientsQuery = useQuery({
    queryKey: ['clients'],
    queryFn: () => clientsApi.list(),
  });
  const existingClients = existingClientsQuery.data;

  // Query to fetch selected client's data
  const { data: selectedClient } = useQuery({
    queryKey: ['client', clientId],
    queryFn: () => clientsApi.get(clientId!),
    enabled: !!clientId && !isCreatingNewClient,
  });

  // Mutation to create client
  const createClientMutation = useMutation({
    mutationFn: (data: CreateClientInput) => clientsApi.create(data),
    onSuccess: (data) => {
      setClientId(data.id);
      // Keep clientId/isCreatingNewClient consistent going forward — otherwise a
      // later resume (localStorage) restores "creating new" alongside a real
      // clientId and re-creates the client on the next Profile save.
      setIsCreatingNewClient(false);
      qc.invalidateQueries({ queryKey: ['clients'] });
    },
  });

  // Mutation to update client
  const updateClientMutation = useMutation({
    mutationFn: (data: { id: string } & UpdateClientInput) => {
      const { id, ...updateData } = data;
      return clientsApi.update(id, updateData);
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['clients'] });
      qc.invalidateQueries({ queryKey: ['client', clientId] });
    },
  });

  // Mutation to save the wizard's project. The wizard owns ONE project per client:
  // when a project for this same client already exists (second Save Profile,
  // re-selecting the client, resuming) it is PATCHed instead of POSTing a duplicate.
  const createProjectMutation = useMutation({
    mutationFn: async (data: CreateProjectInput) => {
      // Only a 404 means "no such project, create one". Any other failure (network, 5xx,
      // 403, 429) must stop the save, or a transient error would POST a duplicate project.
      let existing: Project | null = null;
      if (projectId) {
        try {
          existing = await projectsApi.get(projectId);
        } catch (error: unknown) {
          if (getHttpStatus(error) !== 404) throw error;
        }
      }
      if (existing && existing.clientId === data.clientId) {
        return projectsApi.update(existing.id, {
          name: data.name,
          platforms: data.platforms,
          tone: data.tone,
        });
      }
      return projectsApi.create(data);
    },
    onSuccess: (data) => {
      setProjectId(data.id);
      qc.invalidateQueries({ queryKey: ['project', data.id] });
      qc.invalidateQueries({ queryKey: ['projects'] });
    },
  });

  const { data: project } = useQuery({
    queryKey: ['project', projectId],
    queryFn: () => projectsApi.get(projectId!),
    enabled: !!projectId,
  });

  // A project opened without a client (?projectId=, "Open Wizard" on a project row)
  // takes its client from the project, so the profile is preselected, not blank.
  // (Adjusted during render, React's documented pattern for state derived from data.)
  // Done once per loaded project (keyed on its id), not every render: otherwise it would
  // undo a later "Create New Client" click, which clears clientId while the project stays loaded.
  const [syncedProjectId, setSyncedProjectId] = useState<string | null>(null);
  if (project && project.id !== syncedProjectId) {
    setSyncedProjectId(project.id);
    if (!clientId && project.clientId) {
      setClientId(project.clientId);
      setIsCreatingNewClient(false);
    }
  }

  const { data: runs } = useQuery({
    queryKey: ['runs', { projectId }],
    queryFn: () => runsApi.listByProject(projectId!),
    enabled: !!projectId,
  });

  const { data: postsResponse, refetch: refetchPosts } = useQuery<PaginatedResponse<PostDraft>>({
    queryKey: ['posts', { projectId }],
    queryFn: () => postsApi.list({ projectId: projectId!, page_size: 500 }),
    enabled: !!projectId,
    staleTime: 0,
    gcTime: 0, // Disable caching entirely
  });

  // Extract posts from paginated response (Week 3 optimization)
  const posts = postsResponse?.items ?? [];
  const flagged = posts.filter((p) => p.status === 'flagged' || (p.flags && p.flags.length > 0));
  // Track if generation has completed so quality gate shows immediately
  const [generationCompleted, setGenerationCompleted] = useState(false);
  const [generationFailed, setGenerationFailed] = useState(false);
  const [postPollTimedOut, setPostPollTimedOut] = useState(false);
  const qcRef = useRef(qc);
  useEffect(() => { qcRef.current = qc; }, [qc]);
  const refetchPostsRef = useRef(refetchPosts);
  useEffect(() => { refetchPostsRef.current = refetchPosts; }, [refetchPosts]);

  // Poll for posts every 2s after generation completes until they arrive.
  // Use a short timeout for known failures (posts won't appear); 5-min cap for success.
  useEffect(() => {
    if (!generationCompleted || posts.length > 0) return;
    // Legit external sync: this effect subscribes to an external polling loop
    // (setInterval refetch). Resetting the timed-out flag is part of (re)starting
    // that subscription for a new generation cycle, not a derived-render value.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setPostPollTimedOut(false);
    const interval = setInterval(() => { refetchPostsRef.current(); }, 2000);
    const timeoutMs = generationFailed ? 15 * 1000 : 5 * 60 * 1000;
    const timeout = setTimeout(() => {
      clearInterval(interval);
      setPostPollTimedOut(true);
    }, timeoutMs);
    return () => { clearInterval(interval); clearTimeout(timeout); };
  }, [generationCompleted, generationFailed, posts.length]);
  const handleGenerationStarted = useCallback((run: Run) => {
    if (run.status === 'failed') setGenerationFailed(true);
    setGenerationCompleted(true);
    qcRef.current.invalidateQueries({ queryKey: ['runs', { projectId }] });
    refetchPostsRef.current();
  }, [projectId]);

  // Populate form with selected client's data when loading existing client
  useEffect(() => {
    if (selectedClient && !isCreatingNewClient) {
      // SECURITY FIX: Check if update is needed to prevent unnecessary re-renders (TR-017)
      const needsUpdate =
        clientBrief?.companyName !== selectedClient.name ||
        clientBrief?.businessDescription !== (selectedClient.businessDescription || '') ||
        clientBrief?.idealCustomer !== (selectedClient.idealCustomer || '');

      if (needsUpdate) {
        // Legit external sync: hydrate the editable local form state (clientBrief)
        // from server-fetched query data (selectedClient) when loading an existing
        // client. clientBrief is subsequently user-editable, so this can't be a
        // derived useMemo; the needsUpdate guard prevents render loops.
        // eslint-disable-next-line react-hooks/set-state-in-effect
        setClientBrief({
          companyName: selectedClient.name,
          businessDescription: selectedClient.businessDescription || '',
          idealCustomer: selectedClient.idealCustomer || '',
          mainProblemSolved: selectedClient.mainProblemSolved || '',
          tonePreference: selectedClient.tonePreference || 'professional',
          platforms: (selectedClient.platforms || []) as Platform[],
          customerPainPoints: selectedClient.customerPainPoints || [],
          customerQuestions: selectedClient.customerQuestions || [],
          industry: selectedClient.industry || '',
          location: selectedClient.location || '',
          keywords: selectedClient.keywords || [],
          competitors: selectedClient.competitors || [],
          founderName: selectedClient.founderName || '',
          brandPersonality: selectedClient.brandPersonality || [],
          toneToAvoid: selectedClient.toneToAvoid || '',
          dataUsage: selectedClient.dataUsage || '',
          stories: selectedClient.stories || [],
          misconceptions: selectedClient.misconceptions || [],
          measurableResults: selectedClient.measurableResults || '',
          postingFrequency: selectedClient.postingFrequency || '',
          mainCta: selectedClient.mainCta || '',
          keyPhrases: selectedClient.keyPhrases || [],
        });
      }
    }
  }, [selectedClient, isCreatingNewClient, clientBrief]);

  // Helper to advance to a step (updates maxReachedStep if moving forward)
  const advanceToStep = (targetStep: StepKey) => {
    const stepIndex = (key: StepKey) => steps.findIndex(s => s.key === key);
    const targetIndex = stepIndex(targetStep);
    const maxIndex = stepIndex(maxReachedStep);

    // Update maxReachedStep if we're advancing to a new step
    if (targetIndex > maxIndex) {
      setMaxReachedStep(targetStep);
    }

    setActiveStep(targetStep);
  };

  // Handler for stepper clicks - only allow navigation to reached steps
  const handleStepperClick = (targetStep: StepKey) => {
    const stepIndex = (key: StepKey) => steps.findIndex(s => s.key === key);
    const targetIndex = stepIndex(targetStep);
    const maxIndex = stepIndex(maxReachedStep);

    // Only allow clicking on steps we've already reached
    if (targetIndex <= maxIndex) {
      setActiveStep(targetStep);
    }
  };

  const keywordList = clientBrief?.keywords ?? selectedClient?.keywords;
  const keywordsKnown = keywordList !== undefined;
  const keywordCount = keywordList?.length ?? 0;

  // Validates keyword count before advancing to the templates step.
  // Falls back to selectedClient.keywords in case clientBrief hasn't been
  // hydrated yet (existing-client path: populated asynchronously via useEffect).
  const handleAdvanceToTemplates = () => {
    if (keywordCount < 5) {
      setShowKeywordError(true);
      return;
    }
    setShowKeywordError(false);
    advanceToStep('templates');
  };

  // Synchronous guard: a save's pending state flips a tick after the click, so a fast double
  // click would otherwise create the client twice.
  const saveInFlight = useRef(false);
  const saveProfileOnce = async (brief: ClientBrief): Promise<void> => {
    if (saveInFlight.current) return;
    saveInFlight.current = true;
    try {
      await handleSaveProfile(brief);
    } finally {
      saveInFlight.current = false;
    }
  };

  // Handler for saving client profile
  const handleSaveProfile = async (brief: ClientBrief): Promise<void> => {
    try {
      let finalClientId = clientId;

      // DEFENSIVE VALIDATION: Verify required fields
      if (!brief.companyName || brief.companyName.trim().length === 0) {
        toast.error('Company name is required. Enter it in the form above, then save again.');
        return;
      }

      // Step 1: Create or update client
      if (isCreatingNewClient) {
        try {
          const client = await createClientMutation.mutateAsync({
            name: brief.companyName,
            // email field excluded - can be added to form later
            industry: brief.industry,
            businessDescription: brief.businessDescription,
            idealCustomer: brief.idealCustomer,
            mainProblemSolved: brief.mainProblemSolved,
            tonePreference: brief.tonePreference,
            platforms: brief.platforms as Platform[],
            customerPainPoints: brief.customerPainPoints,
            customerQuestions: brief.customerQuestions,
            keywords: brief.keywords,
            competitors: brief.competitors,
            location: brief.location,
            keyPhrases: brief.keyPhrases,
            // Extended profile fields (auto-population data sources)
            founderName: brief.founderName,
            brandPersonality: brief.brandPersonality,
            toneToAvoid: brief.toneToAvoid,
            dataUsage: brief.dataUsage,
            stories: brief.stories,
            misconceptions: brief.misconceptions,
            measurableResults: brief.measurableResults,
            postingFrequency: brief.postingFrequency,
            mainCta: brief.mainCta,
          });
          finalClientId = client.id;
        } catch (error: unknown) {
          console.error('❌ Client creation failed:', error);
          // A 429 says when to retry (Bug #301); no raw exception text reaches the user.
          toast.error(failureMessage("Couldn't create the client", error));
          return; // Stop here - don't try to create project
        }
      } else if (!clientId) {
        toast.error('Select an existing client or create a new one first.');
        return;
      } else {
        try {
          // Always update existing client with all fields from the form
          await updateClientMutation.mutateAsync({
            id: clientId,
            name: brief.companyName,
            industry: brief.industry,
            businessDescription: brief.businessDescription,
            idealCustomer: brief.idealCustomer,
            mainProblemSolved: brief.mainProblemSolved,
            tonePreference: brief.tonePreference,
            platforms: brief.platforms as Platform[],
            customerPainPoints: brief.customerPainPoints,
            customerQuestions: brief.customerQuestions,
            keywords: brief.keywords,
            competitors: brief.competitors,
            location: brief.location,
            keyPhrases: brief.keyPhrases,
            // Extended profile fields (auto-population data sources)
            founderName: brief.founderName,
            brandPersonality: brief.brandPersonality,
            toneToAvoid: brief.toneToAvoid,
            dataUsage: brief.dataUsage,
            stories: brief.stories,
            misconceptions: brief.misconceptions,
            measurableResults: brief.measurableResults,
            postingFrequency: brief.postingFrequency,
            mainCta: brief.mainCta,
          });
          finalClientId = clientId;
        } catch (error: unknown) {
          console.error('❌ Client update failed:', error);
          toast.error(failureMessage("Couldn't save the client profile", error));
          return; // Stop here - don't try to create project
        }
      }

      // Step 2: Create project for this client
      if (!finalClientId) {
        toast.error('Something went wrong saving the client. Please try again.');
        return;
      }

      const projectInput: CreateProjectInput = {
        name: `${brief.companyName} - Content Project`,
        clientId: finalClientId,
        platforms: brief.platforms ?? [],
        targetPlatform: targetPlatform || 'linkedin',  // Bug #106: persist selected platform to project
        templates: selectedTemplates.map(String), // Legacy field for backward compatibility
        templateQuantities: templateQuantities, // New field for per-template quantities
        // pricePerPost removed - credits only, // $40 base + $15 research
        // researchPricePerPost removed (Bug #51),  // DEPRECATED: Per-post research replaced by research tools
        totalPrice: totalPrice,
        tone: brief.tonePreference ?? undefined,
      };

      try {
        await createProjectMutation.mutateAsync(projectInput);
      } catch (error: unknown) {
        console.error('❌ Project creation failed:', error);
        // The reason is shown inline (project-save-error); the toast only says what was kept.
        toast.error('The client was saved, but the project could not be created. See the details above.');
        return; // Stop here - client is saved but project failed
      }

      // Save brief locally
      setClientBrief(brief);

      // Move to next step
      advanceToStep('research');
    } catch (error: unknown) {
      // This catch should rarely be hit since we have specific catches above
      console.error('❌ Unexpected error in handleSaveProfile:', error);
      toast.error('Something unexpected went wrong saving the profile. Please try again.');
    }
  };

  return (
    <div className="space-y-4">
      <header>
        <h1 className="text-2xl font-semibold text-neutral-900 dark:text-neutral-100">Project Wizard</h1>
        <p className="text-sm text-neutral-600 dark:text-neutral-400">
          Multi-step flow for client profile → templates → generation → quality gate → visuals → export.
        </p>
      </header>

      <WizardStepper
        steps={steps}
        active={activeStep}
        maxReached={maxReachedStep}
        onChange={(k) => handleStepperClick(k as StepKey)}
      />

      {activeStep === 'profile' && (
        <div className="space-y-4">
          {/* Client Selection */}
          <Card>
            <CardContent className="p-6">
              <h2 className="mb-4 text-lg font-semibold text-neutral-900 dark:text-neutral-100">Select Client</h2>

              {/* Toggle between new and existing */}
              <div className="mb-4 flex gap-2">
                <Button
                  variant={isCreatingNewClient ? 'primary' : 'secondary'}
                  onClick={() => {
                    setIsCreatingNewClient(true);
                    setClientId(null);
                    setClientBrief(null);
                  }}
                >
                  Create New Client
                </Button>
                <Button
                  variant={!isCreatingNewClient ? 'primary' : 'secondary'}
                  onClick={() => {
                    setIsCreatingNewClient(false);
                    setClientBrief(null);
                  }}
                >
                  Use Existing Client
                </Button>
              </div>

              {/* Existing client selector */}
              {!isCreatingNewClient && (
                <div>
                  <label className="mb-2 block text-sm font-medium text-neutral-700 dark:text-neutral-300">
                    Select Existing Client
                  </label>
                  {/* Bug #301: a failed list must not look like "you have no clients". */}
                  {existingClientsQuery.isError && (
                    <QueryErrorState
                      className="mb-3"
                      title="Couldn't load your clients"
                      error={existingClientsQuery.error}
                      onRetry={() => {
                        void existingClientsQuery.refetch();
                      }}
                      retrying={existingClientsQuery.isFetching}
                    />
                  )}
                  <Select value={clientId ?? ""} onValueChange={(value) => setClientId(value || null)}>
                    <SelectTrigger>
                      <SelectValue placeholder="-- Select a client --" />
                    </SelectTrigger>
                    <SelectContent>
                      {(existingClients || []).map((client) => (
                        <SelectItem key={client.id} value={client.id}>
                          {client.name}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  {!clientId && (
                    <p className="mt-1 text-sm text-neutral-500 dark:text-neutral-400">
                      Select an existing client to continue
                    </p>
                  )}
                </div>
              )}

              {/* New client info */}
              {isCreatingNewClient && (
                <p className="text-sm text-neutral-600 dark:text-neutral-400">
                  A new client will be created from the company name in the profile below.
                </p>
              )}

              {/* Continue button for existing client selection */}
              {!isCreatingNewClient && clientId && (
                <div className="mt-4 flex justify-end border-t border-neutral-200 dark:border-neutral-700 pt-4">
                  <Button
                    variant="primary"
                    onClick={() => {
                      // Create project with minimal info for existing client
                      const projectInput: CreateProjectInput = {
                        name: `${selectedClient?.name || 'Client'} - Content Project`,
                        clientId: clientId,
                        platforms: [] as Platform[],
                        targetPlatform: targetPlatform || 'linkedin',
                        templates: [], // Legacy field
                        templateQuantities: {}, // Will be set in template selection step
                        // pricePerPost removed - credits only,
                        // researchPricePerPost removed (Bug #51),
                        totalPrice: 0.0,
                        tone: 'professional',
                      };
                      createProjectMutation.mutate(projectInput, {
                        onSuccess: () => {
                          advanceToStep('research');
                        },
                      });
                    }}
                  >
                    Continue to Research
                  </Button>
                </div>
              )}
              {createProjectMutation.isError && (
                <p role="alert" data-testid="project-save-error" className="mt-2 text-sm text-red-600 dark:text-red-400">
                  Could not save the project:{' '}
                  {getHttpStatus(createProjectMutation.error) !== undefined
                    ? getApiErrorMessage(createProjectMutation.error, 'Please try again.')
                    : 'Please check your connection and try again.'}
                </p>
              )}
            </CardContent>
          </Card>

          {/* Client Profile Form - Only show when creating new OR existing client selected */}
          {(isCreatingNewClient || (!isCreatingNewClient && clientId)) && (
            <ClientProfilePanel
              projectId={projectId || undefined}
              clientId={!isCreatingNewClient ? clientId ?? undefined : undefined}
              researchNeedsSavedClient
              initialData={clientBrief || undefined}
              onSave={saveProfileOnce}
            />
          )}
        </div>
      )}

      {activeStep === 'research' && projectId && clientId && (
        <div className="space-y-4">
          {keywordsKnown && keywordCount < 5 && (
            <div
              data-testid="keyword-requirement"
              role={showKeywordError ? 'alert' : 'note'}
              className="rounded-md border border-amber-300 bg-amber-50 dark:border-amber-700 dark:bg-amber-900/20 p-4"
            >
              <p className="text-sm font-semibold text-amber-800 dark:text-amber-200">
                At least 5 keywords are required before you can skip research or continue to templates.
              </p>
              <p className="mt-1 text-sm text-amber-700 dark:text-amber-300">
                You currently have {keywordCount} keyword{keywordCount === 1 ? '' : 's'}.
                Research itself is optional, but the keywords are used to write your content.
                Please return to the <strong>Client Profile</strong> tab and add keywords before continuing.
              </p>
              <button
                onClick={() => { setShowKeywordError(false); setActiveStep('profile'); }}
                className="mt-2 text-sm font-medium text-amber-700 dark:text-amber-300 underline hover:text-amber-900 dark:hover:text-amber-100"
              >
                Go back to Client Profile
              </button>
            </div>
          )}
          <ResearchPanel
            projectId={projectId}
            clientId={clientId}
            onContinue={handleAdvanceToTemplates}
          />
        </div>
      )}

      {activeStep === 'templates' && (
        <div className="space-y-4">
          {/* Template Selection */}
          <Card>
            <CardContent className="p-6">
              <TemplateQuantitySelector
                initialQuantities={templateQuantities}
                initialIncludeResearch={includeResearch}
                initialTopics={customTopics}
                initialTargetPlatform={targetPlatform}
                initialImagePosts={imagePosts}
                projectId={projectId || undefined}
                clientId={clientId || undefined}
                clientData={selectedClient ?? undefined}
                onNavigateToResearch={() => setActiveStep('research')}
                onEditClient={() => setActiveStep('profile')}
                onContinue={(quantities, research, price, topics, platform, images) => {
                  setImagePosts(images);
                  setTemplateQuantities(quantities);
                  setIncludeResearch(research);
                  setTotalPrice(price);
                  setCustomTopics(topics);
                  setTargetPlatform(platform);
                  advanceToStep('quality');
                }}
              />
            </CardContent>
          </Card>
        </div>
      )}



      {activeStep === 'quality' && projectId && clientId && (
        <div className="space-y-4">
          {/* Show GenerationPanel if no posts exist, otherwise show Quality view */}
          {(!generationCompleted && (!posts || posts.length === 0)) ? (
            <div className="grid gap-4 lg:grid-cols-2">
              <GenerationPanel
                projectId={projectId}
                clientId={clientId}
                templateQuantities={templateQuantities}
                customTopics={customTopics}
                targetPlatform={targetPlatform}
                imagePosts={imagePosts}
                onStarted={handleGenerationStarted}
              />
              <Card>
                <CardContent className="p-6">
                  <h2 className="text-lg font-semibold text-neutral-900 dark:text-neutral-100 mb-2">
                    Quality Gate Preview
                  </h2>
                  <p className="text-sm text-neutral-600 dark:text-neutral-400">
                    Generate posts to see quality analysis and validation results here.
                  </p>
                </CardContent>
              </Card>
            </div>
          ) : (generationCompleted && posts.length === 0 && !postPollTimedOut) ? (
            <LoadingSpinner message="Loading quality results..." />
          ) : (generationCompleted && posts.length === 0 && postPollTimedOut) ? (
            <Card>
              <CardContent className="p-6 text-center space-y-3">
                <p className="text-sm font-semibold text-rose-600 dark:text-rose-400">
                  {generationFailed ? 'Generation failed — no posts were saved.' : 'Generation completed but no posts were found.'}
                </p>
                <p className="text-xs text-neutral-500">
                  {generationFailed
                    ? 'The run encountered errors. Try generating again.'
                    : 'The run succeeded but posts may not have been saved. Check server logs or try generating again.'}
                </p>
                <button
                  onClick={() => { setGenerationCompleted(false); setPostPollTimedOut(false); setGenerationFailed(false); }}
                  className="rounded-md bg-primary-600 px-4 py-2 text-sm font-semibold text-white hover:bg-primary-700"
                >
                  Try Again
                </button>
              </CardContent>
            </Card>
          ) : (
            <>
              {/* An image-posts request whose outcome is unknown (e.g. a reload mid-flight). */}
              <PendingImagePosts projectId={projectId} onDone={() => refetchPosts()} />
              <QualityGatePanel
                posts={posts}
                projectId={projectId}
                onRegenerated={() => {
                  refetchPosts();
                }}
              />
              <div className="flex justify-end">
                <button
                  onClick={() => advanceToStep('visuals')}
                  disabled={flagged.length > 0}
                  className="rounded-md bg-primary-600 dark:bg-primary-500 px-4 py-2 text-sm font-semibold text-white hover:bg-primary-700 dark:hover:bg-primary-600 disabled:opacity-50 disabled:cursor-not-allowed"
                >
                  {flagged.length > 0 ? `${flagged.length} posts flagged - fix before exporting` : 'Continue to Visuals'}
                </button>
              </div>
            </>
          )}
        </div>
      )}

      {activeStep === 'visuals' && projectId && clientId && (
        <VisualsPanel
          posts={posts}
          onSkip={() => advanceToStep('export')}
          onContinue={() => advanceToStep('export')}
        />
      )}

      {activeStep === 'export' && projectId && clientId && (
        <ExportPanel
          projectId={projectId}
          clientId={clientId}
          onExported={() => {
            qc.invalidateQueries({ queryKey: ['deliverables'] });
            // Clear saved wizard state on successful export
            try { localStorage.removeItem(STORAGE_KEY); } catch { /* ignore */ }
          }}
        />
      )}

      <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-4 shadow-sm">
        <h2 className="text-sm font-semibold text-neutral-900 dark:text-neutral-100">Wizard Status</h2>
        <div className="mt-2 space-y-1">
          <p className="text-xs text-neutral-600 dark:text-neutral-400">
            <strong>Project:</strong> {project?.name || projectId || 'Not created'}
          </p>
          <p className="text-xs text-neutral-600 dark:text-neutral-400">
            <strong>Client Brief:</strong> {clientBrief ? '✓ Saved' : 'Not set'}
          </p>
          <p className="text-xs text-neutral-600 dark:text-neutral-400">
            <strong>Templates:</strong> {Object.keys(templateQuantities).length > 0 ? `${Object.keys(templateQuantities).length} selected` : 'Not selected'}
          </p>
          <p className="text-xs text-neutral-600 dark:text-neutral-400">
            <strong>Total Posts:</strong> {Object.values(templateQuantities).reduce((sum, qty) => sum + qty, 0) || 0}
          </p>
          {imagePosts.count > 0 && (
            <p className="text-xs text-neutral-600 dark:text-neutral-400">
              <strong>Image Posts:</strong> {imagePosts.count}{imagePosts.captions ? ' (AI captions)' : ' (no captions)'}
            </p>
          )}
          <p className="text-xs text-neutral-600 dark:text-neutral-400">
            <strong>Research:</strong> {includeResearch ? 'Yes (billed separately per tool)' : 'No'}
          </p>
          <p className="text-xs text-neutral-600 dark:text-neutral-400">
            {/* Bug #247: this used to show the raw credit count formatted as a
                dollar amount ($totalPrice) with NO rate conversion applied at
                all. Now converts through the single shared rate constant
                (BILLING-01 locked, $0.50/credit) instead of a hardcoded/guessed
                figure — see src/config/pricing.ts. */}
            <strong>Total Cost:</strong> {totalPrice > 0
              ? `${totalPrice.toLocaleString()} credits (≈ $${(totalPrice * SUBSCRIPTION_CREDIT_RATE_USD).toFixed(2)})`
              : 'Not calculated'}
          </p>
          <p className="text-xs text-neutral-600 dark:text-neutral-400">
            <strong>Generated:</strong> {posts?.length ?? 0} posts
          </p>
          <p className="text-xs text-neutral-600 dark:text-neutral-400">
            <strong>Flagged:</strong> {flagged.length}
          </p>
          <p className="text-xs text-neutral-600 dark:text-neutral-400">
            <strong>Runs:</strong> {runs?.length ?? 0}
          </p>
        </div>
      </div>
    </div>
  );
}
