/**
 * BUGS #267: Recent Activity said "No recent activity" despite real same-day
 * generation, because it only read fields generation never writes.
 */
import { buildRecentActivity } from '../recentActivity';
import type { Deliverable, Project, Run } from '@/types/domain';

const project = (over: Partial<Project> = {}): Project =>
  ({
    id: 'proj-1',
    name: 'Spring Launch',
    clientId: 'client-1',
    status: 'draft',
    createdAt: '2026-12-01T10:00:00+00:00',
    updatedAt: null,
    ...over,
  }) as Project;

const run = (over: Partial<Run> = {}): Run =>
  ({
    id: 'run-1',
    projectId: 'proj-1',
    startedAt: '2026-12-01T11:00:00+00:00',
    completedAt: '2026-12-01T11:02:00+00:00',
    status: 'succeeded',
    ...over,
  }) as Run;

const deliverable = (over: Partial<Deliverable> = {}): Deliverable =>
  ({
    id: 'del-1',
    projectId: 'proj-1',
    clientId: 'client-1',
    format: 'docx',
    createdAt: '2026-12-01T12:00:00+00:00',
    deliveredAt: null,
    status: 'ready',
    ...over,
  }) as Deliverable;

describe('buildRecentActivity', () => {
  it('shows real activity when no project has updatedAt and nothing is delivered (the prod case)', () => {
    const items = buildRecentActivity({
      projects: [project()],
      runs: [run()],
      deliverables: [deliverable()],
    });

    expect(items.map((i) => i.action)).toEqual([
      'created a DOCX deliverable',
      'generated content',
      'created a project',
    ]);
    expect(items[1].target).toBe('Spring Launch'); // project name, not id
  });

  it('labels in-progress and failed runs', () => {
    const items = buildRecentActivity({
      projects: [],
      runs: [
        run({ id: 'run-a', completedAt: null, startedAt: '2026-12-02T09:00:00+00:00' }),
        run({ id: 'run-b', status: 'failed', completedAt: '2026-12-02T08:00:00+00:00' }),
      ],
      deliverables: [],
    });

    expect(items.map((i) => i.action)).toEqual(['started generating content', 'generation failed']);
    expect(items[0].target).toBe('a project'); // never the internal id when the project isn't loaded
  });

  it('keeps status changes and deliveries, newest first, capped at the limit', () => {
    const items = buildRecentActivity({
      projects: [project({ status: 'delivered', updatedAt: '2026-12-03T00:00:00+00:00' })],
      runs: [],
      deliverables: [deliverable({ deliveredAt: '2026-12-04T00:00:00+00:00' })],
      limit: 2,
    });

    expect(items.map((i) => i.action)).toEqual(['marked delivered', 'delivered']);
  });

  it('drops events with unparseable timestamps instead of sorting NaN', () => {
    const items = buildRecentActivity({
      projects: [project({ createdAt: 'not-a-date' })],
      runs: [],
      deliverables: [],
    });
    expect(items).toEqual([]);
  });
});

describe('internal ids never reach the feed (QA-1223 #342)', () => {
  it('a deliverable whose project is not in the list (the hidden research library) reads as Research Library', () => {
    const items = buildRecentActivity({
      projects: [],
      runs: [],
      deliverables: [deliverable({ projectId: 'proj-df4a05d4172d', deliveredAt: '2026-12-01T13:00:00+00:00' })],
    });
    expect(items.map((i) => i.target)).toEqual(['Research Library', 'Research Library']);
    expect(JSON.stringify(items)).not.toContain('proj-df4a05d4172d');
  });

  it('a run whose project is not in the list reads as "a project", not its id', () => {
    const items = buildRecentActivity({ projects: [], runs: [run({ projectId: 'proj-zzz' })], deliverables: [] });
    expect(items[0].target).toBe('a project');
  });
});
