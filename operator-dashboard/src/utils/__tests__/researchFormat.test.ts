import { describe, it, expect } from '@jest/globals';
import { formatDuration, friendlyJobError, GENERIC_JOB_ERROR, humanizeEnum } from '../researchFormat';

describe('formatDuration', () => {
  it('formats float seconds without raw decimals', () => {
    expect(formatDuration(1130.92020600000001)).toBe('18m 51s');
  });
  it('formats short and exact durations', () => {
    expect(formatDuration(42.4)).toBe('42s');
    expect(formatDuration(65)).toBe('1m 5s');
    expect(formatDuration(3600)).toBe('1h 0m');
    expect(formatDuration(3725)).toBe('1h 2m');
  });
  it('returns a dash for missing/zero/invalid', () => {
    expect(formatDuration(undefined)).toBe('—');
    expect(formatDuration(null)).toBe('—');
    expect(formatDuration(0)).toBe('—');
    expect(formatDuration(Number.NaN)).toBe('—');
  });
});

describe('humanizeEnum', () => {
  it('humanises snake_case and capitalised enum values', () => {
    expect(humanizeEnum('competitive_analysis')).toBe('Competitive Analysis');
    expect(humanizeEnum('Competitive_analysis')).toBe('Competitive Analysis');
    expect(humanizeEnum('talking_head')).toBe('Talking Head');
  });
  it('keeps known acronyms upper-case', () => {
    expect(humanizeEnum('seo_keyword_research')).toBe('SEO Keyword Research');
  });
  it('handles empty input', () => {
    expect(humanizeEnum('')).toBe('');
    expect(humanizeEnum(undefined)).toBe('');
  });
  it('leaves labels that already contain spaces unchanged', () => {
    expect(humanizeEnum('SEO Keyword Research')).toBe('SEO Keyword Research');
    expect(humanizeEnum('Competitive Analysis')).toBe('Competitive Analysis');
  });
  it('splits camelCase keys into words (sentence case)', () => {
    expect(humanizeEnum('marketShare')).toBe('Market share');
    expect(humanizeEnum('seoScore')).toBe('SEO score');
  });
});

describe('friendlyJobError (QA-1223 #342: never raw provider text)', () => {
  it('returns null when there is no error', () => {
    expect(friendlyJobError(null)).toBeNull();
    expect(friendlyJobError('')).toBeNull();
  });

  it.each([
    ['HEYGEN_API_KEY is not set', /isn't set up on this workspace/i],
    ['Upstream stage mj-1 failed; pipeline cannot continue.', /earlier step failed/i],
    ['Submission was interrupted; not retried automatically to avoid a duplicate charge.', /interrupted/i],
    ['Render timed out after 300s', /took too long/i],
    ['HTTP 429 rate limit exceeded', /busy right now/i],
    ['Insufficient credits', /enough credits/i],
  ])('maps the known case %s', (raw, expected) => {
    expect(friendlyJobError(raw)).toMatch(expected);
    expect(friendlyJobError(raw)).not.toContain(raw);
  });

  it('shows a fixed message for anything else, never the provider text', () => {
    const raw = 'HeyGen 500: {"trace":"/srv/app/provider.py line 88","request_id":"abc-123"}';
    expect(friendlyJobError(raw)).toBe(GENERIC_JOB_ERROR);
    expect(GENERIC_JOB_ERROR).toBe('This job failed. Try again, or contact support if it keeps failing.');
  });
});
