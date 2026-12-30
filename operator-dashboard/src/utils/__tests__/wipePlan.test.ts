/**
 * BUGS #344: a document deliverable can be both on disk and in durable storage, so
 * the wipe plan's file count takes the larger of the two counts, never their sum.
 */
import { wipePlanFileCount } from '../wipePlan';

describe('wipePlanFileCount', () => {
  it('counts media objects plus deliverables once', () => {
    expect(wipePlanFileCount({ storage_objects: 2, local_files: 3, deliverable_objects: 3 })).toBe(5);
  });

  it('still counts deliverables whose disk copy a redeploy removed', () => {
    expect(wipePlanFileCount({ storage_objects: 1, local_files: 0, deliverable_objects: 4 })).toBe(5);
  });

  it('works with an older backend that sends no durable count', () => {
    expect(wipePlanFileCount({ storage_objects: 1, local_files: 2 })).toBe(3);
  });

  it('is zero when the plan has not loaded', () => {
    expect(wipePlanFileCount(undefined)).toBe(0);
  });
});
