import type { Project } from '@/types/domain';

/**
 * The most recent time anything happened on a client's projects (created or updated).
 *
 * BUGS #283: the Clients list declared `lastActivity` but never set it, so every
 * client read "No activity", including clients with projects and runs.
 *
 * @param projects - The client's projects
 * @returns The latest timestamp, or undefined when the client has no projects
 */
export function lastProjectActivity(
  projects: Pick<Project, 'createdAt' | 'updatedAt'>[]
): Date | undefined {
  const times = projects
    .flatMap((p) => [p.createdAt, p.updatedAt])
    .filter((t): t is string => !!t)
    .map((t) => new Date(t).getTime())
    .filter((t) => Number.isFinite(t));
  return times.length ? new Date(Math.max(...times)) : undefined;
}
