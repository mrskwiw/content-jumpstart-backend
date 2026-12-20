import apiClient from './client';

// Phase 12 — Media generation (audio + video).

export interface MediaAsset {
  id: string;
  kind: string; // audio | clip | video | final
  url: string; // durable storage key (sign via assetUrl())
  duration_s?: number | null;
  mime?: string | null;
}

export interface MediaJob {
  id: string;
  pipeline?: string | null;
  pipeline_run_id?: string | null;
  stage_index: number;
  kind: string;
  provider: string;
  status: string; // queued | processing | awaiting_dependency | done | failed | canceled
  external_id?: string | null;
  output_asset_id?: string | null;
  cost_cents: number;
  error_message?: string | null;
  retry_count: number;
  created_at?: string | null;
}

export interface MediaJobDetail extends MediaJob {
  assets: MediaAsset[];
}

export interface StageEstimate {
  kind: string;
  provider: string;
  cost_cents: number;
}
export interface Estimate {
  pipeline: string;
  stages: StageEstimate[];
  total_cost_cents: number;
}

export interface GenerateResponse {
  estimate: Estimate;
  confirmed: boolean;
  root_job?: MediaJob;
}

export interface GenerateBody {
  pipeline?: string;
  kind?: string;
  spec: Record<string, unknown>;
  client_id?: string;
  project_id?: string;
  confirm: boolean;
  /** Reuse on a retry or double click of one confirm: the server starts the run once (#308). */
  idempotency_key?: string;
}

export interface PipelineShape {
  [name: string]: { kind: string; provider: string }[];
}

/** Whether this instance can run a pipeline (MEDIA-WIZARD-01). `reason` is generic for
 * regular users; administrators also get the missing environment variable names. */
export interface PipelineAvailability {
  available: boolean;
  reason: string | null;
  missing_env?: string[] | null;
}

export interface PipelinesInfo {
  pipelines: PipelineShape;
  availability: Record<string, PipelineAvailability>;
  image_credits: number;
  /** True when MEDIA_DRY_RUN is on: providers are stubbed, nothing is rendered or billed. */
  dry_run?: boolean;
  /** Longest voiceover/talking-head script the server accepts, in characters. */
  max_script_chars?: number;
}

/** One drafted image prompt for a post; size is chosen by the server per platform. */
export interface VisualPrompt {
  post_id: string;
  platform?: string | null;
  prompt: string;
  width: number;
  height: number;
}

export interface VisualItem {
  post_id: string;
  prompt: string;
}

export interface VisualsEstimate {
  images: number;
  credits: number;
  cost_cents: number;
  confirmed: false;
}

export interface VisualsSubmitted {
  batch_id: string;
  images: number;
  credits: number;
  job_ids: string[];
  confirmed: true;
}

export interface VisualJob {
  id: string;
  status: string;
  asset_id: string | null;
  thumbnail_url: string | null;
  error: string | null;
}

export interface PostVisualStatus {
  post_id: string;
  media_asset_id: string | null;
  visual_url: string | null;
  jobs: VisualJob[];
}

/** MEDIA-WIZARD-02: what N image posts cost — captions now, images later in Visuals. */
export interface ImagePostsEstimate {
  image_posts: number;
  caption_credits: number;
  image_credits: number;
}

export interface ImagePostsInput {
  projectId: string;
  count: number;
  captions: boolean;
  topics?: string[];
}

export interface ImagePostsCreated {
  run: { id: string; project_id: string; status: string };
  post_ids: string[];
  captions_written: number;
  credits_charged: number;
  replayed: boolean;
}

/** Statuses after which a job will not change again. */
export const TERMINAL_JOB_STATUSES = ['done', 'failed', 'canceled'] as const;

export const mediaApi = {
  async pipelines(): Promise<PipelinesInfo> {
    const { data } = await apiClient.get<PipelinesInfo>('/api/media/pipelines');
    return data;
  },
  async visualPrompts(postIds: string[]): Promise<VisualPrompt[]> {
    const { data } = await apiClient.post<{ prompts: VisualPrompt[] }>('/api/media/visuals/prompts', {
      post_ids: postIds,
    });
    return data.prompts;
  },
  async estimateVisuals(items: VisualItem[]): Promise<VisualsEstimate> {
    const { data } = await apiClient.post<VisualsEstimate>('/api/media/visuals', { items, confirm: false });
    return data;
  },
  /** Charge and start one image per item. Reuse `idempotencyKey` when retrying the same confirm. */
  async createVisuals(items: VisualItem[], idempotencyKey?: string): Promise<VisualsSubmitted> {
    const { data } = await apiClient.post<VisualsSubmitted>('/api/media/visuals', {
      items,
      confirm: true,
      ...(idempotencyKey ? { idempotency_key: idempotencyKey } : {}),
    });
    return data;
  },
  async estimateImagePosts(input: ImagePostsInput): Promise<ImagePostsEstimate> {
    const { data } = await apiClient.post<ImagePostsEstimate>('/api/media/image-posts', {
      project_id: input.projectId,
      count: input.count,
      captions: input.captions,
      topics: input.topics ?? [],
      confirm: false,
    });
    return data;
  },
  /**
   * Write and save image posts (captions charged when asked for). Reuse the key on retry.
   *
   * @param input - What to create
   * @param idempotencyKey - The request's key; reuse it when retrying the same request
   * @param allowDuplicate - Create the batch even if an identical one was just made
   * @returns The created run and posts
   */
  async createImagePosts(
    input: ImagePostsInput,
    idempotencyKey?: string,
    allowDuplicate?: boolean,
  ): Promise<ImagePostsCreated> {
    const { data } = await apiClient.post<ImagePostsCreated>('/api/media/image-posts', {
      project_id: input.projectId,
      count: input.count,
      captions: input.captions,
      topics: input.topics ?? [],
      confirm: true,
      ...(idempotencyKey ? { idempotency_key: idempotencyKey } : {}),
      ...(allowDuplicate ? { allow_duplicate: true } : {}),
    });
    return data;
  },
  async visualStatus(postIds: string[]): Promise<PostVisualStatus[]> {
    const { data } = await apiClient.get<{ posts: PostVisualStatus[] }>('/api/media/visuals', {
      params: { post_ids: postIds.join(',') },
    });
    return data.posts;
  },
  /**
   * Set or clear a post's visual.
   *
   * @param postId - The post
   * @param mediaAssetId - The chosen asset, or null to clear
   * @returns The updated post as the server serializes it (carries the defaulted alt text)
   */
  async setPostVisual(
    postId: string,
    mediaAssetId: string | null,
  ): Promise<Record<string, unknown> | undefined> {
    const { data } = await apiClient.put<Record<string, unknown> | undefined>(
      `/api/posts/${postId}/visual`,
      { media_asset_id: mediaAssetId },
    );
    return data;
  },
  async generate(body: GenerateBody): Promise<GenerateResponse> {
    const { data } = await apiClient.post<GenerateResponse>('/api/media/generate', body);
    return data;
  },
  async jobs(params?: { status?: string; pipeline?: string; run_id?: string }): Promise<MediaJob[]> {
    const { data } = await apiClient.get<MediaJob[]>('/api/media/jobs', { params });
    return data;
  },
  async job(id: string): Promise<MediaJobDetail> {
    const { data } = await apiClient.get<MediaJobDetail>(`/api/media/jobs/${id}`);
    return data;
  },
  async cancelJob(id: string): Promise<MediaJob> {
    const { data } = await apiClient.post<MediaJob>(`/api/media/jobs/${id}/cancel`);
    return data;
  },
  async cancelRun(runId: string): Promise<{ run_id: string; canceled: number }> {
    const { data } = await apiClient.post(`/api/media/runs/${runId}/cancel`);
    return data;
  },
  /** Re-run the failed/canceled stages of a run (finished stages are kept). */
  async retryRun(runId: string): Promise<{ run_id: string; retried: number }> {
    const { data } = await apiClient.post(`/api/media/runs/${runId}/retry`);
    return data;
  },
  // Fresh signed URL for an asset (JSON — usable from the browser without the 302).
  async assetUrl(assetId: string): Promise<string> {
    const { data } = await apiClient.get<{ url: string }>(`/api/media/assets/${assetId}/url`);
    return data.url;
  },
};
