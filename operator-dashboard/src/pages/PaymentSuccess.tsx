import { useEffect, useState } from 'react';
import { Link, useSearchParams, useNavigate } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { stripeApi } from '@/api/stripe';

export default function PaymentSuccess() {
  const [searchParams] = useSearchParams();
  const navigate = useNavigate();
  const sessionId = searchParams.get('session_id');
  const [timedOut, setTimedOut] = useState(false);

  const { data: status, isError } = useQuery({
    queryKey: ['payment-status', sessionId],
    queryFn: () => stripeApi.getPaymentStatus(sessionId!),
    enabled: !!sessionId && !timedOut,
    retry: false,
    refetchInterval: (query) =>
      query.state.data?.status === 'pending' ? 2000 : false,
  });

  // 30-second timeout
  useEffect(() => {
    const timer = setTimeout(() => setTimedOut(true), 30000);
    return () => clearTimeout(timer);
  }, []);

  // On completion, navigate back to wizard
  useEffect(() => {
    if (status?.status === 'completed') {
      const pending = sessionStorage.getItem('stripe_pending');
      sessionStorage.removeItem('stripe_pending');
      if (pending) {
        try {
          const { projectId, clientId } = JSON.parse(pending);
          navigate('/dashboard/wizard', {
            state: { projectId, clientId, step: 'quality' },
          });
          return;
        } catch {
          // ignore — malformed pending payload; fall through to default dashboard nav
        }
      }
      navigate('/dashboard');
    }
  }, [status?.status, navigate]);

  if (!sessionId) {
    return (
      <div className="flex min-h-screen items-center justify-center">
        <div className="text-center">
          <h1 className="text-2xl font-semibold text-neutral-900 dark:text-neutral-100 mb-2">
            No payment to show
          </h1>
          <p className="text-neutral-600 dark:text-neutral-400 mb-4">
            This page needs a payment link from checkout. If you just paid, your credits will
            appear in your balance shortly.
          </p>
          <div className="flex items-center justify-center gap-3">
            <Link
              to="/dashboard"
              className="rounded-md bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700"
            >
              Go to Dashboard
            </Link>
            <Link
              to="/dashboard/settings?tab=credits"
              className="rounded-md border border-neutral-300 px-4 py-2 text-sm font-medium text-neutral-700 hover:bg-neutral-50 dark:border-neutral-600 dark:text-neutral-200 dark:hover:bg-neutral-800"
            >
              View Credits
            </Link>
          </div>
        </div>
      </div>
    );
  }

  if (status?.status === 'failed' || status?.status === 'expired') {
    return (
      <div className="flex min-h-screen items-center justify-center">
        <div className="text-center">
          <h1 className="text-2xl font-semibold text-red-600 mb-2">Payment Failed</h1>
          <p className="text-neutral-600 dark:text-neutral-400 mb-4">
            Your payment was not completed. No credits were charged.
          </p>
          <button
            onClick={() => navigate(-1)}
            className="rounded-md bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700"
          >
            Try Again
          </button>
        </div>
      </div>
    );
  }

  if (isError && !status) {
    return (
      <div className="flex min-h-screen items-center justify-center">
        <div className="text-center">
          <h1 className="text-2xl font-semibold text-neutral-900 dark:text-neutral-100 mb-2">
            We couldn&apos;t confirm this payment
          </h1>
          <p className="text-neutral-600 dark:text-neutral-400 mb-4">
            We couldn&apos;t find a payment for this link. If you were charged, your credits will
            appear in your balance shortly. Check your credits before trying again.
          </p>
          <div className="flex items-center justify-center gap-3">
            <Link
              to="/dashboard/settings?tab=credits"
              className="rounded-md bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700"
            >
              View Credits
            </Link>
            <Link
              to="/dashboard"
              className="rounded-md border border-neutral-300 px-4 py-2 text-sm font-medium text-neutral-700 hover:bg-neutral-50 dark:border-neutral-600 dark:text-neutral-200 dark:hover:bg-neutral-800"
            >
              Go to Dashboard
            </Link>
          </div>
        </div>
      </div>
    );
  }

  if (timedOut) {
    return (
      <div className="flex min-h-screen items-center justify-center">
        <div className="text-center">
          <h1 className="text-2xl font-semibold text-neutral-900 dark:text-neutral-100 mb-2">
            Taking Longer Than Expected
          </h1>
          <p className="text-neutral-600 dark:text-neutral-400 mb-4">
            Your payment may have been processed. Please check your credit balance.
          </p>
          <button
            onClick={() => navigate('/dashboard')}
            className="rounded-md bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700"
          >
            Go to Dashboard
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="flex min-h-screen items-center justify-center">
      <div className="text-center">
        <div className="mx-auto mb-4 h-12 w-12 animate-spin rounded-full border-4 border-blue-600 border-t-transparent" />
        <h1 className="text-2xl font-semibold text-neutral-900 dark:text-neutral-100 mb-2">
          Processing Payment
        </h1>
        <p className="text-neutral-600 dark:text-neutral-400">
          {status?.status === 'completed'
            ? `Success! ${status.credits} credits added. Redirecting...`
            : 'Confirming your payment with Stripe...'}
        </p>
      </div>
    </div>
  );
}
