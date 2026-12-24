import { useQuery } from '@tanstack/react-query';
import { stripeApi } from '@/api/stripe';

/** Shown wherever a purchase action is unavailable because Stripe is not set up. */
export const PAYMENTS_OFF_MESSAGE = 'Payments are not configured on this server';

/**
 * Whether this instance can take payments (`GET /api/stripe/config`).
 *
 * Fails open: while loading or if the lookup errors, purchases stay available and the
 * server's own 503 remains the authority. Only an explicit `enabled: false` hides them.
 *
 * @returns `paymentsEnabled` false only when the server says payments are off
 */
export function usePaymentsEnabled(): { paymentsEnabled: boolean } {
  const { data } = useQuery({
    queryKey: ['stripe', 'config'],
    queryFn: () => stripeApi.getConfig(),
    staleTime: 5 * 60 * 1000,
    retry: false,
  });
  return { paymentsEnabled: data?.enabled !== false };
}
