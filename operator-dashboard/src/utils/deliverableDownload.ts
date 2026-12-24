// Deliverable download helpers (MEDIA-DELIVERABLE-SPLIT).

import axios from 'axios';
import { getApiErrorMessage, getErrorStatus } from '@/utils/apiError';

/** Deliverable.format values produced by the Phase-12 media pipeline. */
export const MEDIA_DELIVERABLE_FORMATS = new Set(['audio', 'video', 'image']);

export function isMediaDeliverable(format: string): boolean {
  return MEDIA_DELIVERABLE_FORMATS.has(format);
}

/**
 * The filename-extension hint passed to `deliverablesApi.download`. Document exports
 * carry a real file extension in `format` (txt/md/docx/pdf). Media deliverables carry a
 * media-family word (image/audio/video) that is NOT a usable extension — so a media
 * download would save as `deliverable.image`. Derive the true extension from the storage
 * key (`.../asset.png`) instead; fall back to `format` when no extension is present.
 */
export function downloadHint(format: string, path: string): string {
  if (!isMediaDeliverable(format)) return format;
  const lastSegment = (path || '').split('/').pop() ?? '';
  const dot = lastSegment.lastIndexOf('.');
  if (dot > -1 && dot < lastSegment.length - 1) {
    const ext = lastSegment.slice(dot + 1);
    if (/^[A-Za-z0-9]{1,5}$/.test(ext)) return ext.toLowerCase();
  }
  return format;
}

/** Shown when a deliverable's stored file is gone (backend 404, BUGS #336). */
export const FILE_NO_LONGER_AVAILABLE_MESSAGE =
  'This file is no longer available. Export the project again to get a new copy.';

/** Generic copy for any other download failure. */
export const DOWNLOAD_FAILED_MESSAGE = 'Download failed. Please try again.';

/**
 * User-facing copy for a failed `deliverablesApi.download` call.
 *
 * The backend never regenerates a delivered file on download (BUGS #336): when the
 * stored file is gone (e.g. lost with Render's ephemeral disk after a redeploy) it
 * answers 404 "This file is no longer available". Downloads use
 * `responseType: 'blob'`, so the JSON detail arrives as a Blob — the status is the
 * reliable signal. Never returns raw exception text.
 *
 * @param error - Whatever the download call rejected with.
 * @param fallback - Copy for non-404 failures (defaults to {@link DOWNLOAD_FAILED_MESSAGE}).
 * @returns The message to show the user.
 */
export function downloadErrorMessage(error: unknown, fallback: string = DOWNLOAD_FAILED_MESSAGE): string {
  if (axios.isAxiosError(error) && error.response?.status === 404) {
    return FILE_NO_LONGER_AVAILABLE_MESSAGE;
  }
  // The body is a Blob, but the Retry-After header is readable: say when to try again.
  if (getErrorStatus(error) === 429) {
    return getApiErrorMessage(error, fallback);
  }
  return fallback;
}
