/**
 * Credit pricing constants — single source of truth for the frontend.
 *
 * BILLING-01 locked rate (2026-07-30): subscription credits are $0.50 each
 * (2 credits/$); non-expiring top-up credits are $1.00 each. Mirrors
 * backend/pricing/credit_pricing.py's STANDARD_PACKAGE_RATE /
 * ADDITIONAL_CREDIT_RATE. Before this file existed, this rate was
 * hardcoded independently in multiple components and drifted out of sync
 * (Bug #247) — import from here instead of hardcoding a new copy.
 */
export const SUBSCRIPTION_CREDIT_RATE_USD = 0.5;
export const TOPUP_CREDIT_RATE_USD = 1.0;

/**
 * Per-post generation cost, mirroring backend/routers/generator.py's
 * _generation_credit_cost() (Bug #246): blog is the only long-form content
 * type; everything else is the flagship short-form social post. Was
 * duplicated as a flat 20-credits-per-post constant in both
 * TemplateQuantitySelector.tsx and GenerationPanel.tsx before this existed —
 * import creditsPerPost() instead of hardcoding a new copy.
 */
export const CREDITS_PER_POST_BLOG = 20;
export const CREDITS_PER_POST_SOCIAL = 5;

/** MEDIA-WIZARD-02: an AI caption for an image post costs the microblog (social post) rate. */
export const CREDITS_PER_IMAGE_CAPTION = CREDITS_PER_POST_SOCIAL;
/**
 * Credits charged for "Write image prompts": none. Mirrors backend/services/media/visuals.py
 * write_prompts ("Spends tokens, never credits"); only generating the images is charged.
 */
export const CREDITS_PER_IMAGE_PROMPT = 0;
/** Credits per image (MEDIA-WIZARD-01); the server's /api/media/pipelines image_credits wins. */
export const CREDITS_PER_IMAGE_DEFAULT = 10;
/** Most image posts one wizard batch can make (backend MAX_IMAGE_POSTS). */
export const MAX_IMAGE_POSTS = 30;

/**
 * Credits for regenerating one batch of posts in ONE project. Mirrors backend/routers/generator.py:
 * the whole batch is billed at the rate of the platform of its lowest-id post
 * (`_regeneration_platform` in generator_service.py), times the batch size — not per post.
 *
 * @param posts - The posts in the batch (any order).
 */
export function regenerationBatchCredits(
  posts: ReadonlyArray<{ id: string; targetPlatform?: string | null }>
): number {
  if (posts.length === 0) return 0;
  const lowest = posts.reduce((a, b) => (b.id < a.id ? b : a));
  return posts.length * creditsPerPost(lowest.targetPlatform);
}

export function creditsPerPost(targetPlatform: string | null | undefined): number {
  return (targetPlatform ?? '').toLowerCase() === 'blog'
    ? CREDITS_PER_POST_BLOG
    : CREDITS_PER_POST_SOCIAL;
}
