import { describe, it, expect } from '@jest/globals';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import PaymentSuccess from '../PaymentSuccess';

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
