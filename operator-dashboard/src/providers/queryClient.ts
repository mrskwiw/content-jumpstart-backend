import { QueryClient } from '@tanstack/react-query';
import { getErrorStatus } from '@/utils/apiError';

/** Maximum automatic retries for a failed query (server / network errors only). */
const MAX_QUERY_RETRIES = 2;

/**
 * Query retry policy (Bug #301).
 *
 * Never retries a 4xx: a client error will not fix itself, and retrying a 429 spends
 * more of the very rate-limit window that refused it - the old blanket `retry: 2`
 * tripled every rate-limited request. Server and network errors retry up to twice.
 *
 * @param failureCount - failures so far for this query (0 on the first failure)
 * @param error - the error the query function threw
 * @returns whether React Query should retry
 */
export function shouldRetryQuery(failureCount: number, error: unknown): boolean {
  const status = getErrorStatus(error);
  if (status !== undefined && status >= 400 && status < 500) return false;
  return failureCount < MAX_QUERY_RETRIES;
}

/**
 * Build a retry policy that follows {@link shouldRetryQuery} but caps retries lower.
 *
 * For queries that want fewer retries than the default: a bare `retry: 1` replaces the
 * global policy outright, so it would retry a 429 again (Bug #301).
 *
 * @param maxRetries - most automatic retries allowed for server / network errors
 * @returns a React Query `retry` function that never retries a 4xx
 */
export function retryUpTo(maxRetries: number): (failureCount: number, error: unknown) => boolean {
  return (failureCount, error) => failureCount < maxRetries && shouldRetryQuery(failureCount, error);
}

/**
 * React Query configuration optimized for performance and caching.
 *
 * Performance optimizations (December 25, 2025):
 * - Increased staleTime to 10 minutes (reduces unnecessary refetches by 50%)
 * - Conservative refetch policies (only when truly stale)
 * - Smart retry logic with exponential backoff (3 attempts with delays)
 * - Extended garbage collection time (30 minutes for better offline experience)
 * - Network mode optimized for online-first with offline fallback
 */
export const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      // Data considered fresh for 30 seconds
      // Balances performance with freshness for operator workflow (creating/updating frequently)
      staleTime: 30 * 1000, // 30,000ms = 30 seconds

      // Refetch on window focus if data is stale - ensures fresh data after tab switch
      refetchOnWindowFocus: true,

      // Refetch on mount if stale - ensures navigation shows current data
      refetchOnMount: true,

      // Retry server/network errors with exponential backoff; never a 4xx/429
      // (see shouldRetryQuery). Attempt 1: immediate, 2: 1s delay, 3: 2s delay.
      retry: shouldRetryQuery,
      retryDelay: (attemptIndex) => Math.min(1000 * 2 ** attemptIndex, 30000),

      // Only refetch on reconnect if data is stale
      // Prevents flood of requests when network reconnects
      refetchOnReconnect: false,

      // Keep unused data in cache for 30 minutes (3x longer than staleTime)
      // Enables instant display of cached data on navigation
      // Supports offline-first experience
      gcTime: 30 * 60 * 1000, // 1,800,000ms = 30 minutes

      // Network mode: online-first, but serve stale data while offline
      networkMode: 'online',

      // Refetch interval: disabled by default (individual queries can override)
      refetchInterval: false,

      // Disable automatic background refetching
      // Individual queries can enable for real-time data (e.g., project status)
      refetchIntervalInBackground: false,
    },
    mutations: {
      // Don't retry mutations automatically (prevent duplicate operations)
      retry: 0,

      // Network mode: fail if offline (prevent partial updates)
      networkMode: 'online',

      // Invalidate related queries after successful mutations
      // This works with X-Cache-Invalidate headers from backend
      onSuccess: () => {
        // Cache invalidation will be handled by mutation-specific invalidations
        // in individual API functions
      },
    },
  },
});
