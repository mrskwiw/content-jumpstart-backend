import { addVisualEligibility } from '../addVisualEligibility';
import type { ScheduledPost } from '@/api/distribution';

const NOW = new Date('2026-12-19T12:00:00Z');
const minutesFromNow = (m: number): string => new Date(NOW.getTime() + m * 60_000).toISOString();

function sp(over: Partial<ScheduledPost> = {}): ScheduledPost {
  return {
    id: 'sp1',
    platform: 'linkedin',
    content: 'Hello',
    status: 'pending',
    scheduled_for: minutesFromNow(120),
    retry_count: 0,
    is_active: true,
    will_disclose: false,
    post_id: 'p1',
    has_media: false,
    ...over,
  };
}

describe('addVisualEligibility', () => {
  it('is hidden when the scheduled post is not linked to a post', () => {
    expect(addVisualEligibility(sp({ post_id: null }), NOW).show).toBe(false);
    expect(addVisualEligibility(sp({ post_id: undefined }), NOW).show).toBe(false);
  });

  it('is enabled for a waiting, linked, image-capable post well before publish time', () => {
    expect(addVisualEligibility(sp(), NOW)).toEqual({ show: true, enabled: true });
  });

  it('is disabled when the post already has an image', () => {
    const r = addVisualEligibility(sp({ has_media: true }), NOW);
    expect(r).toEqual({ show: true, enabled: false, reason: 'Already has an image' });
  });

  it('is disabled when the post is not waiting', () => {
    const r = addVisualEligibility(sp({ status: 'failed' }), NOW);
    expect(r.enabled).toBe(false);
    expect(r.reason).toBe('Only waiting posts can get an image');
  });

  it('is disabled for a platform that cannot show images', () => {
    expect(addVisualEligibility(sp({ platform: 'twitter' }), NOW).enabled).toBe(true);
    const r = addVisualEligibility(sp({ platform: 'stub' }), NOW);
    expect(r.enabled).toBe(false);
    expect(r.reason).toBe("Stub can't show images");
  });

  it('uses the display name in the platform reason', () => {
    const r = addVisualEligibility(sp({ platform: 'mastodon' }), NOW);
    expect(r.reason).toBe("Mastodon can't show images");
  });

  it('is enabled at 31 minutes before publish', () => {
    expect(addVisualEligibility(sp({ scheduled_for: minutesFromNow(31) }), NOW).enabled).toBe(true);
  });

  it('is disabled at exactly 30 minutes before publish', () => {
    const r = addVisualEligibility(sp({ scheduled_for: minutesFromNow(30) }), NOW);
    expect(r.enabled).toBe(false);
    expect(r.reason).toBe('Too close to publish time (30 minutes)');
  });

  it('checks reasons in order: image before status before platform before time', () => {
    const r = addVisualEligibility(
      sp({ has_media: true, status: 'failed', platform: 'stub', scheduled_for: minutesFromNow(1) }),
      NOW,
    );
    expect(r.reason).toBe('Already has an image');
  });
});
