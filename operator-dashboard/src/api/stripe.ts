import apiClient from './client';

export interface CheckoutSessionRequest {
  package_id: string;
  success_url: string;
  cancel_url: string;
  project_id?: string;
  accepted_terms: boolean;
  consent_version?: string;
}

export interface CheckoutSessionResponse {
  checkout_url: string;
  session_id: string;
}

export interface PaymentStatus {
  session_id: string;
  status: 'pending' | 'completed' | 'failed' | 'expired';
  credits: number | null;
  project_id: string | null;
}

export interface PaymentHistoryItem {
  id: string;
  session_id: string;
  amount_usd: number | null;
  credits: number | null;
  status: 'pending' | 'completed' | 'failed' | 'expired';
  package_id: string | null;
  created_at: string;
}

export interface StripeConfig {
  enabled: boolean;
}

/** Fixed top-up sizes a control-plane workspace sells (BUGS #371). */
export interface TopupOptions {
  /** Whether a top-up can be started now. */
  enabled: boolean;
  /** Whether the control plane owns this workspace's billing, so its own packages can't be sold. */
  managed: boolean;
  /** Whether there is an active subscription; without one no credits are sold (BUGS #373). */
  subscribed: boolean;
  amounts: number[];
  price_per_credit_usd: number;
}

export interface TopupRequest {
  credits: number;
  accepted_terms: boolean;
  consent_version?: string;
}

export interface TopupResponse {
  checkout_url: string;
}

export const stripeApi = {
  async getConfig(): Promise<StripeConfig> {
    const { data } = await apiClient.get('/api/stripe/config');
    return data;
  },

  /** Whether this workspace sells top-ups through the control plane, and in what sizes. */
  async getTopupOptions(): Promise<TopupOptions> {
    const { data } = await apiClient.get('/api/stripe/topup-options');
    return data;
  },

  /** Start a top-up; returns the Stripe Checkout URL the control plane created. */
  async createTopup(req: TopupRequest): Promise<TopupResponse> {
    const { data } = await apiClient.post('/api/stripe/topup', req);
    return data;
  },

  async createCheckoutSession(req: CheckoutSessionRequest): Promise<CheckoutSessionResponse> {
    const { data } = await apiClient.post('/api/stripe/checkout', req);
    return data;
  },

  async getPaymentStatus(sessionId: string): Promise<PaymentStatus> {
    const { data } = await apiClient.get(`/api/stripe/payment-status/${sessionId}`);
    return data;
  },

  async getPayments(): Promise<PaymentHistoryItem[]> {
    const { data } = await apiClient.get('/api/stripe/payments');
    return data;
  },

  async getBillingPortalUrl(returnUrl: string): Promise<string> {
    const { data } = await apiClient.post('/api/stripe/portal', { return_url: returnUrl });
    return data.portal_url;
  },
};
