import { describe, it, expect } from '@jest/globals';
import { formatDuration, humanizeEnum } from '../researchFormat';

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
