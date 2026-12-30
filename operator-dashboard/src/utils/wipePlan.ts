import type { WorkspaceWipePlan } from '@/api/privacyApi';

/**
 * How many files a wipe plan covers. A document deliverable can be both on disk and
 * in durable storage (BUGS #344), so it counts once: the larger of the two counts.
 *
 * @param files - The plan's file counts; undefined while the plan loads.
 * @returns Media objects plus document deliverables.
 */
export function wipePlanFileCount(files: WorkspaceWipePlan['files'] | undefined): number {
  if (!files) return 0;
  return files.storage_objects + Math.max(files.local_files, files.deliverable_objects ?? 0);
}
