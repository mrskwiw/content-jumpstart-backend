import { describe, it, expect } from '@jest/globals';
import { AxiosError, AxiosHeaders, type InternalAxiosRequestConfig } from 'axios';
import {
  DOWNLOAD_FAILED_MESSAGE,
  FILE_NO_LONGER_AVAILABLE_MESSAGE,
  downloadErrorMessage,
  downloadHint,
  isMediaDeliverable,
} from '../deliverableDownload';

/** An AxiosError carrying an HTTP response with the given status (blob body, as downloads use). */
const httpError = (status: number): AxiosError => {
  const config = { headers: new AxiosHeaders() } as InternalAxiosRequestConfig;
  return new AxiosError('Request failed', 'ERR_BAD_REQUEST', config, undefined, {
    status,
    statusText: '',
    headers: {},
    config,
    data: new Blob(['{"detail":"This file is no longer available"}']),
  });
};

describe('isMediaDeliverable', () => {
  it('recognizes media families', () => {
    for (const f of ['audio', 'video', 'image']) expect(isMediaDeliverable(f)).toBe(true);
    for (const f of ['txt', 'md', 'docx', 'pdf']) expect(isMediaDeliverable(f)).toBe(false);
  });
});

describe('downloadHint', () => {
  it('uses the document format directly for export deliverables', () => {
    expect(downloadHint('docx', 'data/outputs/Acme/report.docx')).toBe('docx');
    expect(downloadHint('md', 'anything')).toBe('md');
  });

  it('derives the real extension from the storage key for media deliverables', () => {
    // Would otherwise save as `deliverable.image` — use the key's real extension.
    expect(downloadHint('image', 'media/u/j/asset-1.png')).toBe('png');
    expect(downloadHint('video', 'media/u/j/clip.MP4')).toBe('mp4');
    expect(downloadHint('audio', 'media/u/j/voice.mp3')).toBe('mp3');
  });

  it('falls back to the format word when the key has no usable extension', () => {
    expect(downloadHint('image', 'media/u/j/noext')).toBe('image');
    expect(downloadHint('image', '')).toBe('image');
    // A path segment that only looks like an extension but is too long is ignored.
    expect(downloadHint('image', 'media/u/j/x.superlongext')).toBe('image');
  });
});

describe('downloadErrorMessage (BUGS #336)', () => {
  it('says the file is no longer available when the server answers 404', () => {
    expect(FILE_NO_LONGER_AVAILABLE_MESSAGE).toBe(
      'This file is no longer available. Export the project again to get a new copy.'
    );
    expect(downloadErrorMessage(httpError(404))).toBe(FILE_NO_LONGER_AVAILABLE_MESSAGE);
  });

  it('falls back to generic copy for any other failure, never the raw error text', () => {
    expect(downloadErrorMessage(httpError(500))).toBe(DOWNLOAD_FAILED_MESSAGE);
    expect(downloadErrorMessage(new Error('Traceback: KeyError boom'))).toBe(DOWNLOAD_FAILED_MESSAGE);
    expect(downloadErrorMessage(undefined)).toBe(DOWNLOAD_FAILED_MESSAGE);
  });

  it('uses a caller-supplied fallback for non-404 failures', () => {
    expect(downloadErrorMessage(httpError(500), 'Try again later.')).toBe('Try again later.');
    expect(downloadErrorMessage(httpError(404), 'Try again later.')).toBe(
      FILE_NO_LONGER_AVAILABLE_MESSAGE
    );
  });
});
