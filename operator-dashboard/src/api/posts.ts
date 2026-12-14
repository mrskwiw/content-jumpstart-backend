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

export interface UpdatePostInput {
  content: string;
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
  async list(filters?: PostFilters): Promise<PaginatedResponse<PostDraft>> {
    // Convert camelCase filter keys to snake_case for backend compatibility
    const params: Record<string, unknown> = {};
    if (filters) {
      const { projectId, clientId, runId, ...rest } = filters;
      if (projectId !== undefined) params['project_id'] = projectId;
      if (clientId !== undefined) params['client_id'] = clientId;
      if (runId !== undefined) params['run_id'] = runId;
      Object.assign(params, rest);
    }
    const { data } = await apiClient.get<PaginatedResponse<PostDraft>>('/api/posts/', { params });
    return data;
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
};
