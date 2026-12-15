import { cacheHitPercent } from '../cacheRatio';

describe('cacheHitPercent (BUGS #277)', () => {
  it('never exceeds 100% however heavily the prompt is cached', () => {
    // Prod showed "3.8K (481.8%)": cache reads far larger than uncached input + output.
    expect(cacheHitPercent(500, 0, 3800)).toBeCloseTo(88.37, 1);
    expect(cacheHitPercent(0, 0, 3800)).toBe(100);
  });

  it('counts cache writes as input that was not a hit', () => {
    expect(cacheHitPercent(100, 100, 200)).toBe(50);
  });

  it('is 0 with no input at all', () => {
    expect(cacheHitPercent(0, 0, 0)).toBe(0);
  });

  it('treats negative or non-finite counters as 0', () => {
    expect(cacheHitPercent(-10, 0, 20)).toBe(100);
    expect(cacheHitPercent(NaN, Infinity, 20)).toBe(100);
    expect(cacheHitPercent(10, 0, -5)).toBe(0);
  });
});
