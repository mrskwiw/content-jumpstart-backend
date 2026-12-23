/**
 * Real-data derivations for the Project Detail page (BUGS #276).
 *
 * The page used to render hardcoded figures: a fixed 87% quality score, fake
 * validator scores, a "Sarah Martinez" team, a B2B SaaS brief on every project,
 * mock deliverable files, revisions dated 2024 and a fabricated activity log.
 * Everything here is computed from the project, its runs, posts and deliverables,
 * and returns `null`/empty when the data does not exist, so the page can say so.
 */
import type { Deliverable, PostDraft, Project, Run } from '@/types/domain';

const byTime = (iso?: string | null): number => (iso ? new Date(iso).getTime() : 0);

/**
 * The QA score of the most recent run that has one, as a whole percentage.
 *
 * @param runs - The project's runs
 * @returns 0–100, or null when no run has been QA-scored
 */
export function latestQaScore(runs: Run[]): number | null {
  const scored = runs
    .filter((r) => r.qaScore != null)
    .sort((a, b) => byTime(b.startedAt) - byTime(a.startedAt));
  const score = scored[0]?.qaScore;
  return score == null ? null : Math.round(score * 100);
}

export interface PostQualitySummary {
  total: number;
  flagged: number;
  missingCta: number;
  /** Share of posts with a CTA, 0-100; null with no posts. Same predicate as `missingCta`. */
  ctaPercentage: number | null;
  placeholders: number;
  averageWords: number | null;
}

/**
 * Counts that come straight from the saved posts' status and flags.
 *
 * A post has a CTA when its `hasCta` is true, the same field the deliverable Quality
 * tab's "Posts with CTA" percentage is computed from (`calculate_qa_summary`), so the
 * two views cannot disagree (BUGS #302). The `no_cta` flag is not used: it is dropped
 * on some paths while `hasCta` is always kept in sync.
 *
 * @param posts - The project's posts
 * @returns Totals for the quality panels
 */
export function summarizePostQuality(posts: PostDraft[]): PostQualitySummary {
  const words = posts.map((p) => p.wordCount).filter((w): w is number => typeof w === 'number');
  const missingCta = posts.filter((p) => !p.hasCta).length;
  return {
    total: posts.length,
    flagged: posts.filter((p) => p.status === 'flagged').length,
    missingCta,
    ctaPercentage: posts.length ? ((posts.length - missingCta) / posts.length) * 100 : null,
    placeholders: posts.filter((p) => p.flags?.includes('placeholder')).length,
    averageWords: words.length
      ? Math.round(words.reduce((sum, w) => sum + w, 0) / words.length)
      : null,
  };
}

export interface ProjectTimeline {
  created: string | null;
  firstRun: string | null;
  lastCompletedRun: string | null;
  delivered: string | null;
}

/**
 * Milestones from real records: creation, first run, last successful run and
 * the first delivered deliverable.
 *
 * @param project - The project
 * @param runs - Its runs
 * @param deliverables - Its deliverables
 * @returns ISO timestamps, null where the milestone has not happened
 */
export function buildTimeline(
  project: Pick<Project, 'createdAt'>,
  runs: Run[],
  deliverables: Deliverable[]
): ProjectTimeline {
  const started = runs.map((r) => r.startedAt).filter(Boolean).sort((a, b) => byTime(a) - byTime(b));
  // Runs finished before the server stamped completedAt on success (BUGS #302) fall
  // back to their start time, so an old successful run still shows as one.
  const completed = runs
    .filter((r) => r.status === 'succeeded')
    .map((r) => r.completedAt ?? r.startedAt)
    .filter((t): t is string => !!t)
    .sort((a, b) => byTime(b) - byTime(a));
  const delivered = deliverables
    .map((d) => d.deliveredAt)
    .filter((d): d is string => !!d)
    .sort((a, b) => byTime(a) - byTime(b));
  return {
    created: project.createdAt ?? null,
    firstRun: started[0] ?? null,
    lastCompletedRun: completed[0] ?? null,
    delivered: delivered[0] ?? null,
  };
}

/**
 * Platforms the project targets or has content for, without duplicates.
 *
 * @param project - The project (its platforms list and target platform)
 * @param posts - Its posts
 * @returns Lowercase platform names, in first-seen order
 */
export function projectPlatforms(
  project: Pick<Project, 'platforms' | 'targetPlatform'>,
  posts: PostDraft[]
): string[] {
  const all = [
    ...(project.platforms ?? []),
    project.targetPlatform,
    ...posts.map((p) => p.targetPlatform),
  ];
  return Array.from(
    new Set(all.filter((p): p is string => !!p).map((p) => p.toLowerCase()))
  );
}

export interface ActivityEvent {
  id: string;
  action: string;
  details: string;
  timestamp: string;
}

const RUN_OUTCOME: Record<string, string> = {
  succeeded: 'Generation run succeeded',
  failed: 'Generation run failed',
  running: 'Generation run started',
  pending: 'Generation run queued',
};

/**
 * A newest-first activity feed built from the project, its runs and deliverables.
 *
 * @param project - The project
 * @param runs - Its runs
 * @param deliverables - Its deliverables
 * @returns Events with real timestamps only
 */
export function buildActivity(
  project: Pick<Project, 'id' | 'createdAt'>,
  runs: Run[],
  deliverables: Deliverable[]
): ActivityEvent[] {
  const events: ActivityEvent[] = [];
  if (project.createdAt) {
    events.push({ id: `project-${project.id}`, action: 'Project created', details: '', timestamp: project.createdAt });
  }
  for (const run of runs) {
    const timestamp = run.completedAt ?? run.startedAt;
    if (!timestamp) continue;
    events.push({
      id: `run-${run.id}`,
      action: RUN_OUTCOME[run.status ?? ''] ?? `Generation run ${run.status ?? 'recorded'}`,
      details: run.errorMessage ?? (run.qaScore != null ? `QA score ${Math.round(run.qaScore * 100)}%` : ''),
      timestamp,
    });
  }
  for (const d of deliverables) {
    events.push({
      id: `deliverable-${d.id}`,
      action: 'Deliverable created',
      details: `${d.format.toUpperCase()} export`,
      timestamp: d.createdAt,
    });
    if (d.deliveredAt) {
      events.push({
        id: `delivered-${d.id}`,
        action: 'Deliverable delivered',
        details: `${d.format.toUpperCase()} export`,
        timestamp: d.deliveredAt,
      });
    }
  }
  return events.sort((a, b) => byTime(b.timestamp) - byTime(a.timestamp));
}
