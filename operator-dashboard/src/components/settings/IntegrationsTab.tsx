import { useAutoRefreshInterval } from '@/hooks/usePreferences';
import apiClient from '@/api/client';
import { AccessibleOverlay, OverlayTitle } from '@/components/ui/AccessibleOverlay';
import { useState } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import {
  settingsApi,
  WebSearchConfigUpdate,
  type WebSearchKeySource,
} from '@/api/settings';
import { webSearchKeyStatus, WEB_SEARCH_ADMIN_ONLY } from '@/utils/webSearchStatus';
import { getApiErrorMessage } from '@/utils/apiError';
import { QueryErrorState } from '@/components/ui/QueryErrorState';
import {
  Server, TrendingUp, Mail, Database, Globe, Search, Key,
  CheckCircle, AlertCircle, Eye, EyeOff, RefreshCw, Save, X,
} from 'lucide-react';

interface ApiKey {
  id: string;
  name: string;
  key: string;
  created: string;
  lastUsed: string;
  usageCount: number;
  status: 'active' | 'revoked';
}

interface Integration {
  id: string;
  name: string;
  type: 'anthropic' | 'pytrends' | 'email' | 'storage' | 'analytics' | 'brave' | 'tavily' | 'serpapi';
  status: 'connected' | 'disconnected' | 'error';
  configured: boolean;
  lastSync?: string;
  // Bug fix (2026-09-19 QA audit, issue-003/004): these cards used to show a live
  // "Connected"/"Error" status badge and a "Configure"/"Connect" button that only
  // revealed "Coming Soon" AFTER the user clicked through — undisclosed until
  // clicked, and Google Analytics' fake "Error" badge had no working recovery
  // path. pytrends/brave/tavily/serpapi are real, queried from live endpoints
  // below; the rest (anthropic, email, storage, analytics) have no real
  // configuration UI behind them yet — isMock marks those so the card discloses
  // Coming Soon upfront instead of behind a click.
  isMock?: boolean;
  /** Web search only: where the instance's key comes from (Task 23). */
  source?: WebSearchKeySource | null;
}

/** Web-search providers whose keys are per instance and admin-set (#345, Task 23). */
const WEB_SEARCH_TYPES: ReadonlyArray<Integration['type']> = ['brave', 'tavily', 'serpapi'];

/**
 * Card subtitle for an integration.
 *
 * @param integration - The integration card
 * @returns "Ready", "Ready — saved in app", "Not configured", ...
 */
function integrationSubtitle(integration: Integration): string {
  if (integration.isMock) return 'Management UI not built yet';
  if (!integration.configured) return 'Not configured';
  if (integration.source === 'app') return 'Ready — saved in app';
  if (integration.source === 'environment') return 'Ready — deploy environment';
  return integration.lastSync ? `Last synced ${formatTimeAgo(integration.lastSync)}` : 'Ready';
}

const mockApiKeys: ApiKey[] = [
  { id: '1', name: 'Production API Key', key: 'sk_prod_abc123***************************', created: '2024-01-15', lastUsed: '2025-12-17T14:30:00', usageCount: 1247, status: 'active' },
  { id: '2', name: 'Development API Key', key: 'sk_dev_xyz789***************************', created: '2024-06-20', lastUsed: '2025-12-16T10:15:00', usageCount: 523, status: 'active' },
];

const mockIntegrations: Integration[] = [
  // Anthropic is the live generation engine, but its key is platform-managed (an
  // environment variable), so the card shows real status and no key form (Bug #317).
  { id: '1', name: 'Anthropic Claude API', type: 'anthropic', status: 'disconnected', configured: false },
  // Status comes from GET /api/health/pytrends; until it answers, don't claim a connection
  // (BUGS #279: this was hardcoded "connected" with a fake "synced 0m ago").
  { id: '2', name: 'Google Trends (Pytrends)', type: 'pytrends', status: 'disconnected', configured: false },
  { id: '3', name: 'Email Service (SendGrid)', type: 'email', status: 'disconnected', configured: false, isMock: true },
  { id: '4', name: 'Cloud Storage (S3)', type: 'storage', status: 'disconnected', configured: false, isMock: true },
  { id: '5', name: 'Analytics (Google Analytics)', type: 'analytics', status: 'error', configured: true, lastSync: '2025-12-16T08:00:00', isMock: true },
  { id: '6', name: 'Brave Search', type: 'brave', status: 'disconnected', configured: false },
  { id: '7', name: 'Tavily Web Search', type: 'tavily', status: 'disconnected', configured: false },
  { id: '8', name: 'SerpAPI (Google Search)', type: 'serpapi', status: 'disconnected', configured: false },
];

function getIntegrationBadge(status: Integration['status']) {
  switch (status) {
    case 'connected': return 'bg-green-100 dark:bg-green-900/20 text-green-700 dark:text-green-400 border-green-200 dark:border-green-700';
    case 'disconnected': return 'bg-neutral-100 dark:bg-neutral-800 text-neutral-700 dark:text-neutral-300 border-neutral-200 dark:border-neutral-700';
    case 'error': return 'bg-red-100 dark:bg-red-900/20 text-red-700 dark:text-red-400 border-red-200 dark:border-red-700';
  }
}

function getIntegrationIcon(type: Integration['type']) {
  switch (type) {
    case 'anthropic': return Server;
    case 'pytrends': return TrendingUp;
    case 'email': return Mail;
    case 'storage': return Database;
    case 'analytics': return Globe;
    case 'brave': case 'tavily': case 'serpapi': return Search;
  }
}

function formatTimeAgo(dateString?: string) {
  if (!dateString) return 'Never';
  const diffMs = Date.now() - new Date(dateString).getTime();
  const diffMins = Math.floor(diffMs / 60000);
  const diffHours = Math.floor(diffMs / 3600000);
  const diffDays = Math.floor(diffMs / 86400000);
  if (diffMins < 60) return `${diffMins}m ago`;
  if (diffHours < 24) return `${diffHours}h ago`;
  return `${diffDays}d ago`;
}

function NewApiKeyModal({ onClose, onSubmit, isSubmitting }: { onClose: () => void; onSubmit: (name: string) => void; isSubmitting: boolean }) {
  const [name, setName] = useState('');
  return (
    <AccessibleOverlay open onClose={onClose} className="fixed inset-0 z-50 flex items-center justify-center bg-neutral-900/40 dark:bg-black/60 px-4">
      <div className="w-full max-w-md rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6 shadow-xl">
        <div className="flex items-center justify-between mb-6">
          <div>
            <OverlayTitle className="text-lg font-semibold text-neutral-900 dark:text-neutral-100">Create API Key</OverlayTitle>
            <p className="text-sm text-neutral-600 dark:text-neutral-400 mt-1">Generate a new API key for integrations</p>
          </div>
          <button aria-label="Close" onClick={onClose} className="rounded-lg p-2 text-neutral-400 dark:text-neutral-500 hover:bg-neutral-100 dark:hover:bg-neutral-800 hover:text-neutral-600 dark:hover:text-neutral-300">
            <X className="h-5 w-5" />
          </button>
        </div>
        <div className="space-y-4">
          <div>
            <label htmlFor="new-api-key-name" className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-2">Key Name</label>
            <input id="new-api-key-name" type="text" value={name} onChange={e => setName(e.target.value)} placeholder="e.g., Production API Key" className="w-full rounded-lg border border-neutral-300 dark:border-neutral-700 bg-white dark:bg-neutral-800 text-neutral-900 dark:text-neutral-100 px-3 py-2 text-sm focus:border-primary-500 focus:outline-none focus:ring-1 focus:ring-primary-500" />
          </div>
          <div className="rounded-lg border border-amber-200 dark:border-amber-700 bg-amber-50 dark:bg-amber-900/20 p-3">
            <div className="flex gap-2">
              <AlertCircle className="h-4 w-4 text-amber-600 dark:text-amber-400 flex-shrink-0 mt-0.5" />
              <p className="text-xs text-amber-700 dark:text-amber-300">Make sure to copy your API key now. You won't be able to see it again!</p>
            </div>
          </div>
        </div>
        <div className="mt-6 flex justify-end gap-3">
          <button onClick={onClose} className="rounded-lg border border-neutral-300 dark:border-neutral-700 bg-white dark:bg-neutral-800 px-4 py-2 text-sm font-medium text-neutral-700 dark:text-neutral-300 hover:bg-neutral-50 dark:hover:bg-neutral-700">Cancel</button>
          <button disabled={!name || isSubmitting} onClick={() => onSubmit(name)} className="inline-flex items-center gap-2 rounded-lg bg-primary-600 dark:bg-primary-500 px-4 py-2 text-sm font-medium text-white shadow-sm hover:bg-primary-700 dark:hover:bg-primary-600 disabled:opacity-50">
            <Key className="h-4 w-4" />
            {isSubmitting ? 'Creating...' : 'Create Key'}
          </button>
        </div>
      </div>
    </AccessibleOverlay>
  );
}

/**
 * Configure dialog for one integration. Web-search keys are editable only when
 * ``canEdit`` (an admin); everyone else gets the status read-only (Task 23).
 */
function ConfigureIntegrationModal({ integration, canEdit, onClose }: { integration: Integration; canEdit: boolean; onClose: () => void }) {
  const [apiKey, setApiKey] = useState('');
  const [showKey, setShowKey] = useState(false);
  const [testing, setTesting] = useState(false);
  const [saving, setSaving] = useState(false);
  const [testResult, setTestResult] = useState<{ success: boolean; message: string } | null>(null);
  const queryClient = useQueryClient();

  const Icon = getIntegrationIcon(integration.type);
  const isWebSearch = WEB_SEARCH_TYPES.includes(integration.type) && canEdit;
  const isReadOnlyWebSearch = WEB_SEARCH_TYPES.includes(integration.type) && !canEdit;

  const handleTest = async () => {
    // Bug #317: with nothing typed, test the key already saved on the server.
    if (!apiKey.trim() && !integration.configured) { setTestResult({ success: false, message: 'Please enter an API key first' }); return; }
    setTesting(true); setTestResult(null);
    try {
      const { settingsApi: api } = await import('@/api/settings');
      const provider = integration.type as 'brave' | 'tavily' | 'serpapi';
      const result = await api.testConnection(apiKey.trim() ? { provider, api_key: apiKey } : { provider });
      setTestResult(result);
    } catch (error: unknown) {
      setTestResult({ success: false, message: getApiErrorMessage(error, 'Connection test failed') });
    } finally { setTesting(false); }
  };

  const handleSave = async () => {
    setSaving(true);
    try {
      const { settingsApi: api } = await import('@/api/settings');
      if (isWebSearch) {
        const update: WebSearchConfigUpdate = { provider: integration.type as WebSearchConfigUpdate['provider'], [`${integration.type}_api_key`]: apiKey || null };
        await api.updateWebSearchConfig(update);
        queryClient.invalidateQueries({ queryKey: ['integrations'] });
        setTestResult({ success: true, message: 'API key saved successfully!' });
        setTimeout(() => onClose(), 1500);
      }
    } catch (error: unknown) {
      setTestResult({ success: false, message: getApiErrorMessage(error, 'Failed to save API key') });
    } finally { setSaving(false); }
  };

  return (
    <AccessibleOverlay open onClose={onClose} className="fixed inset-0 z-50 flex items-center justify-center bg-neutral-900/40 dark:bg-black/60 px-4">
      <div className="w-full max-w-md rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6 shadow-xl">
        <div className="flex items-center justify-between mb-6">
          <div className="flex items-center gap-3">
            <div className="rounded-lg bg-neutral-100 dark:bg-neutral-800 p-2"><Icon className="h-5 w-5 text-neutral-600 dark:text-neutral-400" /></div>
            <div>
              <OverlayTitle className="text-lg font-semibold text-neutral-900 dark:text-neutral-100">Configure {integration.name}</OverlayTitle>
              <p className="text-sm text-neutral-600 dark:text-neutral-400 mt-1">Integration settings and credentials</p>
            </div>
          </div>
          <button aria-label="Close integration configuration" onClick={onClose} className="rounded-lg p-2 text-neutral-400 dark:text-neutral-500 hover:bg-neutral-100 dark:hover:bg-neutral-800 hover:text-neutral-600 dark:hover:text-neutral-300"><X className="h-5 w-5" /></button>
        </div>

        {isReadOnlyWebSearch ? (
          <div className="space-y-3 mb-6">
            <p className="text-sm text-neutral-700 dark:text-neutral-300">
              {webSearchKeyStatus(integration.configured, integration.source)}. This key is shared by everyone on this instance.
            </p>
            <p role="note" className="flex items-center gap-2 rounded-lg border border-amber-200 dark:border-amber-700 bg-amber-50 dark:bg-amber-900/20 p-3 text-sm text-amber-800 dark:text-amber-300">
              <AlertCircle className="h-4 w-4 flex-shrink-0" />
              {WEB_SEARCH_ADMIN_ONLY}
            </p>
          </div>
        ) : isWebSearch ? (
          <div className="space-y-4 mb-6">
            <div>
              <label htmlFor="integration-api-key" className="block text-sm font-medium text-neutral-700 dark:text-neutral-300 mb-2">API Key</label>
              <div className="relative">
                <input id="integration-api-key" type={showKey ? 'text' : 'password'} value={apiKey} onChange={e => setApiKey(e.target.value)} placeholder={`Enter your ${integration.name} API key`} className="w-full rounded-lg border border-neutral-300 dark:border-neutral-700 bg-white dark:bg-neutral-800 text-neutral-900 dark:text-neutral-100 px-3 py-2 pr-10 text-sm focus:border-primary-500 focus:outline-none focus:ring-1 focus:ring-primary-500" />
                <button aria-label={showKey ? 'Hide API key' : 'Show API key'} type="button" onClick={() => setShowKey(!showKey)} className="absolute right-2 top-1/2 -translate-y-1/2 text-neutral-400 hover:text-neutral-600 dark:hover:text-neutral-300">
                  {showKey ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
                </button>
              </div>
              <p className="text-xs text-neutral-500 dark:text-neutral-400 mt-1">
                Get your API key from{' '}
                {integration.type === 'brave' && <a href="https://brave.com/search/api/" target="_blank" rel="noopener noreferrer" className="text-primary-600 dark:text-primary-400 hover:underline">Brave Search API</a>}
                {integration.type === 'tavily' && <a href="https://tavily.com/" target="_blank" rel="noopener noreferrer" className="text-primary-600 dark:text-primary-400 hover:underline">Tavily</a>}
                {integration.type === 'serpapi' && <a href="https://serpapi.com/" target="_blank" rel="noopener noreferrer" className="text-primary-600 dark:text-primary-400 hover:underline">SerpAPI</a>}
              </p>
            </div>
            {testResult && (
              <div className={`rounded-lg p-3 ${testResult.success ? 'bg-green-50 dark:bg-green-900/20 border border-green-200 dark:border-green-700' : 'bg-red-50 dark:bg-red-900/20 border border-red-200 dark:border-red-700'}`}>
                <div className="flex gap-2">
                  {testResult.success ? <CheckCircle className="h-4 w-4 text-green-600 dark:text-green-400 flex-shrink-0 mt-0.5" /> : <AlertCircle className="h-4 w-4 text-red-600 dark:text-red-400 flex-shrink-0 mt-0.5" />}
                  <p className={`text-sm ${testResult.success ? 'text-green-700 dark:text-green-300' : 'text-red-700 dark:text-red-300'}`}>{testResult.message}</p>
                </div>
              </div>
            )}
          </div>
        ) : integration.type === 'anthropic' ? (
          <div className="rounded-lg border border-blue-200 dark:border-blue-700 bg-blue-50 dark:bg-blue-900/20 p-4 mb-6">
            <div className="flex gap-2">
              <AlertCircle className="h-4 w-4 text-blue-600 dark:text-blue-400 flex-shrink-0 mt-0.5" />
              <div>
                <p className="text-sm font-medium text-blue-900 dark:text-blue-100">{integration.configured ? 'Connected' : 'Not configured'}</p>
                <p className="text-sm text-blue-700 dark:text-blue-300 mt-1">Anthropic Claude generates your content. Its key is managed by the platform (set when your instance is provisioned), so there is nothing to enter here.{integration.configured ? '' : ' Contact support to have it configured.'}</p>
              </div>
            </div>
          </div>
        ) : integration.type === 'pytrends' ? (
          <div className="rounded-lg border border-blue-200 dark:border-blue-700 bg-blue-50 dark:bg-blue-900/20 p-4 mb-6">
            <div className="flex gap-2">
              <AlertCircle className="h-4 w-4 text-blue-600 dark:text-blue-400 flex-shrink-0 mt-0.5" />
              <div>
                <p className="text-sm font-medium text-blue-900 dark:text-blue-100">No Configuration Required</p>
                <p className="text-sm text-blue-700 dark:text-blue-300 mt-1">Google Trends (Pytrends) is a Python library that doesn't require an API key. It's ready to use.</p>
              </div>
            </div>
          </div>
        ) : (
          <div className="rounded-lg border border-amber-200 dark:border-amber-700 bg-amber-50 dark:bg-amber-900/20 p-4 mb-6">
            <div className="flex gap-2">
              <AlertCircle className="h-4 w-4 text-amber-600 dark:text-amber-400 flex-shrink-0 mt-0.5" />
              <div>
                <p className="text-sm font-medium text-amber-900 dark:text-amber-100">Coming Soon</p>
                <p className="text-sm text-amber-700 dark:text-amber-300 mt-1">Configuration for {integration.name} will be available soon.</p>
              </div>
            </div>
          </div>
        )}

        <div className="flex justify-end gap-3">
          {isWebSearch ? (
            <>
              <button onClick={onClose} disabled={testing || saving} className="rounded-lg border border-neutral-300 dark:border-neutral-700 bg-white dark:bg-neutral-800 px-4 py-2 text-sm font-medium text-neutral-700 dark:text-neutral-300 hover:bg-neutral-50 dark:hover:bg-neutral-700 disabled:opacity-50">Cancel</button>
              <button onClick={handleTest} disabled={(!apiKey.trim() && !integration.configured) || testing || saving} className="inline-flex items-center gap-2 rounded-lg border border-neutral-300 dark:border-neutral-700 bg-white dark:bg-neutral-800 px-4 py-2 text-sm font-medium text-neutral-700 dark:text-neutral-300 hover:bg-neutral-50 dark:hover:bg-neutral-700 disabled:opacity-50">
                {testing ? <RefreshCw className="h-4 w-4 animate-spin" /> : <CheckCircle className="h-4 w-4" />}
                {testing ? 'Testing...' : apiKey.trim() || !integration.configured ? 'Test Connection' : 'Test saved key'}
              </button>
              <button onClick={handleSave} disabled={!apiKey.trim() || saving} className="inline-flex items-center gap-2 rounded-lg bg-primary-600 dark:bg-primary-500 px-4 py-2 text-sm font-medium text-white shadow-sm hover:bg-primary-700 dark:hover:bg-primary-600 disabled:opacity-50">
                {saving ? <RefreshCw className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}
                {saving ? 'Saving...' : 'Save API Key'}
              </button>
            </>
          ) : (
            <button onClick={onClose} className="rounded-lg bg-primary-600 dark:bg-primary-500 px-4 py-2 text-sm font-medium text-white shadow-sm hover:bg-primary-700 dark:hover:bg-primary-600">Close</button>
          )}
        </div>
      </div>
    </AccessibleOverlay>
  );
}

export function IntegrationsTab() {
  const pollMs = useAutoRefreshInterval(30000);
  const queryClient = useQueryClient();
  const [showNewApiKeyModal, setShowNewApiKeyModal] = useState(false);
  const [showKeyValue, setShowKeyValue] = useState<string | null>(null);
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const [showConfigureModal, setShowConfigureModal] = useState<Integration | null>(null);

  const { data: apiKeys = mockApiKeys } = useQuery({
    queryKey: ['api-keys'],
    queryFn: async () => { await new Promise(r => setTimeout(r, 300)); return mockApiKeys; },
  });

  const { data: pytrendsHealth } = useQuery({
    queryKey: ['health', 'pytrends'],
    // apiClient sends the auth header; a bare fetch() could never pass the auth check.
    queryFn: async () => (await apiClient.get<{ status: 'available' | 'unavailable' }>('/api/health/pytrends')).data,
    refetchInterval: pollMs,
  });

  const webSearchQuery = useQuery({
    queryKey: ['settings', 'web-search'],
    queryFn: () => settingsApi.getWebSearchConfig(),
  });
  const webSearchConfig = webSearchQuery.data;
  // Server-decided (require_admin): only an admin edits the instance's web-search keys.
  const canEditWebSearch = webSearchConfig?.can_edit === true;

  const integrationStatusQuery = useQuery({
    queryKey: ['settings', 'integration-status'],
    queryFn: () => settingsApi.getIntegrationStatus(),
  });
  const integrationStatus = integrationStatusQuery.data;
  // A failed status load must not render every integration as "Not configured / Connect" (Bug #341).
  const failedStatusQuery = [webSearchQuery, integrationStatusQuery].find((q) => q.isError && !q.data);

  const { data: integrations = mockIntegrations } = useQuery({
    queryKey: ['integrations', pytrendsHealth, webSearchConfig, integrationStatus],
    queryFn: async (): Promise<Integration[]> => mockIntegrations.map(integration => {
      if (integration.type === 'pytrends' && pytrendsHealth) {
        const available = pytrendsHealth.status === 'available';
        return { ...integration, status: available ? 'connected' : 'error', configured: available };
      }
      if (integration.type === 'anthropic' && integrationStatus) {
        const ok = integrationStatus.anthropic === true;
        return { ...integration, status: ok ? 'connected' : 'disconnected', configured: ok };
      }
      if (webSearchConfig) {
        if (integration.type === 'brave') return { ...integration, status: webSearchConfig.brave_api_key_configured ? 'connected' : 'disconnected', configured: webSearchConfig.brave_api_key_configured, source: webSearchConfig.brave_api_key_source ?? null };
        if (integration.type === 'tavily') return { ...integration, status: webSearchConfig.tavily_api_key_configured ? 'connected' : 'disconnected', configured: webSearchConfig.tavily_api_key_configured, source: webSearchConfig.tavily_api_key_source ?? null };
        if (integration.type === 'serpapi') return { ...integration, status: webSearchConfig.serpapi_api_key_configured ? 'connected' : 'disconnected', configured: webSearchConfig.serpapi_api_key_configured, source: webSearchConfig.serpapi_api_key_source ?? null };
      }
      return integration;
    }),
  });

  const createApiKeyMutation = useMutation({
    mutationFn: async (name: string) => {
      await new Promise(r => setTimeout(r, 1000));
      const randomBytes = new Uint8Array(16);
      crypto.getRandomValues(randomBytes);
      const key = Array.from(randomBytes, b => b.toString(36)).join('').substring(0, 15);
      return { name, key: `sk_${key}` };
    },
    onSuccess: () => { queryClient.invalidateQueries({ queryKey: ['api-keys'] }); setShowNewApiKeyModal(false); },
  });

  const revokeApiKeyMutation = useMutation({
    mutationFn: async (id: string) => { await new Promise(r => setTimeout(r, 500)); return id; },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['api-keys'] }),
  });

  const copyToClipboard = (text: string, keyId: string) => {
    navigator.clipboard.writeText(text);
    setCopiedKey(keyId);
    setTimeout(() => setCopiedKey(null), 2000);
  };

  void revokeApiKeyMutation; // used via UI (not yet wired to a button — existing behaviour preserved)
  void showKeyValue; void setShowKeyValue; void copyToClipboard; void copiedKey; void apiKeys;

  if (failedStatusQuery) {
    return (
      <QueryErrorState
        title="Couldn't load integration status"
        error={failedStatusQuery.error}
        onRetry={() => [webSearchQuery, integrationStatusQuery].forEach((q) => q.isError && void q.refetch())}
        retrying={webSearchQuery.isFetching || integrationStatusQuery.isFetching}
      />
    );
  }

  return (
    <>
      <div className="space-y-4">
        {integrations.map(integration => {
          const Icon = getIntegrationIcon(integration.type);
          return (
            <div key={integration.id} className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="flex items-start gap-4">
                  <div className="rounded-lg bg-neutral-100 dark:bg-neutral-800 p-3"><Icon className="h-6 w-6 text-neutral-600 dark:text-neutral-400" /></div>
                  <div>
                    <h2 className="text-lg font-semibold text-neutral-900 dark:text-neutral-100">{integration.name}</h2>
                    <p className="text-sm text-neutral-600 dark:text-neutral-400 mt-1">
                      {integrationSubtitle(integration)}
                    </p>
                  </div>
                </div>
                <div className="flex items-center gap-3">
                  {integration.isMock ? (
                    <span className="inline-flex items-center gap-1.5 rounded-md border border-amber-200 dark:border-amber-700 bg-amber-100 dark:bg-amber-900/20 px-3 py-1 text-sm font-medium text-amber-800 dark:text-amber-300">
                      <AlertCircle className="h-3 w-3" />
                      Coming Soon
                    </span>
                  ) : (
                    <span className={`inline-flex items-center gap-1.5 rounded-md border px-3 py-1 text-sm font-medium ${getIntegrationBadge(integration.status)}`}>
                      {integration.status === 'connected' && <CheckCircle className="h-3 w-3" />}
                      {integration.status === 'error' && <AlertCircle className="h-3 w-3" />}
                      {integration.status.charAt(0).toUpperCase() + integration.status.slice(1)}
                    </span>
                  )}
                  <button
                    onClick={() => setShowConfigureModal(integration)}
                    disabled={integration.isMock}
                    title={integration.isMock ? 'Configuration for this integration is not available yet' : undefined}
                    className="rounded-lg border border-neutral-300 dark:border-neutral-700 bg-white dark:bg-neutral-800 px-4 py-2 text-sm font-medium text-neutral-700 dark:text-neutral-300 hover:bg-neutral-50 dark:hover:bg-neutral-700 disabled:cursor-not-allowed disabled:opacity-50 disabled:hover:bg-white dark:disabled:hover:bg-neutral-800"
                  >
                    {integration.isMock ? 'Coming Soon' : integration.type === 'anthropic' || (WEB_SEARCH_TYPES.includes(integration.type) && !canEditWebSearch) ? 'Details' : integration.configured ? 'Configure' : 'Connect'}
                  </button>
                </div>
              </div>
            </div>
          );
        })}
      </div>

      {showConfigureModal && <ConfigureIntegrationModal integration={showConfigureModal} canEdit={canEditWebSearch} onClose={() => setShowConfigureModal(null)} />}
      {showNewApiKeyModal && <NewApiKeyModal onClose={() => setShowNewApiKeyModal(false)} onSubmit={name => createApiKeyMutation.mutate(name)} isSubmitting={createApiKeyMutation.isPending} />}
    </>
  );
}
