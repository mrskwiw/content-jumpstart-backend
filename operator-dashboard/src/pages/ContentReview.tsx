import { useState, useMemo, useCallback } from 'react';
import { useSearchParams } from 'react-router-dom';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import { useSingleFlight } from '@/hooks/useSingleFlight';
import {
  Search,
  Filter,
  LayoutGrid,
  List,
  Maximize2,
  CheckCircle2,
  RefreshCw,
  Edit2,
  Save,
  X,
  Eye,
} from 'lucide-react';
import { postsApi } from '@/api/posts';
import { projectsApi } from '@/api/projects';
import { clientsApi } from '@/api/clients';
import { generatorApi } from '@/api/generator';
import { getHttpStatus } from '@/api/errors';
import PostReviewPanel from '@/components/review/PostReviewPanel';
import { PostFullViewDialog } from '@/components/review/PostFullViewDialog';
import { AccessibleOverlay, OverlayTitle } from '@/components/ui/AccessibleOverlay';
import { Button } from '@/components/ui/Button';
import { PostVisualButton } from '@/components/media/PostVisualButton';
import { ImagePostBadge } from '@/components/media/ImagePostBadge';
import { displayContent, isImagePost } from '@/utils/postFormat';
import {
  approvalBadge,
  approvalSummary,
  approvePosts,
  groupByProject,
  regenerateFailureMessage,
  regenerationCost,
  resultsCountLabel,
  reviewActionError,
  type PostWithContext,
  type StatusFilter,
} from '@/pages/contentReviewHelpers';
import type { PostDraft, Project, Client, Run } from '@/types/domain';
import type { PaginatedResponse } from '@/types/pagination';

type ViewMode = 'grid' | 'list' | 'full';

const VIEW_MODES: readonly ViewMode[] = ['grid', 'list', 'full'];
const STATUS_FILTERS: readonly StatusFilter[] = ['all', 'pending', 'approved', 'flagged', 'archived'];

/** What the grid/list/full views show when no post matches. */
function EmptyPosts({ hasActiveFilters, tight }: { hasActiveFilters: boolean; tight?: boolean }) {
  return (
    <div className={tight ? 'p-12 text-center' : 'col-span-full rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-12 text-center'}>
      <Search className="mx-auto h-12 w-12 text-neutral-400 dark:text-neutral-600" />
      {hasActiveFilters ? (
        <>
          <p className="mt-4 text-sm text-neutral-600 dark:text-neutral-400">No posts found</p>
          <p className="mt-1 text-xs text-neutral-500 dark:text-neutral-400">Try adjusting your filters</p>
        </>
      ) : (
        <>
          <p className="mt-4 text-sm text-neutral-600 dark:text-neutral-400">Nothing is awaiting review</p>
          <p className="mt-1 text-xs text-neutral-500 dark:text-neutral-400">
            Posts appear here once a project reaches quality review.
          </p>
        </>
      )}
    </div>
  );
}

export default function ContentReview() {
  const queryClient = useQueryClient();
  // View mode, status filter and the Pending-review toggle live in the URL so a reload, Back
  // or a shared link keeps the reviewer's place. Defaults are left out of the URL.
  const [searchParams, setSearchParams] = useSearchParams();
  const viewMode: ViewMode = VIEW_MODES.find((v) => v === searchParams.get('view')) ?? 'grid';
  const statusFilter: StatusFilter = STATUS_FILTERS.find((v) => v === searchParams.get('status')) ?? 'all';
  const reviewFilter: 'all' | 'pending' = searchParams.get('review') === 'pending' ? 'pending' : 'all';
  const setUrlParam = useCallback(
    (key: string, value: string | null) => {
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev);
          if (value === null) next.delete(key);
          else next.set(key, value);
          return next;
        },
        { replace: true },
      );
    },
    [setSearchParams],
  );
  const setViewMode = (mode: ViewMode) => setUrlParam('view', mode === 'grid' ? null : mode);
  const setStatusFilter = (status: StatusFilter) => setUrlParam('status', status === 'all' ? null : status);
  const setReviewFilter = (review: 'all' | 'pending') => setUrlParam('review', review === 'pending' ? 'pending' : null);
  const [searchQuery, setSearchQuery] = useState('');
  const [clientFilter, setClientFilter] = useState('all');
  const [projectFilter, setProjectFilter] = useState('all');
  const [platformFilter, setPlatformFilter] = useState('all');
  const [selectedPosts, setSelectedPosts] = useState<string[]>([]);
  const [editingPostId, setEditingPostId] = useState<string | null>(null);
  const [editContent, setEditContent] = useState('');
  const [saveError, setSaveError] = useState<string | null>(null);
  const [fullViewPost, setFullViewPost] = useState<PostWithContext | null>(null);
  // Posts awaiting the regenerate confirm (regeneration spends credits).
  const [regenTargets, setRegenTargets] = useState<PostWithContext[] | null>(null);

  // Fetch data
  const { data: postsResponse, isError: postsError } = useQuery<PaginatedResponse<PostDraft>>({
    queryKey: ['posts'],
    queryFn: () => postsApi.list({ page_size: 500 }),
    staleTime: 0,
    gcTime: 0, // Disable caching entirely
  });

  const { data: projectsResponse, isError: projectsError } = useQuery<PaginatedResponse<Project>>({
    queryKey: ['projects'],
    queryFn: () => projectsApi.list(),
  });

  const { data: clients = [], isError: clientsError } = useQuery<Client[]>({
    queryKey: ['clients'],
    queryFn: () => clientsApi.list(),
  });

  const posts: PostDraft[] = postsResponse?.items ?? [];
  const projects: Project[] = projectsResponse?.items ?? [];

  const refreshPosts = () => queryClient.invalidateQueries({ queryKey: ['posts'] });

  const updatePostMutation = useMutation({
    mutationFn: ({ postId, content }: { postId: string; content: string }) =>
      postsApi.update(postId, { content }),
    onMutate: () => setSaveError(null),
    onSuccess: () => {
      setEditingPostId(null);
      setEditContent('');
      toast.success('Post saved');
      void refreshPosts();
    },
    onError: (error: unknown) => {
      // Keep the editor open (and the unsaved text) so nothing is lost.
      setSaveError(reviewActionError(error, 'Could not save the post. Your edit was not saved. Try again.'));
    },
  });

  const approveMutation = useMutation({
    mutationFn: (targets: PostWithContext[]) => approvePosts(targets),
    onSuccess: (result) => {
      if (result.ok === 0 && result.failed === 0) {
        toast.info('Already approved');
      } else if (result.failed > 0) {
        toast.error(approvalSummary(result));
      } else {
        toast.success(approvalSummary(result));
      }
      setSelectedPosts([]);
      void refreshPosts();
    },
  });

  // One regenerate call per project (the endpoint takes a single project_id). A failed call
  // doesn't hide the projects already regenerated (and charged); a 429 stops the rest.
  const regenerateMutation = useMutation({
    mutationFn: async (targets: PostWithContext[]): Promise<{ runs: Run[]; error: unknown; projects: number }> => {
      const groups = groupByProject(targets);
      const runs: Run[] = [];
      let error: unknown = null;
      for (const [projectId, group] of groups) {
        try {
          runs.push(await generatorApi.regenerate({ projectId, postIds: group.map(p => p.id) }));
        } catch (err) {
          error = error ?? err;
          if (getHttpStatus(err) === 429) break;
        }
      }
      return { runs, error, projects: groups.size };
    },
    onSuccess: ({ runs, error, projects }) => {
      if (error !== null) {
        const message = regenerateFailureMessage(error, runs.length > 0);
        toast.error(runs.length > 0 ? `${message} (${runs.length} of ${projects} projects regenerated)` : message);
      } else if (runs.some(run => run.status === 'failed' || run.status === 'partial')) {
        toast.error('Some posts could not be regenerated. If credits were charged, check your balance — failed runs are normally refunded.');
      } else if (runs.some(run => run.status === 'running' || run.status === 'pending')) {
        toast.info(
          'This regeneration is still being confirmed. Check the posts again in a few minutes before regenerating them.'
        );
      } else {
        toast.success('Regeneration finished. Review the posts to see the new versions.');
      }
    },
    onSettled: () => {
      setRegenTargets(null);
      setSelectedPosts([]);
      void refreshPosts();
    },
  });

  // Synchronous double-click guards: isPending flips a tick after the click.
  const saveOnce = useSingleFlight((vars: { postId: string; content: string }) =>
    updatePostMutation.mutateAsync(vars),
  );
  const regenerateOnce = useSingleFlight((targets: PostWithContext[]) =>
    regenerateMutation.mutateAsync(targets),
  );

  // Enrich posts with context
  const postsWithContext: PostWithContext[] = useMemo(() => {
    // SECURITY FIX: Use deterministic hash instead of Math.random() for React purity (TR-016)
    return posts.map(post => {
      const project = projects.find(p => p.id === post.projectId);
      const client = project ? clients.find(c => c.id === project.clientId) : undefined;

      return {
        ...post,
        projectName: project?.name,
        clientName: client?.name,
        wordCount: (post as { wordCount?: number }).wordCount ?? (post.content?.split(' ').length ?? 0),
        // Real values (BUGS #276): status used to be derived from a hash-based fake
        // quality score, and `platform` was never set, so its filter matched nothing.
        status: post.status ?? 'pending',
        platform: post.targetPlatform ?? undefined,
        // Snake_case in the batched list payload; surface it as the team-review badge.
        approvalStatus: (post as { approval_status?: string | null }).approval_status ?? null,
        mediaAssetId: post.mediaAssetId ?? null,
        imageAltText: post.imageAltText ?? null,
      };
    });
  }, [posts, projects, clients]);

  // Apply filters
  const filteredPosts = useMemo(() => {
    let filtered = postsWithContext;

    // FIRST: Only show posts from projects in QA status (needs review)
    filtered = filtered.filter(post => {
      const project = projects.find(p => p.id === post.projectId);
      return project?.status === 'qa';
    });

    // Search filter
    if (searchQuery) {
      const query = searchQuery.toLowerCase();
      filtered = filtered.filter(post =>
        post.content.toLowerCase().includes(query) ||
        post.clientName?.toLowerCase().includes(query) ||
        post.projectName?.toLowerCase().includes(query)
      );
    }

    // Status filter
    if (statusFilter !== 'all') {
      filtered = filtered.filter(post => post.status === statusFilter);
    }

    // Client filter
    if (clientFilter !== 'all') {
      filtered = filtered.filter(post => post.clientName === clientFilter);
    }

    // Project filter
    if (projectFilter !== 'all') {
      filtered = filtered.filter(post => post.projectName === projectFilter);
    }

    // Platform filter
    if (platformFilter !== 'all') {
      filtered = filtered.filter(post => post.platform === platformFilter);
    }

    // Pending-review filter — real team-review state (COLLAB-01), distinct from the mock
    // quality `status` above. Scope is precisely `status === 'pending'`: posts an editor has
    // SUBMITTED and that now await a manager's approve/reject decision. A never-submitted post
    // (approvalStatus null) is deliberately NOT included — it isn't awaiting a reviewer yet.
    if (reviewFilter === 'pending') {
      filtered = filtered.filter(post => post.approvalStatus === 'pending');
    }

    return filtered;
  }, [postsWithContext, projects, searchQuery, statusFilter, clientFilter, projectFilter, platformFilter, reviewFilter]);

  // Count of posts pending a review decision (same QA-project gating as the grid), for the
  // toggle badge — independent of the currently-applied filters.
  const pendingReviewCount = useMemo(
    () =>
      postsWithContext.filter(
        post =>
          post.approvalStatus === 'pending' &&
          projects.find(p => p.id === post.projectId)?.status === 'qa',
      ).length,
    [postsWithContext, projects],
  );

  // False when nothing is filtered out, so an empty list means nothing is awaiting review.
  const hasActiveFilters =
    searchQuery !== '' ||
    statusFilter !== 'all' ||
    clientFilter !== 'all' ||
    projectFilter !== 'all' ||
    platformFilter !== 'all' ||
    reviewFilter !== 'all';

  // Get unique values for filters
  const uniqueClients = useMemo(() =>
    Array.from(new Set(postsWithContext.map(p => p.clientName).filter(Boolean))),
    [postsWithContext]
  );

  const uniqueProjects = useMemo(() => {
    const filtered = clientFilter === 'all'
      ? postsWithContext
      : postsWithContext.filter(p => p.clientName === clientFilter);
    return Array.from(new Set(filtered.map(p => p.projectName).filter(Boolean)));
  }, [postsWithContext, clientFilter]);

  // Error state — placed after all hooks so the hook order stays stable across the
  // loaded→error transition (Rules of Hooks).
  if (postsError || projectsError || clientsError) {
    return (
      <div className="flex items-center justify-center h-64 text-red-500">
        <span>Failed to load content. Please refresh the page.</span>
      </div>
    );
  }

  // Handle inline editing
  const handleStartEdit = (post: PostWithContext) => {
    setEditingPostId(post.id);
    setEditContent(post.content);
    setSaveError(null);
  };

  const handleSaveEdit = () => {
    if (editingPostId) {
      void saveOnce({ postId: editingPostId, content: editContent });
    }
  };

  const handleCancelEdit = () => {
    setEditingPostId(null);
    setEditContent('');
    setSaveError(null);
  };

  // Handle selection
  const handleSelectPost = (postId: string) => {
    setSelectedPosts(prev =>
      prev.includes(postId) ? prev.filter(id => id !== postId) : [...prev, postId]
    );
  };

  const handleSelectAll = () => {
    if (selectedPosts.length === filteredPosts.length) {
      setSelectedPosts([]);
    } else {
      setSelectedPosts(filteredPosts.map(p => p.id));
    }
  };

  // Bulk actions. Flag and Export were removed: there is no endpoint to flag a post or to
  // export a selection of posts (deliverable export is per project, in the wizard).
  const selectedPostObjects = postsWithContext.filter(post => selectedPosts.includes(post.id));

  const handleBulkApprove = () => {
    approveMutation.mutate(selectedPostObjects);
  };

  // Image posts can't be regenerated as text (the backend refuses them), so they are left out.
  const handleBulkRegenerate = () => {
    const targets = selectedPostObjects.filter(post => !isImagePost(post));
    if (targets.length === 0) {
      toast.error("Image posts can't be regenerated. Edit the caption instead.");
      return;
    }
    setRegenTargets(targets);
  };

  const skippedImagePosts = regenTargets
    ? selectedPostObjects.filter(post => isImagePost(post)).length
    : 0;
  const regenCost = regenTargets ? regenerationCost(regenTargets) : 0;

  return (
    <div className="space-y-6">
      {/* Header */}
      <header>
        <h1 className="text-2xl font-semibold text-neutral-900 dark:text-neutral-100">Content Review</h1>
        <p className="text-sm text-neutral-600 dark:text-neutral-400">
          Review and approve content from projects in QA status
        </p>
      </header>

      {/* Filters Bar */}
      <div className="space-y-4 rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-4">
        {/* Search and View Toggle */}
        <div className="flex items-center justify-between">
          <div className="flex flex-1 items-center gap-4">
            {/* Search */}
            <div className="relative flex-1 max-w-md">
              <Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-neutral-400 dark:text-neutral-500" />
              <input
                type="search"
                aria-label="Search posts, clients and projects"
                placeholder="Search posts, clients, projects..."
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                className="w-full rounded-lg border border-neutral-300 dark:border-neutral-600 bg-white dark:bg-neutral-900 text-neutral-900 dark:text-neutral-100 py-2 pl-10 pr-4 text-sm placeholder-neutral-400 dark:placeholder-neutral-500 focus:border-primary-500 dark:focus:border-primary-400 focus:outline-none focus:ring-1 focus:ring-primary-500 dark:focus:ring-primary-400"
              />
            </div>

            {/* Status Tabs */}
            <div className="flex items-center gap-2">
              {(['all', 'pending', 'approved', 'flagged'] as StatusFilter[]).map((status) => (
                <button
                  key={status}
                  onClick={() => setStatusFilter(status)}
                  className={`rounded-lg px-3 py-2 text-sm font-medium ${
                    statusFilter === status
                      ? 'bg-primary-600 dark:bg-primary-500 text-white hover:bg-primary-700 dark:hover:bg-primary-600'
                      : 'bg-neutral-100 dark:bg-neutral-800 text-neutral-700 dark:text-neutral-300 hover:bg-neutral-200 dark:hover:bg-neutral-700'
                  }`}
                >
                  {status.charAt(0).toUpperCase() + status.slice(1)}
                </button>
              ))}
              {/* Real team-review filter (COLLAB-01), separate from the quality tabs above.
                  "Pending review" = submitted & awaiting a manager's decision (status pending). */}
              <button
                onClick={() => setReviewFilter(reviewFilter === 'pending' ? 'all' : 'pending')}
                aria-pressed={reviewFilter === 'pending'}
                title="Posts submitted for review that await an approve/reject decision"
                className={`rounded-lg px-3 py-2 text-sm font-medium ${
                  reviewFilter === 'pending'
                    ? 'bg-amber-500 dark:bg-amber-600 text-white hover:bg-amber-600 dark:hover:bg-amber-700'
                    : 'bg-neutral-100 dark:bg-neutral-800 text-neutral-700 dark:text-neutral-300 hover:bg-neutral-200 dark:hover:bg-neutral-700'
                }`}
              >
                Pending review{pendingReviewCount > 0 ? ` (${pendingReviewCount})` : ''}
              </button>
            </div>
          </div>

          {/* View Toggle */}
          <div className="flex items-center gap-2">
            <button
              onClick={() => setViewMode('grid')}
              aria-label="Grid view"
              aria-pressed={viewMode === 'grid'}
              className={`rounded-lg p-2 ${
                viewMode === 'grid'
                  ? 'bg-primary-100 dark:bg-primary-900/20 text-primary-600 dark:text-primary-400'
                  : 'text-neutral-600 dark:text-neutral-400 hover:bg-neutral-100 dark:hover:bg-neutral-800'
              }`}
            >
              <LayoutGrid className="h-4 w-4" />
            </button>
            <button
              onClick={() => setViewMode('list')}
              aria-label="List view"
              aria-pressed={viewMode === 'list'}
              className={`rounded-lg p-2 ${
                viewMode === 'list'
                  ? 'bg-primary-100 dark:bg-primary-900/20 text-primary-600 dark:text-primary-400'
                  : 'text-neutral-600 dark:text-neutral-400 hover:bg-neutral-100 dark:hover:bg-neutral-800'
              }`}
            >
              <List className="h-4 w-4" />
            </button>
            <button
              onClick={() => setViewMode('full')}
              aria-label="Full view"
              aria-pressed={viewMode === 'full'}
              className={`rounded-lg p-2 ${
                viewMode === 'full'
                  ? 'bg-primary-100 dark:bg-primary-900/20 text-primary-600 dark:text-primary-400'
                  : 'text-neutral-600 dark:text-neutral-400 hover:bg-neutral-100 dark:hover:bg-neutral-800'
              }`}
            >
              <Maximize2 className="h-4 w-4" />
            </button>
          </div>
        </div>

        {/* Advanced Filters */}
        <div className="flex items-center gap-3">
          <Filter className="h-4 w-4 text-neutral-600 dark:text-neutral-400" />

          {/* Client Filter */}
          <select
            aria-label="Filter by client"
            value={clientFilter}
            onChange={(e) => {
              setClientFilter(e.target.value);
              setProjectFilter('all'); // Reset project filter when client changes
            }}
            className="rounded-lg border border-neutral-300 dark:border-neutral-600 bg-white dark:bg-neutral-900 text-neutral-900 dark:text-neutral-100 px-3 py-2 text-sm focus:border-primary-500 dark:focus:border-primary-400 focus:outline-none focus:ring-1 focus:ring-primary-500 dark:focus:ring-primary-400"
          >
            <option value="all">All Clients</option>
            {uniqueClients.map(client => (
              <option key={client} value={client}>{client}</option>
            ))}
          </select>

          {/* Project Filter */}
          <select
            aria-label="Filter by project"
            value={projectFilter}
            onChange={(e) => setProjectFilter(e.target.value)}
            className="rounded-lg border border-neutral-300 dark:border-neutral-600 bg-white dark:bg-neutral-900 text-neutral-900 dark:text-neutral-100 px-3 py-2 text-sm focus:border-primary-500 dark:focus:border-primary-400 focus:outline-none focus:ring-1 focus:ring-primary-500 dark:focus:ring-primary-400 disabled:opacity-50"
            disabled={clientFilter === 'all' && uniqueProjects.length === 0}
          >
            <option value="all">All Projects</option>
            {uniqueProjects.map(project => (
              <option key={project} value={project}>{project}</option>
            ))}
          </select>

          {/* Platform Filter */}
          <select
            aria-label="Filter by platform"
            value={platformFilter}
            onChange={(e) => setPlatformFilter(e.target.value)}
            className="rounded-lg border border-neutral-300 dark:border-neutral-600 bg-white dark:bg-neutral-900 text-neutral-900 dark:text-neutral-100 px-3 py-2 text-sm focus:border-primary-500 dark:focus:border-primary-400 focus:outline-none focus:ring-1 focus:ring-primary-500 dark:focus:ring-primary-400"
          >
            <option value="all">All Platforms</option>
            <option value="linkedin">LinkedIn</option>
            <option value="twitter">Microblog</option>
            <option value="facebook">Facebook</option>
            <option value="blog">Blog</option>
          </select>

        </div>
      </div>

      {/* Bulk Actions Bar */}
      {selectedPosts.length > 0 && (
        <div className="flex items-center justify-between rounded-lg border border-primary-200 dark:border-primary-700 bg-primary-50 dark:bg-primary-900/20 p-4">
          <div className="flex items-center gap-2">
            <span className="text-sm font-medium text-primary-900 dark:text-primary-100">
              {selectedPosts.length} post{selectedPosts.length !== 1 ? 's' : ''} selected
            </span>
          </div>
          <div className="flex items-center gap-2">
            <button
              onClick={handleBulkApprove}
              disabled={approveMutation.isPending}
              className="inline-flex items-center gap-2 rounded-lg bg-emerald-600 dark:bg-emerald-500 px-3 py-2 text-sm font-medium text-white hover:bg-emerald-700 dark:hover:bg-emerald-600 disabled:opacity-50"
            >
              <CheckCircle2 className="h-4 w-4" />
              Approve
            </button>
            <button
              onClick={handleBulkRegenerate}
              disabled={regenerateMutation.isPending}
              className="inline-flex items-center gap-2 rounded-lg border border-neutral-300 dark:border-neutral-600 bg-white dark:bg-neutral-900 px-3 py-2 text-sm font-medium text-neutral-700 dark:text-neutral-300 hover:bg-neutral-50 dark:hover:bg-neutral-800 disabled:opacity-50"
            >
              <RefreshCw className="h-4 w-4" />
              Regenerate
            </button>
          </div>
        </div>
      )}

      {/* Results Count */}
      <div className="flex items-center justify-between text-sm text-neutral-600 dark:text-neutral-400">
        <span>
          {resultsCountLabel(filteredPosts.length, statusFilter)}
        </span>
        {viewMode === 'list' && (
          <button
            onClick={handleSelectAll}
            className="text-primary-600 dark:text-primary-400 hover:text-primary-700 dark:hover:text-primary-300"
          >
            {selectedPosts.length === filteredPosts.length ? 'Deselect All' : 'Select All'}
          </button>
        )}
      </div>

      {/* Content Display */}
      {viewMode === 'grid' && (
        <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
          {filteredPosts.map((post, index) => (
            <div
              key={post.id}
              data-testid="review-card"
              className={`rounded-lg border bg-white dark:bg-neutral-900 p-4 transition-shadow hover:shadow-md ${
                selectedPosts.includes(post.id) ? 'border-primary-500 dark:border-primary-400 ring-2 ring-primary-200 dark:ring-primary-800' : 'border-neutral-200 dark:border-neutral-700'
              }`}
            >
              {/* Header */}
              <div className="mb-3 flex items-start justify-between">
                <div className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    aria-label={`Select post ${index + 1}`}
                    checked={selectedPosts.includes(post.id)}
                    onChange={() => handleSelectPost(post.id)}
                    className="rounded text-primary-600 dark:text-primary-500 focus:ring-primary-500 dark:focus:ring-primary-400"
                  />
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="inline-flex items-center rounded-full bg-primary-100 dark:bg-primary-900/20 px-2 py-0.5 text-xs font-medium text-primary-800 dark:text-primary-300">
                      {post.platform || 'LinkedIn'}
                    </span>
                    {post.templateId && (
                      <span className="inline-flex items-center rounded-full bg-neutral-100 dark:bg-neutral-800 px-2 py-0.5 text-xs font-medium text-neutral-800 dark:text-neutral-300">
                        T{post.templateId}
                      </span>
                    )}
                    {approvalBadge(post.approvalStatus) && (
                      <span
                        className={`inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium ${approvalBadge(post.approvalStatus)!.cls}`}
                      >
                        {approvalBadge(post.approvalStatus)!.label}
                      </span>
                    )}
                  </div>
                </div>
              </div>

              {/* Content */}
              {editingPostId === post.id ? (
                <div className="space-y-2">
                  <textarea
                    aria-label="Edit post content"
                    value={editContent}
                    onChange={(e) => setEditContent(e.target.value)}
                    className="w-full rounded-lg border border-neutral-300 dark:border-neutral-600 bg-white dark:bg-neutral-900 text-neutral-900 dark:text-neutral-100 p-2 text-sm focus:border-primary-500 dark:focus:border-primary-400 focus:outline-none focus:ring-1 focus:ring-primary-500 dark:focus:ring-primary-400"
                    rows={8}
                  />
                  {saveError && (
                    <p role="alert" className="text-xs text-red-600 dark:text-red-400">{saveError}</p>
                  )}
                  <div className="flex items-center gap-2">
                    <button
                      onClick={handleSaveEdit}
                      disabled={updatePostMutation.isPending}
                      className="inline-flex items-center gap-1 rounded-lg bg-primary-600 dark:bg-primary-500 px-3 py-1.5 text-sm font-medium text-white hover:bg-primary-700 dark:hover:bg-primary-600 disabled:opacity-50"
                    >
                      <Save className="h-3 w-3" />
                      {updatePostMutation.isPending ? 'Saving...' : 'Save'}
                    </button>
                    <button
                      onClick={handleCancelEdit}
                      disabled={updatePostMutation.isPending}
                      className="inline-flex items-center gap-1 rounded-lg border border-neutral-300 dark:border-neutral-600 bg-white dark:bg-neutral-900 px-3 py-1.5 text-sm font-medium text-neutral-700 dark:text-neutral-300 hover:bg-neutral-50 dark:hover:bg-neutral-800 disabled:opacity-50"
                    >
                      <X className="h-3 w-3" />
                      Cancel
                    </button>
                  </div>
                </div>
              ) : (
                <div className="space-y-1">
                  <ImagePostBadge postFormat={post.postFormat} />
                  <p className="line-clamp-6 text-sm text-neutral-900 dark:text-neutral-100">{displayContent(post)}</p>
                </div>
              )}

              {/* Metadata */}
              <div className="mt-3 space-y-2 border-t border-neutral-200 dark:border-neutral-700 pt-3">
                <div className="flex items-center justify-between text-xs text-neutral-600 dark:text-neutral-400">
                  <span>{post.clientName}</span>
                  <span>{post.wordCount}w</span>
                </div>
                <div className="text-xs text-neutral-500 dark:text-neutral-400">{post.projectName}</div>
              </div>

              {/* Actions */}
              {editingPostId !== post.id && (
                <div className="mt-3 flex items-center justify-between border-t border-neutral-200 dark:border-neutral-700 pt-3">
                  <div className="flex items-center gap-2">
                    <button
                      onClick={() => handleStartEdit(post)}
                      className="inline-flex items-center gap-1 text-xs text-primary-600 dark:text-primary-400 hover:text-primary-700 dark:hover:text-primary-300"
                    >
                      <Edit2 className="h-3 w-3" />
                      Edit
                    </button>
                    <button
                      onClick={() => setFullViewPost(post)}
                      className="inline-flex items-center gap-1 text-xs text-neutral-600 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-neutral-100"
                    >
                      <Eye className="h-3 w-3" />
                      View Full
                    </button>
                    <PostVisualButton
                      post={{ id: post.id, content: post.content, targetPlatform: post.platform, mediaAssetId: post.mediaAssetId, imageAltText: post.imageAltText }}
                    />
                  </div>
                  <div className="flex items-center gap-2">
                    {post.status !== 'approved' && (
                      <button
                        onClick={() => approveMutation.mutate([post])}
                        disabled={approveMutation.isPending}
                        className="text-xs text-emerald-600 dark:text-emerald-400 hover:text-emerald-700 dark:hover:text-emerald-300 disabled:opacity-50"
                      >
                        Approve
                      </button>
                    )}
                    {post.status === 'flagged' && !isImagePost(post) && (
                      <button
                        onClick={() => setRegenTargets([post])}
                        className="inline-flex items-center gap-1 text-xs text-amber-600 dark:text-amber-400 hover:text-amber-700 dark:hover:text-amber-300"
                      >
                        <RefreshCw className="h-3 w-3" />
                        Regen
                      </button>
                    )}
                  </div>
                </div>
              )}
            </div>
          ))}

          {filteredPosts.length === 0 && <EmptyPosts hasActiveFilters={hasActiveFilters} />}
        </div>
      )}

      {viewMode === 'list' && (
        <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900">
          <div className="overflow-x-auto">
            <table className="min-w-full divide-y divide-neutral-200 dark:divide-neutral-700">
              <thead className="bg-neutral-50 dark:bg-neutral-800">
                <tr>
                  <th className="px-6 py-3 text-left">
                    <input
                      type="checkbox"
                      aria-label="Select all posts"
                      checked={selectedPosts.length === filteredPosts.length && filteredPosts.length > 0}
                      onChange={handleSelectAll}
                      className="rounded text-primary-600 dark:text-primary-500 focus:ring-primary-500 dark:focus:ring-primary-400"
                    />
                  </th>
                  <th className="px-6 py-3 text-left text-xs font-medium uppercase tracking-wider text-neutral-600 dark:text-neutral-400">
                    Post Excerpt
                  </th>
                  <th className="px-6 py-3 text-left text-xs font-medium uppercase tracking-wider text-neutral-600 dark:text-neutral-400">
                    Client / Project
                  </th>
                  <th className="px-6 py-3 text-left text-xs font-medium uppercase tracking-wider text-neutral-600 dark:text-neutral-400">
                    Platform
                  </th>
                  <th className="px-6 py-3 text-left text-xs font-medium uppercase tracking-wider text-neutral-600 dark:text-neutral-400">
                    Words
                  </th>
                  <th className="px-6 py-3 text-left text-xs font-medium uppercase tracking-wider text-neutral-600 dark:text-neutral-400">
                    Quality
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
                {filteredPosts.map((post, index) => (
                  <tr
                    key={post.id}
                    className={`hover:bg-neutral-50 dark:hover:bg-neutral-800 ${
                      selectedPosts.includes(post.id) ? 'bg-primary-50 dark:bg-primary-900/20' : ''
                    }`}
                  >
                    <td className="whitespace-nowrap px-6 py-4">
                      <input
                        type="checkbox"
                        aria-label={`Select post ${index + 1}`}
                        checked={selectedPosts.includes(post.id)}
                        onChange={() => handleSelectPost(post.id)}
                        className="rounded text-primary-600 dark:text-primary-500 focus:ring-primary-500 dark:focus:ring-primary-400"
                      />
                    </td>
                    <td className="px-6 py-4">
                      <p className="line-clamp-2 max-w-md text-sm text-neutral-900 dark:text-neutral-100">
                        {post.content.substring(0, 150)}...
                      </p>
                    </td>
                    <td className="whitespace-nowrap px-6 py-4">
                      <div className="text-sm">
                        <p className="font-medium text-neutral-900 dark:text-neutral-100">{post.clientName}</p>
                        <p className="text-neutral-600 dark:text-neutral-400">{post.projectName}</p>
                      </div>
                    </td>
                    <td className="whitespace-nowrap px-6 py-4">
                      <span className="inline-flex items-center rounded-full bg-primary-100 dark:bg-primary-900/20 px-2.5 py-0.5 text-xs font-medium text-primary-800 dark:text-primary-300">
                        {post.platform || 'LinkedIn'}
                      </span>
                    </td>
                    <td className="whitespace-nowrap px-6 py-4 text-sm text-neutral-900 dark:text-neutral-100">
                      {post.wordCount}
                    </td>
                    <td className="whitespace-nowrap px-6 py-4">
                    </td>
                    <td className="whitespace-nowrap px-6 py-4">
                      <span
                        className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-medium ${
                          post.status === 'approved'
                            ? 'bg-emerald-100 dark:bg-emerald-900/20 text-emerald-800 dark:text-emerald-300'
                            : post.status === 'flagged'
                            ? 'bg-red-100 dark:bg-red-900/20 text-red-800 dark:text-red-300'
                            : 'bg-amber-100 dark:bg-amber-900/20 text-amber-800 dark:text-amber-300'
                        }`}
                      >
                        {post.status}
                      </span>
                    </td>
                    <td className="whitespace-nowrap px-6 py-4 text-right">
                      <div className="flex items-center justify-end gap-2">
                        <button
                          onClick={() => handleStartEdit(post)}
                          className="text-sm text-primary-600 dark:text-primary-400 hover:text-primary-700 dark:hover:text-primary-300"
                        >
                          Edit
                        </button>
                        <button
                          onClick={() => setFullViewPost(post)}
                          className="text-sm text-neutral-600 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-neutral-100"
                        >
                          View
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {filteredPosts.length === 0 && <EmptyPosts hasActiveFilters={hasActiveFilters} tight />}
        </div>
      )}

      {viewMode === 'full' && (
        <div className="space-y-4">
          {filteredPosts.map((post, index) => (
            <div
              key={post.id}
              className={`rounded-lg border bg-white dark:bg-neutral-900 p-6 ${
                selectedPosts.includes(post.id) ? 'border-primary-500 dark:border-primary-400 ring-2 ring-primary-200 dark:ring-primary-800' : 'border-neutral-200 dark:border-neutral-700'
              }`}
            >
              {/* Header */}
              <div className="mb-4 flex items-start justify-between">
                <div className="flex items-start gap-4">
                  <input
                    type="checkbox"
                    aria-label={`Select post ${index + 1}`}
                    checked={selectedPosts.includes(post.id)}
                    onChange={() => handleSelectPost(post.id)}
                    className="mt-1 rounded text-primary-600 dark:text-primary-500 focus:ring-primary-500 dark:focus:ring-primary-400"
                  />
                  <div>
                    <div className="flex items-center gap-2">
                      <h2 className="font-semibold text-neutral-900 dark:text-neutral-100">{post.clientName}</h2>
                      <span className="text-sm text-neutral-600 dark:text-neutral-400">→</span>
                      <span className="text-sm text-neutral-600 dark:text-neutral-400">{post.projectName}</span>
                    </div>
                    <div className="mt-2 flex items-center gap-2">
                      <span className="inline-flex items-center rounded-full bg-primary-100 dark:bg-primary-900/20 px-2.5 py-0.5 text-xs font-medium text-primary-800 dark:text-primary-300">
                        {post.platform || 'LinkedIn'}
                      </span>
                      {post.templateId && (
                        <span className="inline-flex items-center rounded-full bg-neutral-100 dark:bg-neutral-800 px-2.5 py-0.5 text-xs font-medium text-neutral-800 dark:text-neutral-300">
                          Template {post.templateId}
                        </span>
                      )}
                      {approvalBadge(post.approvalStatus) && (
                        <span
                          className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-medium ${approvalBadge(post.approvalStatus)!.cls}`}
                        >
                          {approvalBadge(post.approvalStatus)!.label}
                        </span>
                      )}
                      <span className="text-xs text-neutral-600 dark:text-neutral-400">{post.wordCount} words</span>
                    </div>
                  </div>
                </div>
                <div className="flex items-center gap-3">
                  <span
                    className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-medium ${
                      post.status === 'approved'
                        ? 'bg-emerald-100 dark:bg-emerald-900/20 text-emerald-800 dark:text-emerald-300'
                        : post.status === 'flagged'
                        ? 'bg-red-100 dark:bg-red-900/20 text-red-800 dark:text-red-300'
                        : 'bg-amber-100 dark:bg-amber-900/20 text-amber-800 dark:text-amber-300'
                    }`}
                  >
                    {post.status}
                  </span>
                </div>
              </div>

              {/* Content */}
              {editingPostId === post.id ? (
                <div className="space-y-3">
                  <textarea
                    aria-label="Edit post content"
                    value={editContent}
                    onChange={(e) => setEditContent(e.target.value)}
                    className="w-full rounded-lg border border-neutral-300 dark:border-neutral-600 bg-white dark:bg-neutral-900 text-neutral-900 dark:text-neutral-100 p-3 text-sm focus:border-primary-500 dark:focus:border-primary-400 focus:outline-none focus:ring-1 focus:ring-primary-500 dark:focus:ring-primary-400"
                    rows={12}
                  />
                  {saveError && (
                    <p role="alert" className="text-sm text-red-600 dark:text-red-400">{saveError}</p>
                  )}
                  <div className="flex items-center gap-2">
                    <button
                      onClick={handleSaveEdit}
                      disabled={updatePostMutation.isPending}
                      className="inline-flex items-center gap-2 rounded-lg bg-primary-600 dark:bg-primary-500 px-4 py-2 text-sm font-medium text-white hover:bg-primary-700 dark:hover:bg-primary-600 disabled:opacity-50"
                    >
                      <Save className="h-4 w-4" />
                      {updatePostMutation.isPending ? 'Saving...' : 'Save Changes'}
                    </button>
                    <button
                      onClick={handleCancelEdit}
                      disabled={updatePostMutation.isPending}
                      className="inline-flex items-center gap-2 rounded-lg border border-neutral-300 dark:border-neutral-600 bg-white dark:bg-neutral-900 px-4 py-2 text-sm font-medium text-neutral-700 dark:text-neutral-300 hover:bg-neutral-50 dark:hover:bg-neutral-800 disabled:opacity-50"
                    >
                      <X className="h-4 w-4" />
                      Cancel
                    </button>
                  </div>
                </div>
              ) : (
                <div className="prose prose-sm max-w-none dark:prose-invert">
                  <ImagePostBadge postFormat={post.postFormat} />
                  <p className="whitespace-pre-wrap text-neutral-900 dark:text-neutral-100">{displayContent(post)}</p>
                </div>
              )}

              {/* Team review: approval gate + comments */}
              {editingPostId !== post.id && (
                <div className="mt-4">
                  <PostReviewPanel postId={post.id} />
                </div>
              )}

              {/* Actions */}
              {editingPostId !== post.id && (
                <div className="mt-4 flex items-center justify-between border-t border-neutral-200 dark:border-neutral-700 pt-4">
                  <div className="flex items-center gap-3">
                    <button
                      onClick={() => handleStartEdit(post)}
                      className="inline-flex items-center gap-2 rounded-lg border border-neutral-300 dark:border-neutral-600 bg-white dark:bg-neutral-900 px-3 py-2 text-sm font-medium text-neutral-700 dark:text-neutral-300 hover:bg-neutral-50 dark:hover:bg-neutral-800"
                    >
                      <Edit2 className="h-4 w-4" />
                      Edit Post
                    </button>
                    <PostVisualButton
                      post={{ id: post.id, content: post.content, targetPlatform: post.platform, mediaAssetId: post.mediaAssetId, imageAltText: post.imageAltText }}
                    />
                    {post.status === 'flagged' && !isImagePost(post) && (
                      <button
                        onClick={() => setRegenTargets([post])}
                        className="inline-flex items-center gap-2 rounded-lg border border-neutral-300 dark:border-neutral-600 bg-white dark:bg-neutral-900 px-3 py-2 text-sm font-medium text-neutral-700 dark:text-neutral-300 hover:bg-neutral-50 dark:hover:bg-neutral-800"
                      >
                        <RefreshCw className="h-4 w-4" />
                        Regenerate
                      </button>
                    )}
                  </div>
                  <div className="flex items-center gap-2">
                    {post.status !== 'approved' && (
                      <button
                        onClick={() => approveMutation.mutate([post])}
                        disabled={approveMutation.isPending}
                        className="inline-flex items-center gap-2 rounded-lg bg-emerald-600 dark:bg-emerald-500 px-4 py-2 text-sm font-medium text-white hover:bg-emerald-700 dark:hover:bg-emerald-600 disabled:opacity-50"
                      >
                        <CheckCircle2 className="h-4 w-4" />
                        Approve
                      </button>
                    )}
                  </div>
                </div>
              )}
            </div>
          ))}

          {filteredPosts.length === 0 && <EmptyPosts hasActiveFilters={hasActiveFilters} />}
        </div>
      )}

      <PostFullViewDialog
        post={fullViewPost}
        open={fullViewPost !== null}
        onOpenChange={(open) => {
          if (!open) setFullViewPost(null);
        }}
      />

      {regenTargets && (
        <AccessibleOverlay
          open
          onClose={() => {
            if (!regenerateMutation.isPending) setRegenTargets(null);
          }}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
        >
          <div className="w-full max-w-md rounded-lg bg-white p-6 shadow-xl dark:bg-neutral-900">
            <OverlayTitle className="text-lg font-semibold text-neutral-900 dark:text-neutral-100">
              {regenTargets.length === 1 ? 'Regenerate this post?' : `Regenerate ${regenTargets.length} posts?`}
            </OverlayTitle>
            <p className="mt-2 text-sm text-neutral-600 dark:text-neutral-400">
              This replaces the current text with a new version and uses{' '}
              <span className="font-medium">{regenCost} credits</span>.
            </p>
            {skippedImagePosts > 0 && (
              <p className="mt-2 text-sm text-neutral-600 dark:text-neutral-400">
                {skippedImagePosts} image {skippedImagePosts === 1 ? 'post is' : 'posts are'} left out: edit
                the caption instead.
              </p>
            )}
            <div className="mt-6 flex justify-end gap-2">
              <Button
                variant="secondary"
                onClick={() => setRegenTargets(null)}
                disabled={regenerateMutation.isPending}
              >
                Cancel
              </Button>
              <Button
                variant="primary"
                loading={regenerateMutation.isPending}
                onClick={() => regenerateOnce(regenTargets)}
              >
                Regenerate ({regenCost} credits)
              </Button>
            </div>
          </div>
        </AccessibleOverlay>
      )}
    </div>
  );
}
