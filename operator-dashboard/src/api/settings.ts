/**
 * Settings API - User preferences and integrations
 */

import apiClient from './client';

/** Where a web-search key comes from: saved by an admin in the app, or the deploy environment. */
export type WebSearchKeySource = 'app' | 'environment';

/** The instance's web-search configuration, shared by every user (#345, Task 23). Never the keys. */
export interface WebSearchConfig {
  provider: 'brave' | 'tavily' | 'serpapi' | 'stub';
  brave_api_key_configured: boolean;
  tavily_api_key_configured: boolean;
  serpapi_api_key_configured: boolean;
  brave_api_key_source?: WebSearchKeySource | null;
  tavily_api_key_source?: WebSearchKeySource | null;
  serpapi_api_key_source?: WebSearchKeySource | null;
  /** Whether the caller may change these settings (admins only). */
  can_edit?: boolean;
}


export interface WebSearchConfigUpdate {
  provider: 'brave' | 'tavily' | 'serpapi' | 'stub';
  brave_api_key?: string | null;
  tavily_api_key?: string | null;
  serpapi_api_key?: string | null;
}

export interface TestConnectionRequest {
  provider: 'brave' | 'tavily' | 'serpapi';
  /** Omit to test the instance's current key (admins only). */
  api_key?: string;
}

export interface TestConnectionResponse {
  success: boolean;
  message: string;
  provider: string;
  results_count?: number;
}

export interface IntegrationStatus {
  web_search: boolean;
  brave: boolean;
  tavily: boolean;
  serpapi: boolean;
  dataforseo: boolean;
  /** The platform's Anthropic key (the generation engine) is configured. */
  anthropic?: boolean;
}

export const settingsApi = {
  /**
   * Get current web search configuration
   */
  getWebSearchConfig: async (): Promise<WebSearchConfig> => {
    const response = await apiClient.get<WebSearchConfig>('/api/settings/web-search');
    return response.data;
  },

  /**
   * Update web search configuration
   */
  updateWebSearchConfig: async (update: WebSearchConfigUpdate): Promise<WebSearchConfig> => {
    const response = await apiClient.post<WebSearchConfig>('/api/settings/web-search', update);
    return response.data;
  },

  /**
   * Test web search API connection
   */
  testConnection: async (request: TestConnectionRequest): Promise<TestConnectionResponse> => {
    const response = await apiClient.post<TestConnectionResponse>(
      '/api/settings/web-search/test',
      request
    );
    return response.data;
  },

  /**
   * Delete API key for a provider
   */
  deleteApiKey: async (provider: 'brave' | 'tavily' | 'serpapi'): Promise<void> => {
    await apiClient.delete(`/api/settings/web-search/keys/${provider}`);
  },

  /**
   * Get integration availability status
   */
  getIntegrationStatus: async (): Promise<IntegrationStatus> => {
    const response = await apiClient.get<IntegrationStatus>('/api/settings/integrations/status');
    return response.data;
  },
};
