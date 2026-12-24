import type { Deliverable, Project, Run } from '@/types/domain';

/** One row in the Overview "Recent Activity" feed. */
export interface ActivityItem {
  type: 'project' | 'run' | 'deliverable';
  id: string;
  name: string;
  action: string;
  timestamp: Date;
  user: string;
  target: string;
}

interface ActivitySources {
  projects: Project[];
  runs: Run[];
  deliverables: Deliverable[];
  limit?: number;
}

/**
 * Build the Recent Activity feed from the events the backend actually records.
 *
 * BUGS #267: the feed used to read only `project.updatedAt` and
 * `deliverable.deliveredAt`. Generation never writes either (production: 0 of 36
 * projects had `updated_at`), so real activity (projects created, posts generated,
 * deliverables exported) never appeared and the panel said "No recent activity".
 *
 * @param sources - projects, runs and deliverables already loaded by the page
 * @returns newest-first activity, at most `limit` items (default 10)
 */
export function buildRecentActivity({
  projects,
  runs,
  deliverables,
  limit = 10,
}: ActivitySources): ActivityItem[] {
  // A project missing from the list is hidden or archived; never print its internal id.
  // The hidden research-library project is the only one whose deliverables can be listed
  // without it, so a deliverable falls back to that name.
  const projectName = (projectId: string, fallback = 'a project'): string =>
    projects.find((p) => p.id === projectId)?.name ?? fallback;
  const deliverableTarget = (projectId: string): string => projectName(projectId, 'Research Library');

  const items: ActivityItem[] = [];

  for (const p of projects) {
    items.push({
      type: 'project',
      id: p.id,
      name: p.name,
      action: 'created a project',
      timestamp: new Date(p.createdAt),
      user: 'Operator',
      target: p.name,
    });
    if (p.updatedAt) {
      items.push({
        type: 'project',
        id: p.id,
        name: p.name,
        action: p.status === 'delivered' ? 'delivered' : `moved to ${p.status}`,
        timestamp: new Date(p.updatedAt),
        user: 'System',
        target: p.name,
      });
    }
  }

  for (const r of runs) {
    const finished = r.completedAt ?? null;
    const failed = r.status === 'failed';
    items.push({
      type: 'run',
      id: r.id,
      name: projectName(r.projectId),
      action: failed
        ? 'generation failed'
        : finished
          ? 'generated content'
          : 'started generating content',
      timestamp: new Date(finished ?? r.startedAt),
      user: 'System',
      target: projectName(r.projectId),
    });
  }

  for (const d of deliverables) {
    items.push({
      type: 'deliverable',
      id: d.id,
      name: deliverableTarget(d.projectId),
      action: `created a ${d.format.toUpperCase()} deliverable`,
      timestamp: new Date(d.createdAt),
      user: 'Operator',
      target: deliverableTarget(d.projectId),
    });
    if (d.deliveredAt) {
      items.push({
        type: 'deliverable',
        id: d.id,
        name: deliverableTarget(d.projectId),
        action: 'marked delivered',
        timestamp: new Date(d.deliveredAt),
        user: 'Operator',
        target: deliverableTarget(d.projectId),
      });
    }
  }

  return items
    .filter((item) => !Number.isNaN(item.timestamp.getTime()))
    .sort((a, b) => b.timestamp.getTime() - a.timestamp.getTime())
    .slice(0, limit);
}
