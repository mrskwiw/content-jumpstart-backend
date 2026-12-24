import { useQuery } from '@tanstack/react-query';
import { buildRecentActivity } from '@/utils/recentActivity';
import { useNavigateOnce } from '@/hooks/useNavigateOnce';
import { projectsApi } from '@/api/projects';
import { deliverablesApi } from '@/api/deliverables';
import { runsApi } from '@/api/runs';
import { clientsApi } from '@/api/clients';
import type { Project, Deliverable, Run, Client } from '@/types/domain';
import type { PaginatedResponse } from '@/types/pagination';
import {
  FolderKanban,
  CheckCircle2,
  Clock,
  Sparkles,
  FileText,
  Activity,
  Star,
  Calendar,
  FileSearch,
  ArrowRight,
  AlertTriangle,
  type LucideIcon
} from 'lucide-react';
import { formatDistanceToNow } from 'date-fns';
import { QueryErrorState } from '@/components/ui';

/** Shown in place of a metric whose source query failed - never a misleading 0 (Bug #301). */
const UNAVAILABLE = '—';

function StatCard({
  title,
  value,
  icon: Icon,
  trend,
  color = 'primary'
}: {
  title: string;
  value: number | string;
  icon: LucideIcon;
  trend?: string;
  color?: 'primary' | 'emerald' | 'amber' | 'indigo' | 'purple';
}) {
  const colors = {
    primary: 'bg-primary-50 dark:bg-primary-900/20 text-primary-700 dark:text-primary-300',
    emerald: 'bg-emerald-50 dark:bg-emerald-900/20 text-emerald-600 dark:text-emerald-400',
    amber: 'bg-amber-50 dark:bg-amber-900/20 text-amber-600 dark:text-amber-400',
    indigo: 'bg-indigo-50 dark:bg-indigo-900/20 text-indigo-600 dark:text-indigo-400',
    purple: 'bg-purple-50 dark:bg-purple-900/20 text-purple-600 dark:text-purple-400',
  };

  return (
    <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6 shadow-sm hover:shadow-md transition-shadow">
      <div className="flex items-center justify-between">
        <div>
          <p className="text-sm font-medium text-neutral-600 dark:text-neutral-400">{title}</p>
          <p className="mt-2 text-3xl font-semibold text-neutral-900 dark:text-neutral-100">{value}</p>
          {trend && <p className="mt-1 text-xs text-neutral-500 dark:text-neutral-400">{trend}</p>}
        </div>
        <div className={`rounded-lg p-3 ${colors[color]}`}>
          <Icon className="h-6 w-6" />
        </div>
      </div>
    </div>
  );
}

export default function Overview() {
  const navigate = useNavigateOnce();
  const projectsQuery = useQuery<PaginatedResponse<Project>>({
    // Every metric below (active, in review, tasks, activity) is derived from this
    // list, so fetch the server max (100), not the default page of 20 (Codex review
    // of a5d01d4; BUGS #267). Past 100 projects these need server-side aggregates.
    queryKey: ['projects', 'all', 100],
    queryFn: () => projectsApi.list({ page_size: 100 }),
  });
  const projectsResponse = projectsQuery.data;

  // Extract projects from paginated response
  const projects = projectsResponse?.items ?? [];

  const deliverablesQuery = useQuery<Deliverable[]>({
    queryKey: ['deliverables'],
    queryFn: () => deliverablesApi.list({}),
  });
  const deliverablesResponse = deliverablesQuery.data;

  const runsQuery = useQuery<Run[]>({
    queryKey: ['runs'],
    queryFn: () => runsApi.list({}),
  });
  const runsResponse = runsQuery.data;

  const clientsQuery = useQuery<Client[]>({
    queryKey: ['clients'],
    queryFn: () => clientsApi.list(),
  });
  const clients = clientsQuery.data ?? [];

  // Bug #301: a failed (e.g. rate-limited) query must not render as zeros or "all
  // caught up". Track failures per source so each metric can say "unavailable".
  const projectsFailed = projectsQuery.isError;
  const deliverablesFailed = deliverablesQuery.isError;
  const runsFailed = runsQuery.isError;
  const failedQueries = [projectsQuery, deliverablesQuery, runsQuery, clientsQuery].filter(q => q.isError);
  const retryingFailed = failedQueries.some(q => q.isFetching);
  const retryFailed = () => {
    failedQueries.forEach(q => {
      void q.refetch();
    });
  };

  // Helper to get client name from client ID
  const getClientName = (clientId: string): string => {
    const client = clients.find(c => c.id === clientId);
    return client?.name || clientId; // Fallback to ID if name not found
  };

  // Calculate metrics
  const deliverables: Deliverable[] = deliverablesResponse ?? [];
  const runs: Run[] = runsResponse ?? [];
  // Page 1 holds at most 20 projects; the server's total is the real count (BUGS #267).
  const totalProjects = projectsResponse?.metadata?.total ?? projects.length;
  const activeProjects = projects.filter(p =>
    p.status === 'generating' || p.status === 'qa' || p.status === 'ready'
  );
  const activeProjectsCount = activeProjects.length;
  const pendingDeliverables = deliverables.filter(d => d.status === 'ready').length;

  // Quality score: average QA composite score across all runs (0.0–1.0 → display as %)
  const scoredRuns = runs.filter(r => r.qaScore != null);
  const avgQualityScore = scoredRuns.length > 0
    ? Math.round(
        (scoredRuns.reduce((sum, r) => sum + (r.qaScore ?? 0), 0) / scoredRuns.length) * 100
      )
    : null;

  // NEW: Content in review count (projects in QA status)
  const contentInReview = projects.filter(p => p.status === 'qa').length;
  const oldestReviewItem = projects
    .filter(p => p.status === 'qa' && p.updatedAt)
    .sort((a, b) => new Date(a.updatedAt!).getTime() - new Date(b.updatedAt!).getTime())[0];
  const oldestReviewAge = oldestReviewItem
    ? formatDistanceToNow(new Date(oldestReviewItem.updatedAt!), { addSuffix: true })
    : '';

  // NEW: Pending tasks with priorities
  const pendingTasks = [
    ...projects
      .filter(p => p.status === 'qa')
      .map(p => ({
        id: `review-${p.id}`,
        type: 'review' as const,
        priority: 'high' as const,
        title: `Review content for ${p.name}`,
        project: p.name,
        dueIn: '2 hours',
        projectId: p.id
      })),
    ...deliverables
      .filter(d => d.status === 'ready')
      .slice(0, 3)
      .map(d => ({
        id: `approve-${d.id}`,
        type: 'approve' as const,
        priority: 'medium' as const,
        title: `Approve deliverable`,
        project: d.projectId,
        dueIn: '1 day',
        deliverableId: d.id
      })),
    ...projects
      .filter(p => p.status === 'ready')
      .slice(0, 2)
      .map(p => ({
        id: `deliver-${p.id}`,
        type: 'deliver' as const,
        priority: 'high' as const,
        title: `Deliver to client`,
        project: p.name,
        dueIn: '4 hours',
        projectId: p.id
      }))
  ].sort((a, b) => {
    const priorityOrder = { high: 0, medium: 1, low: 2 };
    return priorityOrder[a.priority] - priorityOrder[b.priority];
  }).slice(0, 5);

  // BUGS #267: built from the events the backend records (runs, deliverable
  // creation, project creation), not just fields generation never writes.
  const recentActivity = buildRecentActivity({ projects, runs, deliverables, limit: 10 });

  return (
    <div className="space-y-6">
      {/* Header */}
      <header>
        <h1 className="text-2xl font-semibold text-neutral-900 dark:text-neutral-100">Dashboard Overview</h1>
        <p className="text-sm text-neutral-600 dark:text-neutral-400">
          Real-time operational metrics, pending tasks, and recent activity.
        </p>
      </header>

      {failedQueries.length > 0 && (
        <QueryErrorState
          title="Couldn't load some dashboard data"
          error={failedQueries[0].error}
          onRetry={retryFailed}
          retrying={retryingFailed}
        />
      )}

      {/* Stats Grid - 5 metrics */}
      <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-5">
        <StatCard
          title="Active Projects"
          value={projectsFailed ? UNAVAILABLE : activeProjectsCount}
          icon={FolderKanban}
          color="primary"
          trend={projectsFailed ? '' : `${totalProjects} total`}
        />
        <StatCard
          title="Content in Review"
          value={projectsFailed ? UNAVAILABLE : contentInReview}
          icon={FileSearch}
          color="amber"
          trend={!projectsFailed && oldestReviewAge ? `Oldest: ${oldestReviewAge}` : ''}
        />
        <StatCard
          title="Deliveries Due Today"
          value={deliverablesFailed ? UNAVAILABLE : pendingDeliverables}
          icon={Clock}
          color="indigo"
        />
        <StatCard
          title="Quality Score"
          value={runsFailed ? UNAVAILABLE : avgQualityScore != null ? `${avgQualityScore}%` : 'N/A'}
          icon={Star}
          color="purple"
          trend="Composite QA score across all runs"
        />
      </div>

      {/* Quick Actions - 5 actions */}
      <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6 shadow-sm">
        <h2 className="mb-4 text-lg font-semibold text-neutral-900 dark:text-neutral-100">Quick Actions</h2>
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
          <button
            onClick={() => navigate('/dashboard/wizard')}
            className="flex items-center gap-3 rounded-lg border border-neutral-200 dark:border-neutral-700 p-4 text-left transition-colors hover:border-primary-600 hover:bg-primary-50 dark:hover:bg-primary-900/20"
          >
            <div className="rounded-lg bg-primary-50 dark:bg-primary-900/20 p-2 text-primary-700 dark:text-primary-300">
              <Sparkles className="h-5 w-5" />
            </div>
            <div>
              <div className="font-semibold text-neutral-900 dark:text-neutral-100">New Project</div>
              <div className="text-xs text-neutral-600 dark:text-neutral-400">Start wizard</div>
            </div>
          </button>

          <button
            onClick={() => navigate('/dashboard/projects')}
            className="flex items-center gap-3 rounded-lg border border-neutral-200 dark:border-neutral-700 p-4 text-left transition-colors hover:border-emerald-600 hover:bg-emerald-50 dark:hover:bg-emerald-900/20"
          >
            <div className="rounded-lg bg-emerald-50 dark:bg-emerald-900/20 p-2 text-emerald-600 dark:text-emerald-400">
              <FolderKanban className="h-5 w-5" />
            </div>
            <div>
              <div className="font-semibold text-neutral-900 dark:text-neutral-100">View Projects</div>
              <div className="text-xs text-neutral-600 dark:text-neutral-400">
                {projectsFailed ? UNAVAILABLE : `${totalProjects} total`}
              </div>
            </div>
          </button>

          <button
            onClick={() => navigate('/dashboard/content-review')}
            className="flex items-center gap-3 rounded-lg border border-neutral-200 dark:border-neutral-700 p-4 text-left transition-colors hover:border-purple-600 hover:bg-purple-50 dark:hover:bg-purple-900/20"
          >
            <div className="rounded-lg bg-purple-50 dark:bg-purple-900/20 p-2 text-purple-600 dark:text-purple-400">
              <FileSearch className="h-5 w-5" />
            </div>
            <div>
              <div className="font-semibold text-neutral-900 dark:text-neutral-100">Review Content</div>
              <div className="text-xs text-neutral-600 dark:text-neutral-400">
                {projectsFailed ? UNAVAILABLE : `${contentInReview} pending`}
              </div>
            </div>
          </button>

          <button
            onClick={() => navigate('/dashboard/analytics')}
            className="flex items-center gap-3 rounded-lg border border-neutral-200 dark:border-neutral-700 p-4 text-left transition-colors hover:border-indigo-600 hover:bg-indigo-50 dark:hover:bg-indigo-900/20"
          >
            <div className="rounded-lg bg-indigo-50 dark:bg-indigo-900/20 p-2 text-indigo-600 dark:text-indigo-400">
              <Activity className="h-5 w-5" />
            </div>
            <div>
              <div className="font-semibold text-neutral-900 dark:text-neutral-100">View Analytics</div>
              <div className="text-xs text-neutral-600 dark:text-neutral-400">Performance</div>
            </div>
          </button>

          <button
            onClick={() => navigate('/dashboard/calendar')}
            className="flex items-center gap-3 rounded-lg border border-neutral-200 dark:border-neutral-700 p-4 text-left transition-colors hover:border-amber-600 hover:bg-amber-50 dark:hover:bg-amber-900/20"
          >
            <div className="rounded-lg bg-amber-50 dark:bg-amber-900/20 p-2 text-amber-600 dark:text-amber-400">
              <Calendar className="h-5 w-5" />
            </div>
            <div>
              <div className="font-semibold text-neutral-900 dark:text-neutral-100">View Calendar</div>
              <div className="text-xs text-neutral-600 dark:text-neutral-400">Schedules</div>
            </div>
          </button>
        </div>
      </div>

      {/* Active Projects - Top 5 with details */}
      <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6 shadow-sm">
        <div className="mb-4 flex items-center justify-between">
          <h2 className="text-lg font-semibold text-neutral-900 dark:text-neutral-100">Active Projects</h2>
          <button
            onClick={() => navigate('/dashboard/projects')}
            className="text-xs font-medium text-primary-700 dark:text-primary-300 hover:text-primary-600 dark:hover:text-primary-400 flex items-center gap-1"
          >
            View All <ArrowRight className="h-3 w-3" />
          </button>
        </div>

        {projectsFailed ? (
          <p className="text-sm text-neutral-500 dark:text-neutral-400">Projects unavailable</p>
        ) : activeProjects.length === 0 ? (
          <p className="text-sm text-neutral-500 dark:text-neutral-400">No active projects</p>
        ) : (
          <div className="space-y-4">
            {activeProjects.slice(0, 5).map(project => {
              // Calculate progress based on status
              const statusProgress = {
                draft: 10,
                generating: 40,
                qa: 70,
                ready: 90,
                exported: 100,
                delivered: 100,
                error: 0,
              }[project.status] || 0;

              // Determine next action
              const nextAction = {
                draft: 'Start generation',
                generating: 'Wait for completion',
                qa: 'Review quality',
                ready: 'Deliver to client',
                exported: 'Mark as delivered',
                delivered: 'Complete',
                error: 'Investigate error',
              }[project.status] || 'Review status';

              return (
                <button
                  key={project.id}
                  onClick={() => navigate(`/dashboard/projects/${project.id}`)}
                  className="w-full rounded-lg border border-neutral-200 dark:border-neutral-700 p-4 text-left transition-all hover:border-primary-500 hover:shadow-md"
                >
                  <div className="flex items-start justify-between mb-3">
                    <div className="flex-1">
                      <div className="font-semibold text-neutral-900 dark:text-neutral-100 hover:text-primary-700 dark:hover:text-primary-300">
                        {project.name}
                      </div>
                      <div className="text-xs text-neutral-500 dark:text-neutral-400 mt-1">
                        Client: {getClientName(project.clientId)}
                      </div>
                    </div>
                    <div className="text-right">
                      <span className={`inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-medium capitalize
                        ${project.status === 'qa' ? 'bg-amber-100 dark:bg-amber-900/20 text-amber-800 dark:text-amber-300' : ''}
                        ${project.status === 'generating' ? 'bg-primary-50 dark:bg-primary-900/20 text-primary-700 dark:text-primary-300' : ''}
                        ${project.status === 'ready' ? 'bg-emerald-100 dark:bg-emerald-900/20 text-emerald-800 dark:text-emerald-300' : ''}
                      `}>
                        {project.status}
                      </span>
                    </div>
                  </div>

                  {/* Progress bar */}
                  <div className="mb-3">
                    <div className="flex justify-between text-xs text-neutral-600 dark:text-neutral-400 mb-1">
                      <span>Progress</span>
                      <span>{statusProgress}%</span>
                    </div>
                    <div className="w-full bg-neutral-200 dark:bg-neutral-700 rounded-full h-2">
                      <div
                        className="bg-primary-600 dark:bg-primary-500 h-2 rounded-full transition-all"
                        style={{ width: `${statusProgress}%` }}
                      />
                    </div>
                  </div>

                  <div className="flex items-center justify-between text-xs">
                    <div className="flex items-center gap-4">
                      <span className="text-neutral-600 dark:text-neutral-400">
                        Next: <span className="font-medium text-neutral-900 dark:text-neutral-100">{nextAction}</span>
                      </span>
                    </div>
                    {project.updatedAt && (
                      <span className="text-neutral-500 dark:text-neutral-400">
                        Updated {formatDistanceToNow(new Date(project.updatedAt), { addSuffix: true })}
                      </span>
                    )}
                  </div>
                </button>
              );
            })}
          </div>
        )}
      </div>

      {/* Pending Tasks - Sorted by priority */}
      <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6 shadow-sm">
        <div className="mb-4 flex items-center justify-between">
          <h2 className="text-lg font-semibold text-neutral-900 dark:text-neutral-100">Pending Tasks</h2>
          <span className="text-xs font-medium text-neutral-600 dark:text-neutral-400">
            Sorted by Priority
          </span>
        </div>

        {projectsFailed || deliverablesFailed ? (
          <p className="text-sm text-neutral-500 dark:text-neutral-400">Tasks unavailable</p>
        ) : pendingTasks.length === 0 ? (
          <div className="flex flex-col items-center justify-center py-8">
            <CheckCircle2 className="h-12 w-12 text-emerald-500 dark:text-emerald-400 mb-2" />
            <p className="text-sm font-medium text-neutral-900 dark:text-neutral-100">All caught up!</p>
            <p className="text-xs text-neutral-500 dark:text-neutral-400">No pending tasks</p>
          </div>
        ) : (
          <div className="space-y-2">
            {pendingTasks.map(task => (
              <button
                key={task.id}
                onClick={() => {
                  if (task.type === 'review' && task.projectId) {
                    navigate(`/dashboard/projects/${task.projectId}`);
                  } else if (task.type === 'approve' || task.type === 'deliver') {
                    navigate('/dashboard/deliverables');
                  }
                }}
                className="w-full flex items-center justify-between p-3 rounded-lg border border-neutral-200 dark:border-neutral-700 hover:border-primary-500 hover:bg-primary-50 dark:hover:bg-primary-900/20 transition-colors text-left"
              >
                <div className="flex items-center gap-3">
                  {task.priority === 'high' ? (
                    <AlertTriangle className="h-4 w-4 text-red-500 dark:text-red-400" />
                  ) : (
                    <Clock className="h-4 w-4 text-amber-500 dark:text-amber-400" />
                  )}
                  <div>
                    <div className="text-sm font-medium text-neutral-900 dark:text-neutral-100">
                      {task.title}
                    </div>
                    <div className="text-xs text-neutral-600 dark:text-neutral-400">
                      Project: {task.project}
                    </div>
                  </div>
                </div>
                <div className="text-right">
                  <div
                    className={`text-xs font-semibold uppercase ${
                      task.priority === 'high'
                        ? 'text-red-600 dark:text-red-400'
                        : task.priority === 'medium'
                          ? 'text-amber-600 dark:text-amber-400'
                          : 'text-neutral-600 dark:text-neutral-400'
                    }`}
                  >
                    {task.priority}
                  </div>
                  <div className="text-xs text-neutral-500 dark:text-neutral-400">
                    Due in {task.dueIn}
                  </div>
                </div>
              </button>
            ))}
          </div>
        )}
      </div>

      {/* Recent Activity - Enhanced with 10 items */}
      <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6 shadow-sm">
        <h2 className="mb-4 text-lg font-semibold text-neutral-900 dark:text-neutral-100">Recent Activity</h2>
        {projectsFailed || deliverablesFailed || runsFailed ? (
          <p className="text-sm text-neutral-500 dark:text-neutral-400">Activity unavailable</p>
        ) : recentActivity.length === 0 ? (
          <p className="text-sm text-neutral-500 dark:text-neutral-400">No recent activity</p>
        ) : (
          <div className="space-y-3">
            {recentActivity.map((item, idx) => (
              <div
                key={`${item.type}-${item.id}-${idx}`}
                className="flex items-center justify-between border-b border-neutral-100 dark:border-neutral-800 pb-3 last:border-0 last:pb-0"
              >
                <div className="flex items-center gap-3">
                  {item.type === 'project' ? (
                    <div className="rounded-lg bg-primary-50 dark:bg-primary-900/20 p-2">
                      <FolderKanban className="h-4 w-4 text-primary-700 dark:text-primary-300" />
                    </div>
                  ) : (
                    <div className="rounded-lg bg-emerald-50 dark:bg-emerald-900/20 p-2">
                      <FileText className="h-4 w-4 text-emerald-600 dark:text-emerald-400" />
                    </div>
                  )}
                  <div>
                    <div className="text-sm font-medium text-neutral-900 dark:text-neutral-100">
                      {item.user} {item.action}
                    </div>
                    <div className="text-xs text-neutral-600 dark:text-neutral-400">{item.target}</div>
                  </div>
                </div>
                <div className="text-xs text-neutral-500 dark:text-neutral-400">
                  {formatDistanceToNow(item.timestamp, { addSuffix: true })}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
