import { useQuery } from '@tanstack/react-query';
import { stripeApi } from '@/api/stripe';

/** Shown wherever a purchase action is unavailable because Stripe is not set up. */
export const PAYMENTS_OFF_MESSAGE = 'Payments are not configured on this server';

/**
 * Whether this workspace can sell credits: through the control plane if it manages the
 * workspace (`GET /api/stripe/topup-options`, BUGS #371), else through the workspace's
 * own Stripe (`GET /api/stripe/config`).
 *
 * Fails open: while loading or if a lookup errors, purchases stay available and the
 * server's own 503 remains the authority. Only an explicit "off" hides them.
 *
 * @returns `paymentsEnabled` false only when the server says payments are off
 */
export function usePaymentsEnabled(): { paymentsEnabled: boolean } {
  const { data: config } = useQuery({
    queryKey: ['stripe', 'config'],
    queryFn: () => stripeApi.getConfig(),
    staleTime: 5 * 60 * 1000,
    retry: false,
  });
  const { data: topups } = useQuery({
    queryKey: ['stripe', 'topup-options'],
    queryFn: () => stripeApi.getTopupOptions(),
    staleTime: 5 * 60 * 1000,
    retry: false,
  });
  return { paymentsEnabled: topups?.managed ? topups.enabled : config?.enabled !== false };
}
