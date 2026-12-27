import apiClient from './client';

export interface PlatformCredential {
  id: string;
  platform: string;
  client_id?: string | null;
  account_ref?: string | null;
  display_name?: string | null;
  is_active: boolean;
}

export interface ScheduledPost {
  id: string;
  platform: string;
  content: string;
  status: string;
  scheduled_for: string;
  posted_at?: string | null;
  platform_url?: string | null;
  error_message?: string | null;
  retry_count: number;
  // Server-computed: whether the worker will still act on this post. A failed post with
  // is_active=false has exhausted its retries (retry cap or 24h window). See Decision #220.
  is_active: boolean;
  // Server-computed: a failed post whose create may have gone live anyway (lost response or
  // stranded publish). The queue asks the user to check the platform before retrying it.
  outcome_unknown?: boolean;
  // COMPLIANCE-01: the free-text "AI-generated" checkbox as stored (null = unanswered,
  // treated as AI), and whether the post WILL be disclosed when published.
  ai_generated?: boolean | null;
  will_disclose: boolean;
  // The linked Post (when scheduled from one), and whether an image is attached.
  post_id?: string | null;
  has_media?: boolean;
  // Schedule response only: how the post was scheduled that the caller should know, e.g. a
  // teammate's visual that couldn't be attached (BUGS #291).
  warnings?: string[];
}

/**
 * A pending post this close to (or past) its publish time can no longer change its image.
 * Mirrors the backend's `ADD_VISUAL_CUTOFF` (30 minutes).
 */
export const ADD_VISUAL_CUTOFF_MS = 30 * 60 * 1000;

/** What `/api/distribution/platforms` returns: the supported platforms and post length limits. */
export interface PlatformInfo {
  platforms: string[];
  /** The longest post the queue accepts, per platform. */
  limits: Record<string, number>;
}

/** Fields of a pending or draft post that can be edited; every field is optional. */
export interface ScheduleUpdate {
  content?: string;
  platform?: string;
  scheduled_for?: string;
  ai_generated?: boolean;
  /** Move a draft into the queue. */
  queue?: boolean;
  /** Confirm that a time in the past should publish as soon as possible. */
  allow_past?: boolean;
}

export interface OAuthStatus {
  configured: string[];
  all: string[];
}

export const distributionApi = {
  async platforms(): Promise<string[]> {
    return (await distributionApi.platformInfo()).platforms;
  },
  async platformInfo(): Promise<PlatformInfo> {
    const { data } = await apiClient.get<PlatformInfo>('/api/distribution/platforms');
    return data;
  },
  async oauthStatus(): Promise<OAuthStatus> {
    const { data } = await apiClient.get<OAuthStatus>('/api/distribution/oauth/status');
    return data;
  },
  async oauthStart(platform: string, clientId?: string): Promise<string> {
    const { data } = await apiClient.get<{ authorize_url: string }>(
      `/api/distribution/oauth/${platform}/start`,
      { params: clientId ? { client_id: clientId } : undefined },
    );
    return data.authorize_url;
  },
  async patchCredential(
    id: string,
    body: { account_ref?: string; display_name?: string; is_active?: boolean },
  ): Promise<PlatformCredential> {
    const { data } = await apiClient.patch<PlatformCredential>(
      `/api/distribution/credentials/${id}`,
      body,
    );
    return data;
  },
  async listCredentials(): Promise<PlatformCredential[]> {
    const { data } = await apiClient.get<PlatformCredential[]>('/api/distribution/credentials');
    return data;
  },
  async connect(body: {
    platform: string;
    access_token: string;
    display_name?: string;
    account_ref?: string;
    client_id?: string;
  }): Promise<PlatformCredential> {
    const { data } = await apiClient.post<PlatformCredential>('/api/distribution/credentials', body);
    return data;
  },
  async deleteCredential(id: string): Promise<void> {
    await apiClient.delete(`/api/distribution/credentials/${id}`);
  },
  async schedule(body: {
    platform: string;
    content: string;
    scheduled_for: string;
    project_id?: string;
    client_id?: string;
    post_id?: string;
    media_url?: string;
    ai_generated?: boolean; // COMPLIANCE-01: free-text posts only
    /** Reuse on a retry or double click of one create: the server queues it once (#308). */
    idempotency_key?: string;
    /** Confirm that a time in the past should publish as soon as possible (#309). */
    allow_past?: boolean;
    /** Save without queueing: the scheduler never publishes a draft. */
    draft?: boolean;
  }): Promise<ScheduledPost> {
    const { data } = await apiClient.post<ScheduledPost>('/api/distribution/schedule', body);
    return data;
  },
  async queue(params?: { status?: string; project_id?: string }): Promise<ScheduledPost[]> {
    const { data } = await apiClient.get<ScheduledPost[]>('/api/distribution/queue', { params });
    return data;
  },
  /**
   * Edit or reschedule a pending or draft post, or queue a draft.
   * Rejects with 404, 409 (no longer editable), 422 (time in the past) or 400 (invalid).
   */
  async updateScheduled(id: string, body: ScheduleUpdate): Promise<ScheduledPost> {
    const { data } = await apiClient.patch<ScheduledPost>(`/api/distribution/scheduled/${id}`, body);
    return data;
  },
  /** Cancel a pending, draft or failed post so the scheduler skips it. Rejects with 409 if it already went out. */
  async cancelScheduled(id: string): Promise<ScheduledPost> {
    const { data } = await apiClient.post<ScheduledPost>(`/api/distribution/scheduled/${id}/cancel`);
    return data;
  },
  async publishNow(
    id: string,
    options?: { acknowledgeUnknown?: boolean; expectedRetryCount?: number },
  ): Promise<ScheduledPost> {
    // acknowledgeUnknown: the user checked the platform, so re-send a post that may already
    // be live (BUGS #354). Without it the server answers 409 for such a post.
    // expectedRetryCount: the attempt the row showed; a 409 if another attempt ran since.
    const params: Record<string, string | number | boolean> = {};
    if (options?.acknowledgeUnknown) params.acknowledge_unknown = true;
    if (options?.expectedRetryCount !== undefined) {
      params.expected_retry_count = options.expectedRetryCount;
    }
    const { data } = await apiClient.post<ScheduledPost>(
      `/api/distribution/publish/${id}`,
      undefined,
      Object.keys(params).length ? { params } : undefined,
    );
    return data;
  },
  /**
   * Attach an image to a pending scheduled post, or remove it with `null`.
   * Rejects with 404 (not found / image not found), 409 (no longer pending, or within the
   * 30-minute cutoff) or 400 (platform can't carry an image / an image post needs its image).
   * @param id Scheduled post id.
   * @param mediaAssetId The caller's media asset id, or null to remove the image.
   */
  async attachMedia(id: string, mediaAssetId: string | null): Promise<ScheduledPost> {
    const { data } = await apiClient.put<ScheduledPost>(`/api/distribution/scheduled/${id}/media`, {
      media_asset_id: mediaAssetId,
    });
    return data;
  },
};
