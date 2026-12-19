import { ADD_VISUAL_CUTOFF_MS, type ScheduledPost } from '@/api/distribution';

/**
 * Platforms that can publish an image. Mirrors the backend `IMAGE_PLATFORMS` in
 * `backend/services/distribution/orchestrator.py`, minus the `stub` test platform.
 */
export const IMAGE_PLATFORM_IDS = [
  'facebook',
  'instagram',
  'threads',
  'pinterest',
  'linkedin',
  'twitter',
  'bluesky',
] as const;

const PLATFORM_NAMES: Record<string, string> = {
  twitter: 'X',
  linkedin: 'LinkedIn',
  facebook: 'Facebook',
  instagram: 'Instagram',
  threads: 'Threads',
  pinterest: 'Pinterest',
  bluesky: 'Bluesky',
};

/** Result of {@link addVisualEligibility}. */
export interface AddVisualEligibility {
  show: boolean;
  enabled: boolean;
  reason?: string;
}

/**
 * Human-readable platform name ("X" for twitter).
 *
 * @param platform - Platform id
 * @returns Display name
 */
export function platformDisplayName(platform: string): string {
  return PLATFORM_NAMES[platform] ?? (platform ? platform[0].toUpperCase() + platform.slice(1) : 'Platform');
}

/**
 * Whether a scheduled post may get an image from the Calendar, and if not, why.
 * Hidden when the post is not linked to a Post; otherwise disabled with the first failing
 * reason (image, status, platform, then the 30-minute cutoff).
 *
 * @param sp - The scheduled post
 * @param now - The current time (explicit so callers and tests control the clock)
 * @returns Whether to show the button, whether it is enabled, and the reason when disabled
 */
export function addVisualEligibility(sp: ScheduledPost, now: Date): AddVisualEligibility {
  if (!sp.post_id) return { show: false, enabled: false };
  const disabled = (reason: string): AddVisualEligibility => ({ show: true, enabled: false, reason });
  if (sp.has_media) return disabled('Already has an image');
  if ((sp.status ?? '').toLowerCase() !== 'pending') return disabled('Only waiting posts can get an image');
  if (!(IMAGE_PLATFORM_IDS as readonly string[]).includes(sp.platform)) {
    return disabled(`${platformDisplayName(sp.platform)} can't show images`);
  }
  const publishAt = new Date(sp.scheduled_for).getTime();
  if (Number.isNaN(publishAt) || publishAt - now.getTime() <= ADD_VISUAL_CUTOFF_MS) {
    return disabled('Too close to publish time (30 minutes)');
  }
  return { show: true, enabled: true };
}
