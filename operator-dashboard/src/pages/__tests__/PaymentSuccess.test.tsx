import { describe, it, expect, jest } from '@jest/globals';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import PaymentSuccess from '../PaymentSuccess';
import { stripeApi } from '@/api/stripe';

jest.mock('@/api/stripe', () => ({ stripeApi: { getPaymentStatus: jest.fn() } }));

function renderAt(url: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[url]}>
        <PaymentSuccess />
      </MemoryRouter>
    </QueryClientProvider>
  );
}

describe('PaymentSuccess without a session id (issue-036)', () => {
  it('links to the Dashboard and Credits instead of a dead end', () => {
    renderAt('/payment-success');
    expect(screen.getByText(/no payment to show/i)).toBeTruthy();
    expect(screen.getByRole('link', { name: /dashboard/i }).getAttribute('href')).toBe('/dashboard');
    expect(screen.getByRole('link', { name: /credits/i }).getAttribute('href')).toBe(
      '/dashboard/settings?tab=credits'
    );
  });
});

describe('PaymentSuccess with an unknown or failing session', () => {
  it("says we couldn't confirm the payment and links to Credits, never 'may have been processed'", async () => {
    (stripeApi.getPaymentStatus as jest.Mock).mockImplementation(() =>
      Promise.reject({ response: { status: 404, data: { detail: 'Session not found' } } })
    );
    renderAt('/payment-success?session_id=cs_bogus');
    expect(await screen.findByText(/we couldn't confirm this payment/i)).toBeTruthy();
    expect(screen.getByRole('link', { name: /credits/i }).getAttribute('href')).toBe(
      '/dashboard/settings?tab=credits'
    );
    expect(screen.queryByText(/may have been processed/i)).toBeNull();
  });
});
