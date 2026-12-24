import { useState, useMemo } from 'react';
import { useParams, useNavigate, Link } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import { ROUTES } from '@/config/routes';
import { getHttpStatus } from '@/api/errors';
import {
  ArrowLeft,
  Edit,
  Copy,
  Archive,
  FileText,
  LayoutGrid,
  List,
  Download,
  CheckCircle2,
  AlertCircle,
  BarChart3,
  Clock,
  User,
  RefreshCw,
  Eye,
  Flag,
  ExternalLink,
} from 'lucide-react';
import { format, formatDistanceToNow } from 'date-fns';
import { projectsApi } from '@/api/projects';
import { clientsApi } from '@/api/clients';
import { postsApi } from '@/api/posts';
import { deliverablesApi } from '@/api/deliverables';
import { runsApi } from '@/api/runs';
import { StatusProgressBar } from '@/components/ui/StatusProgressBar';
import { ProjectCostSummary, RunCostBreakdown } from '@/components/costs';
import type { PostDraft, Project, Run, ProjectStatus } from '@/types/domain';
import type { PaginatedResponse } from '@/types/pagination';
import { EditProjectDialog } from '@/components/projects/EditProjectDialog';
import { AccessibleOverlay, OverlayTitle } from '@/components/ui/AccessibleOverlay';
import { Button } from '@/components/ui/Button';
import { cloneName, projectActionError } from '@/utils/projectActions';
import { PostViewDialog } from '@/components/projects/PostViewDialog';
import { RegeneratePostDialog } from '@/components/projects/RegeneratePostDialog';
import { LoadingSpinner } from '@/components/ui/LoadingSpinner';
import { downloadErrorMessage, downloadHint } from '@/utils/deliverableDownload';
import {
  buildActivity,
  buildTimeline,
  latestQaScore,
  projectPlatforms,
  summarizePostQuality,
} from '@/utils/projectDetailData';
import type { Deliverable } from '@/types/domain';

type PostWithMeta = PostDraft & { templateId?: string | number; wordCount?: number; createdAt?: string };

type TabType = 'overview' | 'content' | 'quality' | 'deliverables' | 'activity';
type ContentView = 'grid' | 'list';

export default function ProjectDetail() {
  const { projectId } = useParams<{ projectId: string }>();
  const navigate = useNavigate();
  const [activeTab, setActiveTab] = useState<TabType>('overview');
  const [contentView, setContentView] = useState<ContentView>('grid');
  const [platformFilter, setPlatformFilter] = useState<string>('all');
  const [templateFilter, setTemplateFilter] = useState<string>('all');
  const [viewingPostId, setViewingPostId] = useState<string | null>(null);
  const [regeneratingPost, setRegeneratingPost] = useState<PostWithMeta | null>(null);
  const [editOpen, setEditOpen] = useState(false);
  const [archiveOpen, setArchiveOpen] = useState(false);
  const queryClient = useQueryClient();

  // Fetch project data
  const {
    data: project,
    isLoading: projectLoading,
    isError: projectError,
    error: projectFetchError,
  } = useQuery({
    queryKey: ['project', projectId],
    queryFn: () => projectsApi.get(projectId!),
    enabled: !!projectId,
  });

  // Fetch client data
  const { data: clients = [], isError: clientsError } = useQuery({
    queryKey: ['clients'],
    queryFn: () => clientsApi.list(),
  });

  // Fetch this project's posts (server-filtered, so projects past the first 500 posts
  // still count; BUGS #275)
  const { data: postsResponse, isError: postsError } = useQuery<PaginatedResponse<PostDraft>>({
    queryKey: ['posts', 'project', projectId],
    queryFn: () => postsApi.list({ projectId: projectId!, page_size: 500 }),
    enabled: !!projectId,
    staleTime: 0,
    gcTime: 0, // Disable caching entirely
  });

  const allPosts = useMemo<PostWithMeta[]>(
    () => (postsResponse?.items ?? []) as PostWithMeta[],
    [postsResponse]
  );

  // Fetch this project's deliverables (server-scoped: the unscoped list caps at 100
  // across every project, which undercounted older projects)
  const { data: allDeliverables = [], isError: deliverablesError } = useQuery({
    queryKey: ['deliverables', 'project', projectId],
    queryFn: () => deliverablesApi.list({ projectId: projectId! }),
    enabled: !!projectId,
  });

  // Fetch runs for this project
  const { data: projectRuns = [], isError: runsError } = useQuery({
    queryKey: ['runs', projectId],
    queryFn: () => runsApi.listByProject(projectId!),
    enabled: !!projectId,
  });

  const cloneMutation = useMutation({
    mutationFn: (source: Project) =>
      projectsApi.create({
        clientId: source.clientId,
        name: cloneName(source.name),
        templates: source.templates ?? [],
        templateQuantities: source.templateQuantities
          ? Object.fromEntries(Object.entries(source.templateQuantities).map(([k, v]) => [Number(k), v]))
          : undefined,
        numPosts: source.numPosts ?? undefined,
        platforms: source.platforms ?? [],
        targetPlatform: source.targetPlatform ?? undefined,
        tone: source.tone ?? undefined,
      }),
    onSuccess: (created) => {
      toast.success('Project cloned');
      void queryClient.invalidateQueries({ queryKey: ['projects'] });
      navigate(ROUTES.PROJECT_DETAIL(created.id));
    },
    onError: (error: unknown) => {
      toast.error(projectActionError(error, 'Could not clone the project. Please try again.'));
    },
  });

  // Archive = status 'archived' (NOT DELETE, which hard-deletes the project and its data).
  const archiveMutation = useMutation({
    mutationFn: (id: string) => projectsApi.update(id, { status: 'archived' }),
    onSuccess: () => {
      toast.success('Project archived');
      setArchiveOpen(false);
      void queryClient.invalidateQueries({ queryKey: ['projects'] });
      navigate(ROUTES.PROJECTS);
    },
    onError: (error: unknown) => {
      toast.error(projectActionError(error, 'Could not archive the project. Please try again.'));
    },
  });

  // Derived data — memoized BEFORE any early return so the hook order stays stable
  // across the loading→loaded transition (Rules of Hooks). `project` is undefined
  // while loading, so each memo guards against it.
  const projectPosts = useMemo(
    () => (project ? allPosts.filter((p) => p.projectId === project.id) : []),
    [allPosts, project]
  );

  const projectDeliverables = useMemo(
    () => (project ? allDeliverables.filter((d) => d.projectId === project.id) : []),
    [allDeliverables, project]
  );

  const filteredPosts = useMemo<PostWithMeta[]>(() => {
    let filtered = projectPosts as PostWithMeta[];

    if (platformFilter !== 'all') {
      filtered = filtered.filter((p) => p.targetPlatform === platformFilter);
    }

    if (templateFilter !== 'all') {
      filtered = filtered.filter((p) => p.templateId?.toString() === templateFilter);
    }

    return filtered;
  }, [projectPosts, platformFilter, templateFilter]);

  // A deleted or never-existing project is a not-found state, not a load failure to retry (issue-058).
  if (projectError && getHttpStatus(projectFetchError) === 404) {
    return (
      <div className="flex flex-col items-center justify-center p-12 text-center">
        <p className="text-lg font-medium text-neutral-700 dark:text-neutral-300">Project not found</p>
        <p className="mt-1 text-sm text-neutral-500 dark:text-neutral-400">
          This project may have been deleted or you don&apos;t have access.
        </p>
        <Link
          to={ROUTES.PROJECTS}
          className="mt-4 text-sm text-blue-600 hover:underline dark:text-blue-400"
        >
          Back to Projects
        </Link>
      </div>
    );
  }

  if (projectError) {
    return (
      <div className="flex items-center justify-center h-64 text-red-500">
        <AlertCircle className="h-5 w-5 mr-2" />
        <span>Failed to load project. Please refresh the page.</span>
      </div>
    );
  }

  if (projectLoading || !project) {
    return (
      <LoadingSpinner message="Loading project..." />
    );
  }

  const client = clients.find(c => c.id === project.clientId);

  // The project loaded, but a dependent query (client list, posts, deliverables, or run
  // history) may have failed. Surface that explicitly — otherwise the page renders empty
  // lists as if they were real (a believable-but-wrong view) instead of signaling failure.
  const dependentDataError = clientsError || postsError || deliverablesError || runsError;

  const safeFormatDate = (value?: string | null, fallback = 'Not available') =>
    value ? format(new Date(value), 'MMM d, yyyy') : fallback;

  // Everything below is derived from real records (BUGS #276: this block used to be
  // hardcoded mock data: a fixed 87% score, fake validators, revisions and activity).
  const qualityScore = latestQaScore(projectRuns);
  const postQuality = summarizePostQuality(projectPosts);
  const timeline = buildTimeline(project, projectRuns, projectDeliverables);
  const platforms = projectPlatforms(project, projectPosts);
  const activityLog = buildActivity(project, projectRuns, projectDeliverables);

  const handleDownload = async (deliverable: Deliverable) => {
    try {
      const { blob, filename } = await deliverablesApi.download(
        deliverable.id,
        downloadHint(deliverable.format, deliverable.path)
      );
      const url = window.URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = filename;
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      window.URL.revokeObjectURL(url);
    } catch (error) {
      console.error('Download failed:', error);
      alert(downloadErrorMessage(error, 'Failed to download file. Please try again.'));
    }
  };

  const statusColors: Record<Project['status'], string> = {
    draft: 'bg-neutral-100 dark:bg-neutral-800 text-neutral-800 dark:text-neutral-300',
    generating: 'bg-primary-100 dark:bg-primary-900/20 text-primary-800 dark:text-primary-300',
    qa: 'bg-amber-100 dark:bg-amber-900/20 text-amber-800 dark:text-amber-300',
    ready: 'bg-emerald-100 dark:bg-emerald-900/20 text-emerald-800 dark:text-emerald-300',
    exported: 'bg-purple-100 dark:bg-purple-900/20 text-purple-800 dark:text-purple-300',
    delivered: 'bg-emerald-100 dark:bg-emerald-900/20 text-emerald-800 dark:text-emerald-300',
    error: 'bg-rose-100 dark:bg-rose-900/20 text-rose-800 dark:text-rose-300',
  };

  const tabs: {
    id: TabType;
    label: string;
    icon: typeof FileText;
    count?: number;
  }[] = [
    { id: 'overview', label: 'Overview', icon: FileText },
    { id: 'content', label: 'Content', icon: LayoutGrid, count: projectPosts.length },
    { id: 'quality', label: 'Quality Report', icon: BarChart3 },
    { id: 'deliverables', label: 'Deliverables', icon: Download, count: projectDeliverables.length },
    { id: 'activity', label: 'Activity Log', icon: Clock },
  ];

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-4">
          <button
            onClick={() => navigate(ROUTES.PROJECTS)}
            className="flex items-center gap-2 text-sm text-neutral-600 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-neutral-100"
          >
            <ArrowLeft className="h-4 w-4" />
            Back to Projects
          </button>
        </div>
      </div>

      {dependentDataError && (
        <div
          role="alert"
          className="flex items-center gap-2 rounded-lg border border-amber-300 dark:border-amber-800 bg-amber-50 dark:bg-amber-900/20 px-4 py-3 text-sm text-amber-800 dark:text-amber-300"
        >
          <AlertCircle className="h-4 w-4 flex-shrink-0" />
          <span>
            Some project data (posts, deliverables, client, or run history) failed to load,
            so this view may be incomplete. Refresh to try again.
          </span>
        </div>
      )}

      {editOpen && <EditProjectDialog project={project} open onOpenChange={setEditOpen} />}
      {archiveOpen && (
        <AccessibleOverlay
          open
          onClose={() => setArchiveOpen(false)}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
        >
          <div className="w-full max-w-md rounded-lg bg-white p-6 shadow-xl dark:bg-neutral-900">
            <OverlayTitle className="text-lg font-semibold text-neutral-900 dark:text-neutral-100">
              Archive this project?
            </OverlayTitle>
            <p className="mt-2 text-sm text-neutral-600 dark:text-neutral-400">
              &quot;{project.name}&quot; will be hidden from the default Projects list. Its posts and
              deliverables are kept, and you can still find it by filtering Projects by status
              &quot;archived&quot;. There is no one-click restore yet, so ask support if you need it
              reactivated.
            </p>
            <div className="mt-6 flex justify-end gap-2">
              <Button variant="secondary" onClick={() => setArchiveOpen(false)} disabled={archiveMutation.isPending}>
                Cancel
              </Button>
              <Button variant="danger" loading={archiveMutation.isPending} onClick={() => archiveMutation.mutate(project.id)}>
                Archive project
              </Button>
            </div>
          </div>
        </AccessibleOverlay>
      )}

      {/* Project Header Card */}
      <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6 shadow-sm">
        <div className="flex items-start justify-between">
          <div className="flex items-start gap-4">
            {/* Avatar */}
            <div className="flex h-16 w-16 items-center justify-center rounded-full bg-primary-600 dark:bg-primary-500 text-2xl font-semibold text-white">
              {project.name.charAt(0).toUpperCase()}
            </div>

            {/* Project Info */}
            <div>
              <h1 className="text-2xl font-semibold text-neutral-900 dark:text-neutral-100">{project.name}</h1>
              <div className="mt-2 flex items-center gap-3">
                <span
                  className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-medium ${
                    statusColors[project.status] || 'bg-neutral-100 dark:bg-neutral-800 text-neutral-800 dark:text-neutral-300'
                  }`}
                >
                  {project.status}
                </span>
                {qualityScore != null && (
                  <span className="inline-flex items-center rounded-full bg-emerald-100 dark:bg-emerald-900/20 px-2.5 py-0.5 text-xs font-medium text-emerald-800 dark:text-emerald-300">
                    {qualityScore}% Quality
                  </span>
                )}
              </div>
            </div>
          </div>

          {/* Quick Actions */}
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => setEditOpen(true)}
              className="inline-flex items-center gap-2 rounded-lg border border-neutral-300 dark:border-neutral-600 bg-white dark:bg-neutral-900 px-3 py-2 text-sm font-medium text-neutral-700 dark:text-neutral-300 hover:bg-neutral-50 dark:hover:bg-neutral-800"
            >
              <Edit className="h-4 w-4" />
              Edit
            </button>
            <button
              type="button"
              onClick={() => cloneMutation.mutate(project)}
              disabled={cloneMutation.isPending}
              className="inline-flex items-center gap-2 rounded-lg border border-neutral-300 dark:border-neutral-600 bg-white dark:bg-neutral-900 px-3 py-2 text-sm font-medium text-neutral-700 dark:text-neutral-300 hover:bg-neutral-50 dark:hover:bg-neutral-800 disabled:opacity-50"
            >
              <Copy className="h-4 w-4" />
              Clone
            </button>
            <button
              type="button"
              onClick={() => setArchiveOpen(true)}
              className="inline-flex items-center gap-2 rounded-lg border border-neutral-300 dark:border-neutral-600 bg-white dark:bg-neutral-900 px-3 py-2 text-sm font-medium text-neutral-700 dark:text-neutral-300 hover:bg-neutral-50 dark:hover:bg-neutral-800"
            >
              <Archive className="h-4 w-4" />
              Archive
            </button>
          </div>
        </div>

        {/* Stats */}
        <div className="mt-6 grid grid-cols-4 gap-6 border-t border-neutral-200 dark:border-neutral-700 pt-6">
          <div>
            <p className="text-sm text-neutral-600 dark:text-neutral-400">Posts Generated</p>
            <p className="mt-1 text-2xl font-semibold text-neutral-900 dark:text-neutral-100">{postsResponse?.metadata?.total ?? projectPosts.length}</p>
          </div>
          <div>
            <p className="text-sm text-neutral-600 dark:text-neutral-400">Quality Score</p>
            <p className="mt-1 text-2xl font-semibold text-emerald-600 dark:text-emerald-400">
              {qualityScore != null ? `${qualityScore}%` : 'Not scored'}
            </p>
          </div>
          <div>
            <p className="text-sm text-neutral-600 dark:text-neutral-400">Deliverables</p>
            <p className="mt-1 text-2xl font-semibold text-neutral-900 dark:text-neutral-100">{projectDeliverables.length}</p>
          </div>
          <div>
            <p className="text-sm text-neutral-600 dark:text-neutral-400">Generation Runs</p>
            <p className="mt-1 text-2xl font-semibold text-neutral-900 dark:text-neutral-100">{projectRuns.length}</p>
          </div>
        </div>
      </div>

      {/* Tabs */}
      <div className="border-b border-neutral-200 dark:border-neutral-700">
        <nav className="flex gap-8">
          {tabs.map((tab) => {
            const Icon = tab.icon;
            return (
              <button
                key={tab.id}
                onClick={() => setActiveTab(tab.id as TabType)}
                className={`flex items-center gap-2 border-b-2 px-1 py-4 text-sm font-medium ${
                  activeTab === tab.id
                    ? 'border-primary-600 dark:border-primary-500 text-primary-600 dark:text-primary-400'
                    : 'border-transparent text-neutral-600 dark:text-neutral-400 hover:border-neutral-300 dark:hover:border-neutral-600 hover:text-neutral-900 dark:hover:text-neutral-100'
                }`}
              >
                <Icon className="h-4 w-4" />
                {tab.label}
                {tab.count !== undefined && (
                  <span
                    className={`ml-2 rounded-full px-2 py-0.5 text-xs ${
                      activeTab === tab.id
                        ? 'bg-primary-100 dark:bg-primary-900/20 text-primary-600 dark:text-primary-400'
                        : 'bg-neutral-100 dark:bg-neutral-800 text-neutral-600 dark:text-neutral-400'
                    }`}
                  >
                    {tab.count}
                  </span>
                )}
              </button>
            );
          })}
        </nav>
      </div>

      {/* Tab Content */}
      <div>
        {/* Tab 1: Overview */}
        {activeTab === 'overview' && (
          <div className="space-y-6">
            <div className="grid gap-6 md:grid-cols-2">
              {/* Project Details */}
              <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6">
                <h2 className="mb-4 flex items-center gap-2 text-lg font-semibold text-neutral-900 dark:text-neutral-100">
                  <FileText className="h-5 w-5 text-neutral-600 dark:text-neutral-400" />
                  Project Details
                </h2>
                <div className="space-y-3">
                  <div>
                    <p className="text-sm text-neutral-600 dark:text-neutral-400">Project Name</p>
                    <p className="mt-1 font-medium text-neutral-900 dark:text-neutral-100">{project.name}</p>
                  </div>
                  <div>
                    <p className="text-sm text-neutral-600 dark:text-neutral-400">Client</p>
                    <button
                      onClick={() => client && navigate(ROUTES.CLIENT_DETAIL(client.id))}
                      className="mt-1 flex items-center gap-1 font-medium text-primary-600 dark:text-primary-400 hover:text-primary-700 dark:hover:text-primary-300"
                    >
                      <User className="h-4 w-4" />
                      {client?.name || 'Unknown Client'}
                      <ExternalLink className="h-3 w-3" />
                    </button>
                  </div>
                  <div>
                    <p className="text-sm text-neutral-600 dark:text-neutral-400">Created</p>
                    <p className="mt-1 font-medium text-neutral-900 dark:text-neutral-100">
                      {safeFormatDate(project.createdAt)}
                    </p>
                  </div>
                  <div>
                    <p className="text-sm text-neutral-600 dark:text-neutral-400">Last Updated</p>
                    <p className="mt-1 font-medium text-neutral-900 dark:text-neutral-100">
                      {project.updatedAt ? formatDistanceToNow(new Date(project.updatedAt), { addSuffix: true }) : 'Never'}
                    </p>
                  </div>
                  <div>
                    <p className="text-sm text-neutral-600 dark:text-neutral-400">Platforms</p>
                    <div className="mt-1 flex flex-wrap gap-2">
                      {platforms.length === 0 ? (
                        <span className="text-sm text-neutral-500 dark:text-neutral-400">Not set</span>
                      ) : (
                        platforms.map((platform) => (
                          <span key={platform} className="inline-flex items-center rounded-full bg-neutral-100 dark:bg-neutral-800 px-2.5 py-0.5 text-xs font-medium text-neutral-800 dark:text-neutral-300 capitalize">
                            {platform}
                          </span>
                        ))
                      )}
                    </div>
                  </div>
                  <div>
                    <p className="text-sm text-neutral-600 dark:text-neutral-400">Project Progress</p>
                    <div className="mt-2">
                      <StatusProgressBar status={project.status as ProjectStatus} size="md" showLabels />
                    </div>
                  </div>
                </div>
              </div>

              {/* Timeline */}
              <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6">
                <h2 className="mb-4 flex items-center gap-2 text-lg font-semibold text-neutral-900 dark:text-neutral-100">
                  <Clock className="h-5 w-5 text-neutral-600 dark:text-neutral-400" />
                  Timeline
                </h2>
                <div className="space-y-3">
                  {(
                    [
                      ['Created', timeline.created],
                      ['First generation run', timeline.firstRun],
                      ['Last successful run', timeline.lastCompletedRun],
                      ['Delivered', timeline.delivered],
                    ] as const
                  ).map(([label, value]) => (
                    <div key={label} className="flex items-center justify-between">
                      <span className="text-sm text-neutral-600 dark:text-neutral-400">{label}</span>
                      <span className="text-sm font-medium text-neutral-900 dark:text-neutral-100">
                        {safeFormatDate(value, 'Not yet')}
                      </span>
                    </div>
                  ))}
                </div>
              </div>

              {/* Quality Metrics */}
              <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6">
                <h2 className="mb-4 flex items-center gap-2 text-lg font-semibold text-neutral-900 dark:text-neutral-100">
                  <BarChart3 className="h-5 w-5 text-neutral-600 dark:text-neutral-400" />
                  Quality Metrics
                </h2>
                <div className="space-y-3">
                  <div>
                    <div className="flex items-center justify-between">
                      <span className="text-sm text-neutral-600 dark:text-neutral-400">Latest QA Score</span>
                      <span className="text-sm font-semibold text-emerald-600 dark:text-emerald-400">
                        {qualityScore != null ? `${qualityScore}%` : 'Not scored yet'}
                      </span>
                    </div>
                    {qualityScore != null && (
                      <div className="mt-2 h-2 w-full rounded-full bg-neutral-200 dark:bg-neutral-700">
                        <div
                          className="h-2 rounded-full bg-emerald-600 dark:bg-emerald-500"
                          style={{ width: `${qualityScore}%` }}
                        />
                      </div>
                    )}
                  </div>
                  <div className="space-y-2 border-t border-neutral-200 dark:border-neutral-700 pt-3">
                    {(
                      [
                        ['Posts flagged for review', postQuality.flagged],
                        ['Posts missing a CTA', postQuality.missingCta],
                        ['Failed posts (placeholders)', postQuality.placeholders],
                        [
                          'Average length',
                          postQuality.averageWords != null ? `${postQuality.averageWords} words` : 'n/a',
                        ],
                      ] as const
                    ).map(([label, value]) => (
                      <div key={label} className="flex items-center justify-between text-sm">
                        <span className="text-neutral-600 dark:text-neutral-400">{label}</span>
                        <span className="font-medium text-neutral-900 dark:text-neutral-100">{value}</span>
                      </div>
                    ))}
                  </div>
                </div>
              </div>

            </div>

            {/* Brief Summary */}
            <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6">
              <h2 className="mb-4 flex items-center gap-2 text-lg font-semibold text-neutral-900 dark:text-neutral-100">
                <FileText className="h-5 w-5 text-neutral-600 dark:text-neutral-400" />
                Brief Summary
              </h2>
              <div className="space-y-4">
                {(
                  [
                    ['Business Description', client?.businessDescription],
                    ['Target Audience', client?.idealCustomer],
                    ['Main Problem Solved', client?.mainProblemSolved],
                  ] as const
                ).map(([label, value]) => (
                  <div key={label}>
                    <p className="text-sm font-medium text-neutral-700 dark:text-neutral-300">{label}</p>
                    <p className="mt-1 text-sm text-neutral-600 dark:text-neutral-400">
                      {value || 'Not provided'}
                    </p>
                  </div>
                ))}
              </div>
            </div>

            {/* API Cost Summary */}
            <ProjectCostSummary projectId={project.id} />
          </div>
        )}

        {/* Tab 2: Content */}
        {activeTab === 'content' && (
          <div className="space-y-4">
            {/* Toolbar */}
            <div className="flex items-center justify-between rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-4">
              <div className="flex items-center gap-4">
                {/* View Toggle */}
                <div className="flex items-center gap-2">
                  <button
                    onClick={() => setContentView('grid')}
                    className={`rounded-lg p-2 ${
                      contentView === 'grid'
                        ? 'bg-primary-100 dark:bg-primary-900/20 text-primary-600 dark:text-primary-400'
                        : 'text-neutral-600 dark:text-neutral-400 hover:bg-neutral-100 dark:hover:bg-neutral-800'
                    }`}
                  >
                    <LayoutGrid className="h-4 w-4" />
                  </button>
                  <button
                    onClick={() => setContentView('list')}
                    className={`rounded-lg p-2 ${
                      contentView === 'list'
                        ? 'bg-primary-100 dark:bg-primary-900/20 text-primary-600 dark:text-primary-400'
                        : 'text-neutral-600 dark:text-neutral-400 hover:bg-neutral-100 dark:hover:bg-neutral-800'
                    }`}
                  >
                    <List className="h-4 w-4" />
                  </button>
                </div>

                {/* Filters */}
                <select
                  value={platformFilter}
                  onChange={(e) => setPlatformFilter(e.target.value)}
                  className="rounded-lg border border-neutral-300 dark:border-neutral-600 bg-white dark:bg-neutral-900 text-neutral-900 dark:text-neutral-100 px-3 py-2 text-sm focus:border-primary-500 dark:focus:border-primary-400 focus:outline-none focus:ring-1 focus:ring-primary-500 dark:focus:ring-primary-400"
                >
                  <option value="all">All Platforms</option>
                  {platforms.map((platform) => (
                    <option key={platform} value={platform} className="capitalize">
                      {platform}
                    </option>
                  ))}
                </select>

                <select
                  value={templateFilter}
                  onChange={(e) => setTemplateFilter(e.target.value)}
                  className="rounded-lg border border-neutral-300 dark:border-neutral-600 bg-white dark:bg-neutral-900 text-neutral-900 dark:text-neutral-100 px-3 py-2 text-sm focus:border-primary-500 dark:focus:border-primary-400 focus:outline-none focus:ring-1 focus:ring-primary-500 dark:focus:ring-primary-400"
                >
                  <option value="all">All Templates</option>
                  {Array.from(new Set(projectPosts.map(p => p.templateId?.toString()))).filter(Boolean).map(id => (
                    <option key={id} value={id}>{`Template ${id}`}</option>
                  ))}
                </select>
              </div>

              <div className="flex items-center gap-2">
                <span className="text-sm text-neutral-600 dark:text-neutral-400">{filteredPosts.length} posts</span>
                <button className="rounded-lg border border-neutral-300 dark:border-neutral-600 bg-white dark:bg-neutral-900 px-3 py-2 text-sm font-medium text-neutral-700 dark:text-neutral-300 hover:bg-neutral-50 dark:hover:bg-neutral-800">
                  Export Selected
                </button>
              </div>
            </div>

            {/* Content Display */}
            {contentView === 'grid' ? (
              <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
                {filteredPosts.length === 0 ? (
                  <div className="col-span-full rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-12 text-center">
                    <FileText className="mx-auto h-12 w-12 text-neutral-400 dark:text-neutral-600" />
                    <p className="mt-4 text-sm text-neutral-600 dark:text-neutral-400">No posts found</p>
                  </div>
                ) : (
                  filteredPosts.map((post) => (
                    <div key={post.id} className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-4 hover:shadow-md transition-shadow">
                      <div className="mb-3 flex items-start justify-between">
                        <div className="flex items-center gap-2">
                          <span className="inline-flex items-center rounded-full bg-primary-100 dark:bg-primary-900/20 px-2 py-0.5 text-xs font-medium text-primary-800 dark:text-primary-300">
                            {post.targetPlatform || 'LinkedIn'}
                          </span>
                          {post.templateId && (
                            <span className="inline-flex items-center rounded-full bg-neutral-100 dark:bg-neutral-800 px-2 py-0.5 text-xs font-medium text-neutral-800 dark:text-neutral-300">
                              T{post.templateId}
                            </span>
                          )}
                        </div>
                        <span className="text-xs text-neutral-500 dark:text-neutral-400">{post.wordCount}w</span>
                      </div>
                      <p className="line-clamp-6 text-sm text-neutral-900 dark:text-neutral-100">{post.content}</p>
                      <div className="mt-4 flex items-center justify-between border-t border-neutral-200 dark:border-neutral-700 pt-3">
                        <div className="flex items-center gap-2">
                          {post.status === 'flagged' ? (
                            <Flag className="h-4 w-4 text-amber-600 dark:text-amber-400" />
                          ) : (
                            <CheckCircle2 className="h-4 w-4 text-emerald-600 dark:text-emerald-400" />
                          )}
                          <span className="text-xs text-neutral-600 dark:text-neutral-400 capitalize">
                            {post.status ?? 'pending'}
                            {post.flags?.length ? ` · ${post.flags.join(', ')}` : ''}
                          </span>
                        </div>
                        <div className="flex items-center gap-2">
                          <button
                            onClick={() => setViewingPostId(post.id)}
                            className="text-xs text-primary-600 dark:text-primary-400 hover:text-primary-700 dark:hover:text-primary-300"
                          >
                            <Eye className="inline h-3 w-3" /> View
                          </button>
                          {post.postFormat !== 'image' && (
                            <button
                              onClick={() => setRegeneratingPost(post)}
                              className="text-xs text-neutral-600 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-neutral-100"
                            >
                              <RefreshCw className="inline h-3 w-3" /> Regen
                            </button>
                          )}
                        </div>
                      </div>
                    </div>
                  ))
                )}
              </div>
            ) : (
              <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900">
                <div className="overflow-x-auto">
                  <table className="min-w-full divide-y divide-neutral-200 dark:divide-neutral-700">
                    <thead className="bg-neutral-50 dark:bg-neutral-800">
                      <tr>
                        <th className="px-6 py-3 text-left text-xs font-medium uppercase tracking-wider text-neutral-600 dark:text-neutral-400">
                          <input type="checkbox" className="rounded" />
                        </th>
                        <th className="px-6 py-3 text-left text-xs font-medium uppercase tracking-wider text-neutral-600 dark:text-neutral-400">
                          Post Excerpt
                        </th>
                        <th className="px-6 py-3 text-left text-xs font-medium uppercase tracking-wider text-neutral-600 dark:text-neutral-400">
                          Platform
                        </th>
                        <th className="px-6 py-3 text-left text-xs font-medium uppercase tracking-wider text-neutral-600 dark:text-neutral-400">
                          Template
                        </th>
                        <th className="px-6 py-3 text-left text-xs font-medium uppercase tracking-wider text-neutral-600 dark:text-neutral-400">
                          Words
                        </th>
                        <th className="px-6 py-3 text-left text-xs font-medium uppercase tracking-wider text-neutral-600 dark:text-neutral-400">
                          Status
                        </th>
                        <th className="px-6 py-3 text-right text-xs font-medium uppercase tracking-wider text-neutral-600 dark:text-neutral-400">
                          Actions
                        </th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-neutral-200 dark:divide-neutral-700 bg-white dark:bg-neutral-900">
                      {filteredPosts.map((post) => (
                        <tr key={post.id} className="hover:bg-neutral-50 dark:hover:bg-neutral-800">
                          <td className="whitespace-nowrap px-6 py-4">
                            <input type="checkbox" className="rounded" />
                          </td>
                          <td className="px-6 py-4">
                            <p className="line-clamp-2 max-w-md text-sm text-neutral-900 dark:text-neutral-100">
                              {post.content.substring(0, 150)}...
                            </p>
                          </td>
                          <td className="whitespace-nowrap px-6 py-4">
                            <span className="inline-flex items-center rounded-full bg-primary-100 dark:bg-primary-900/20 px-2.5 py-0.5 text-xs font-medium text-primary-800 dark:text-primary-300">
                              {post.targetPlatform || 'LinkedIn'}
                            </span>
                          </td>
                          <td className="whitespace-nowrap px-6 py-4 text-sm text-neutral-900 dark:text-neutral-100">
                            {post.templateId ? `T${post.templateId}` : '-'}
                          </td>
                          <td className="whitespace-nowrap px-6 py-4 text-sm text-neutral-900 dark:text-neutral-100">
                            {post.wordCount}
                          </td>
                          <td className="whitespace-nowrap px-6 py-4">
                            <span
                              className={`text-sm font-medium capitalize ${
                                post.status === 'flagged'
                                  ? 'text-amber-600 dark:text-amber-400'
                                  : 'text-emerald-600 dark:text-emerald-400'
                              }`}
                            >
                              {post.status ?? 'pending'}
                            </span>
                          </td>
                          <td className="whitespace-nowrap px-6 py-4 text-right text-sm">
                            <button
                              onClick={() => setViewingPostId(post.id)}
                              className="text-primary-600 dark:text-primary-400 hover:text-primary-700 dark:hover:text-primary-300"
                            >
                              View
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}
          </div>
        )}

        {/* Tab 3: Quality Report (real QA score + saved post flags; BUGS #276) */}
        {activeTab === 'quality' && (
          <div className="space-y-6">
            <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6">
              <div className="flex items-center justify-between">
                <div>
                  <h2 className="text-lg font-semibold text-neutral-900 dark:text-neutral-100">Latest QA Score</h2>
                  <p className="mt-1 text-sm text-neutral-600 dark:text-neutral-400">
                    Batch QA (hooks, CTAs, length, SEO, headlines) from the most recent scored run
                  </p>
                </div>
                <span className="text-4xl font-bold text-emerald-600 dark:text-emerald-400">
                  {qualityScore != null ? `${qualityScore}%` : 'Not scored yet'}
                </span>
              </div>
            </div>

            <div className="grid gap-6 md:grid-cols-4">
              {(
                [
                  ['Posts', postQuality.total],
                  ['Flagged for review', postQuality.flagged],
                  ['Missing a CTA', postQuality.missingCta],
                  ['Failed (placeholders)', postQuality.placeholders],
                ] as const
              ).map(([label, value]) => (
                <div key={label} className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6">
                  <p className="text-sm text-neutral-600 dark:text-neutral-400">{label}</p>
                  <p className="mt-1 text-2xl font-semibold text-neutral-900 dark:text-neutral-100">{value}</p>
                </div>
              ))}
            </div>

            <div className="rounded-lg border border-amber-200 dark:border-amber-700 bg-amber-50 dark:bg-amber-900/20 p-6">
              <h3 className="flex items-center gap-2 font-semibold text-amber-900 dark:text-amber-300">
                <Flag className="h-5 w-5" />
                Flagged Posts ({postQuality.flagged})
              </h3>
              <div className="mt-4 space-y-2">
                {postQuality.flagged === 0 ? (
                  <p className="text-sm text-amber-800 dark:text-amber-300">No posts are flagged.</p>
                ) : (
                  projectPosts.filter((p) => p.status === 'flagged').map((post) => (
                    <div
                      key={post.id}
                      className="flex items-center justify-between rounded-lg bg-white dark:bg-neutral-900 border border-neutral-200 dark:border-neutral-700 p-3"
                    >
                      <div className="min-w-0">
                        <p className="truncate text-sm font-medium text-neutral-900 dark:text-neutral-100">
                          {post.content.substring(0, 90)}
                        </p>
                        <p className="text-xs text-neutral-600 dark:text-neutral-400">
                          {post.flags?.length ? post.flags.join(', ') : 'Flagged for review'}
                        </p>
                      </div>
                      <button
                        onClick={() => navigate(`${ROUTES.CONTENT_REVIEW}?projectId=${project.id}`)}
                        className="ml-4 shrink-0 text-sm text-primary-600 dark:text-primary-400 hover:text-primary-700 dark:hover:text-primary-300"
                      >
                        Review
                      </button>
                    </div>
                  ))
                )}
              </div>
            </div>
          </div>
        )}

        {/* Tab 4: Deliverables */}
        {activeTab === 'deliverables' && (
          <div className="space-y-4">
            <div className="flex justify-end">
              <button
                onClick={() => navigate(`${ROUTES.DELIVERABLES}?projectId=${project.id}`)}
                className="inline-flex items-center gap-2 rounded-lg border border-neutral-300 dark:border-neutral-600 bg-white dark:bg-neutral-800 px-4 py-2 text-sm font-medium text-neutral-700 dark:text-neutral-200 hover:bg-neutral-50 dark:hover:bg-neutral-700"
              >
                <ExternalLink className="h-4 w-4" />
                View All Deliverables
              </button>
            </div>
            <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900">
              <div className="overflow-x-auto">
                <table className="min-w-full divide-y divide-neutral-200 dark:divide-neutral-700">
                  <thead className="bg-neutral-50 dark:bg-neutral-800">
                    <tr>
                      <th className="px-6 py-3 text-left text-xs font-medium uppercase tracking-wider text-neutral-600 dark:text-neutral-400">
                        File Name
                      </th>
                      <th className="px-6 py-3 text-left text-xs font-medium uppercase tracking-wider text-neutral-600 dark:text-neutral-400">
                        Format
                      </th>
                      <th className="px-6 py-3 text-left text-xs font-medium uppercase tracking-wider text-neutral-600 dark:text-neutral-400">
                        Size
                      </th>
                      <th className="px-6 py-3 text-left text-xs font-medium uppercase tracking-wider text-neutral-600 dark:text-neutral-400">
                        Status
                      </th>
                      <th className="px-6 py-3 text-right text-xs font-medium uppercase tracking-wider text-neutral-600 dark:text-neutral-400">
                        Actions
                      </th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-neutral-200 dark:divide-neutral-700 bg-white dark:bg-neutral-900">
                    {projectDeliverables.length === 0 ? (
                      <tr>
                        <td colSpan={5} className="px-6 py-8 text-center text-sm text-neutral-600 dark:text-neutral-400">
                          No deliverables exported for this project yet.
                        </td>
                      </tr>
                    ) : (
                      projectDeliverables.map((file) => (
                        <tr key={file.id} className="hover:bg-neutral-50 dark:hover:bg-neutral-800">
                          <td className="whitespace-nowrap px-6 py-4">
                            <div className="flex items-center gap-2">
                              <FileText className="h-4 w-4 text-neutral-400 dark:text-neutral-600" />
                              <span className="text-sm font-medium text-neutral-900 dark:text-neutral-100">
                                {file.path.split(/[\\/]/).pop()}
                              </span>
                            </div>
                          </td>
                          <td className="whitespace-nowrap px-6 py-4">
                            <span className="inline-flex items-center rounded-full bg-neutral-100 dark:bg-neutral-800 px-2.5 py-0.5 text-xs font-medium uppercase text-neutral-800 dark:text-neutral-300">
                              {file.format}
                            </span>
                          </td>
                          <td className="whitespace-nowrap px-6 py-4 text-sm text-neutral-600 dark:text-neutral-400">
                            {file.fileSizeBytes != null ? `${Math.max(1, Math.round(file.fileSizeBytes / 1024))} KB` : 'n/a'}
                          </td>
                          <td className="whitespace-nowrap px-6 py-4">
                            <span
                              className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-medium ${
                                file.status === 'delivered'
                                  ? 'bg-emerald-100 dark:bg-emerald-900/20 text-emerald-800 dark:text-emerald-300'
                                  : 'bg-primary-100 dark:bg-primary-900/20 text-primary-800 dark:text-primary-300'
                              }`}
                            >
                              {file.status}
                            </span>
                          </td>
                          <td className="whitespace-nowrap px-6 py-4 text-right">
                            <button
                              onClick={() => handleDownload(file)}
                              aria-label={`Download ${file.format} deliverable`}
                              className="text-sm text-primary-600 dark:text-primary-400 hover:text-primary-700 dark:hover:text-primary-300"
                            >
                              <Download className="inline h-4 w-4" />
                            </button>
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        )}

        {/* Tab 6: Activity Log */}
        {activeTab === 'activity' && (
          <div className="space-y-6">
            {/* Generation Runs */}
            {projectRuns.length > 0 && (
              <div className="space-y-4">
                <h2 className="text-lg font-semibold text-neutral-900 dark:text-neutral-100">Generation Runs</h2>
                {projectRuns.map((run: Run) => (
                  <div key={run.id} className="space-y-2">
                    <div className="flex items-center justify-between">
                      <h3 className="text-sm font-medium text-neutral-700 dark:text-neutral-300">
                        Run {run.id.slice(0, 8)} • {safeFormatDate(run.startedAt)}
                      </h3>
                      <span className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-medium ${
                        run.status === 'succeeded' ? 'bg-emerald-100 dark:bg-emerald-900/20 text-emerald-800 dark:text-emerald-300' :
                        run.status === 'failed' ? 'bg-rose-100 dark:bg-rose-900/20 text-rose-800 dark:text-rose-300' :
                        run.status === 'running' ? 'bg-blue-100 dark:bg-blue-900/20 text-blue-800 dark:text-blue-300' :
                        'bg-neutral-100 dark:bg-neutral-800 text-neutral-800 dark:text-neutral-300'
                      }`}>
                        {run.status}
                      </span>
                    </div>
                    <RunCostBreakdown runId={run.id} />
                  </div>
                ))}
              </div>
            )}

            {/* Activity Log */}
            <div className="space-y-4">
              <h2 className="text-lg font-semibold text-neutral-900 dark:text-neutral-100">Project Activity</h2>

            <div className="space-y-3">
              {activityLog.length === 0 && (
                <p className="text-sm text-neutral-600 dark:text-neutral-400">No activity recorded yet.</p>
              )}
              {activityLog.map((activity) => {
                const activityTimestamp = activity.timestamp;
                return (
                <div key={activity.id} className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-4">
                  <div className="flex items-start gap-4">
                    <div className="flex h-10 w-10 items-center justify-center rounded-full bg-primary-100 dark:bg-primary-900/20">
                      <Clock className="h-5 w-5 text-primary-600 dark:text-primary-400" />
                    </div>
                    <div className="flex-1">
                      <div className="flex items-start justify-between">
                        <div>
                          <p className="font-medium text-neutral-900 dark:text-neutral-100">{activity.action}</p>
                          {activity.details && (
                            <p className="mt-1 text-sm text-neutral-600 dark:text-neutral-400">{activity.details}</p>
                          )}
                        </div>
                        <span className="text-sm text-neutral-500 dark:text-neutral-400">
                          {formatDistanceToNow(new Date(activityTimestamp), { addSuffix: true })}
                        </span>
                      </div>
                    </div>
                  </div>
                </div>
                );
              })}
            </div>
          </div>
          </div>
        )}
      </div>

      {regeneratingPost && projectId && (
        <RegeneratePostDialog
          projectId={projectId}
          postId={regeneratingPost.id}
          targetPlatform={regeneratingPost.targetPlatform}
          onClose={() => setRegeneratingPost(null)}
          onRegenerated={() => {
            queryClient.invalidateQueries({ queryKey: ['posts', 'project', projectId] });
            queryClient.invalidateQueries({ queryKey: ['runs', projectId] });
            // Regenerating spends credits: refresh the balance shown in the header.
            queryClient.invalidateQueries({ queryKey: ['credits'] });
          }}
        />
      )}

      {viewingPostId && (
        <PostViewDialog
          postId={viewingPostId}
          index={Math.max(0, filteredPosts.findIndex((p) => p.id === viewingPostId))}
          total={filteredPosts.length}
          onClose={() => setViewingPostId(null)}
        />
      )}
    </div>
  );
}
