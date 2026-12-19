import apiClient from './client';
import type { PostDraft, Post } from '@/types/domain';
import type { PaginatedResponse, PaginationParams } from '@/types/pagination';

export interface PostFilters extends PaginationParams {
  projectId?: string;
  /** Posts from this client's projects (server-side; BUGS #267) */
  clientId?: string;
  runId?: string;
  status?: string;
}

/** A post as `GET /api/posts/` sends it: snake_case by design (BUGS.md Decision #231). */
interface PostListWire {
  id: string;
  project_id: string;
  run_id: string;
  content: string;
  template_id?: string | null;
  template_name?: string | null;
  variant?: number | null;
  target_platform?: PostDraft['targetPlatform'];
  word_count?: number | null;
  readability_score?: number | null;
  has_cta?: boolean | null;
  status?: PostDraft['status'];
  flags?: string[] | null;
  created_at: string;
  input_tokens?: number | null;
  output_tokens?: number | null;
  cache_read_tokens?: number | null;
  cost_usd?: number | null;
  twitter_share_copy?: string | null;
  media_asset_id?: string | null;
  post_format?: string | null;
  image_prompt?: string | null;
  image_alt_text?: string | null;
  approval_status?: string | null;
}

/** A list item: the camelCase PostDraft plus the snake_case team-review state. */
export type PostListItem = PostDraft & { approval_status?: string | null };

/**
 * Map one snake_case list item to the camelCase `PostDraft` every consumer reads.
 *
 * Without this, `post.projectId` was always undefined and every per-project and
 * per-client post count read 0 (BUGS #275). `approval_status` stays snake_case
 * because ContentReview and PostReviewPanel's optimistic cache update use it.
 *
 * @param wire - One item from the list payload
 * @returns The same post with camelCase fields
 */
export function fromPostListWire(wire: PostListWire): PostListItem {
  return {
    id: wire.id,
    projectId: wire.project_id,
    runId: wire.run_id,
    content: wire.content,
    templateId: wire.template_id,
    templateName: wire.template_name,
    variant: wire.variant,
    targetPlatform: wire.target_platform,
    wordCount: wire.word_count,
    readabilityScore: wire.readability_score,
    hasCta: wire.has_cta,
    status: wire.status,
    flags: wire.flags ?? undefined,
    createdAt: wire.created_at,
    inputTokens: wire.input_tokens,
    outputTokens: wire.output_tokens,
    cacheReadTokens: wire.cache_read_tokens,
    costUsd: wire.cost_usd,
    twitterShareCopy: wire.twitter_share_copy,
    mediaAssetId: wire.media_asset_id,
    postFormat: wire.post_format,
    imagePrompt: wire.image_prompt,
    imageAltText: wire.image_alt_text,
    approval_status: wire.approval_status,
  };
}

export interface UpdatePostInput {
  content?: string;
  image_alt_text?: string;
  approve_override?: boolean;
}

export const postsApi = {
  /**
   * List posts with pagination support (Week 3 optimization)
   *
   * The backend automatically uses hybrid pagination:
   * - Pages 1-5: Offset pagination (fast, provides total count)
   * - Pages 6+: Cursor pagination (O(1) performance for deep pages)
   *
   * @param filters - Filter and pagination parameters
   * @returns Paginated response with posts and metadata
   */
  async list(filters?: PostFilters): Promise<PaginatedResponse<PostListItem>> {
    // Convert camelCase filter keys to snake_case for backend compatibility
    const params: Record<string, unknown> = {};
    if (filters) {
      const { projectId, clientId, runId, ...rest } = filters;
      if (projectId !== undefined) params['project_id'] = projectId;
      if (clientId !== undefined) params['client_id'] = clientId;
      if (runId !== undefined) params['run_id'] = runId;
      Object.assign(params, rest);
    }
    const { data } = await apiClient.get<PaginatedResponse<PostListWire>>('/api/posts/', { params });
    return { ...data, items: (data.items ?? []).map(fromPostListWire) };
  },

  /**
   * Legacy list method for backward compatibility
   * Returns just the items array without pagination metadata
   *
   * @deprecated Use list() which returns PaginatedResponse instead
   */
  async listLegacy(filters?: Omit<PostFilters, keyof PaginationParams>): Promise<PostDraft[]> {
    const response = await this.list(filters);
    return response.items;
  },

  /**
   * Get a single post by ID with full content
   *
   * @param postId - The post ID to fetch
   * @returns Post with full content
   */
  async get(postId: string): Promise<Post> {
    const { data } = await apiClient.get<Post>(`/api/posts/${postId}`);
    return data;
  },

  /**
   * Update a post's content
   *
   * @param postId - The post ID to update
   * @param input - Update data (content)
   * @returns Updated post
   */
  async update(postId: string, input: UpdatePostInput): Promise<Post> {
    const { data } = await apiClient.patch<Post>(`/api/posts/${postId}`, input);
    return data;
  },

  /**
   * Set a post's image alt text without touching its content or quality scores.
   *
   * @param postId - The post ID to update
   * @param text - The alt text (max 1,000 characters)
   * @returns Updated post
   */
  async updateAltText(postId: string, text: string): Promise<PostDraft> {
    const { data } = await apiClient.patch<PostDraft>(`/api/posts/${postId}`, {
      image_alt_text: text,
    });
    return data;
  },
};
