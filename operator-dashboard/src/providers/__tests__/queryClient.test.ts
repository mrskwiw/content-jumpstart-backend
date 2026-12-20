/**
 * Tests for queryClient configuration
 */
import { describe, it, expect } from '@jest/globals';
import { queryClient, retryUpTo, shouldRetryQuery } from '../queryClient';

describe('queryClient', () => {
  it('should be defined', () => {
    expect(queryClient).toBeDefined();
  });

  it('should have default options configured', () => {
    const defaultOptions = queryClient.getDefaultOptions();
    expect(defaultOptions).toBeDefined();
  });

  it('should have query defaults', () => {
    const defaultOptions = queryClient.getDefaultOptions();
    expect(defaultOptions.queries).toBeDefined();
  });

  it('should have mutation defaults', () => {
    const defaultOptions = queryClient.getDefaultOptions();
    expect(defaultOptions.mutations).toBeDefined();
  });

  it('Bug #301: uses shouldRetryQuery as the query retry policy', () => {
    expect(queryClient.getDefaultOptions().queries?.retry).toBe(shouldRetryQuery);
  });
});

describe('shouldRetryQuery (Bug #301)', () => {
  const withStatus = (status: number) => ({ response: { status } });

  it('never retries a 429 - retrying only burns more of the rate-limit window', () => {
    expect(shouldRetryQuery(0, withStatus(429))).toBe(false);
  });

  it('never retries other 4xx client errors', () => {
    expect(shouldRetryQuery(0, withStatus(401))).toBe(false);
    expect(shouldRetryQuery(0, withStatus(404))).toBe(false);
  });

  it('retries server / network errors up to twice', () => {
    expect(shouldRetryQuery(0, withStatus(503))).toBe(true);
    expect(shouldRetryQuery(1, new Error('Network Error'))).toBe(true);
    expect(shouldRetryQuery(2, withStatus(503))).toBe(false);
  });
});

describe('retryUpTo (Bug #301 fix round 1)', () => {
  const withStatus = (status: number) => ({ response: { status } });

  it('never retries a 429 or other 4xx, whatever the cap', () => {
    expect(retryUpTo(1)(0, withStatus(429))).toBe(false);
    expect(retryUpTo(5)(0, withStatus(403))).toBe(false);
  });

  it('caps server / network retries at the given count', () => {
    expect(retryUpTo(1)(0, withStatus(503))).toBe(true);
    expect(retryUpTo(1)(1, withStatus(503))).toBe(false);
    expect(retryUpTo(1)(0, new Error('Network Error'))).toBe(true);
  });
});
