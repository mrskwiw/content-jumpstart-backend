import { humanizeEnum } from '@/utils/researchFormat';
import React, { useState, useMemo } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { researchApi, ResearchTool, clientsApi } from "@/api";
import type { Client } from '@/types/domain';
import { deliverablesApi } from '@/api/deliverables';
import { getDisabledToolIds } from '@/config/featureRegistry';
import { toast } from 'sonner';
import { ToolCard } from '../../components/research/ToolCard';
import { Search, Filter, AlertCircle, Link2, Info, Loader2, FileOutput } from 'lucide-react';
import { ToolRunStatusList, type ToolStatusItem } from '@/components/wizard/ToolRunStatusList';
import { runResearchBatch, type BatchToolFailure } from '@/utils/researchBatch';
import { runnableSelection } from '@/utils/researchSelection';

// Tool prerequisites mapping (from backend research_prerequisites.py)
const TOOL_PREREQUISITES: Record<string, { required: string[]; recommended: string[] }> = {
  // Tier 1 - Foundation (no prerequisites)
  voice_analysis: { required: [], recommended: [] },
  brand_archetype: { required: [], recommended: [] },
  seo_keyword_research: { required: [], recommended: [] },
  audience_research: { required: [], recommended: [] },
  determine_competitors: { required: [], recommended: [] },
  competitive_analysis: { required: ['determine_competitors'], recommended: [] },

  // Tier 2 - Analysis
  business_report: { required: [], recommended: ['determine_competitors'] },
  content_gap_analysis: { required: ['competitive_analysis'], recommended: ['seo_keyword_research'] },
  market_trends_research: { required: [], recommended: ['seo_keyword_research'] },
  icp_workshop: { required: [], recommended: ['audience_research'] },
  content_audit: { required: [], recommended: [] },

  // Tier 3 - Strategy
  platform_strategy: { required: ['audience_research'], recommended: ['content_gap_analysis', 'market_trends_research'] },
  story_mining: { required: [], recommended: ['voice_analysis', 'brand_archetype'] },

  // Tier 4 - Execution
  content_calendar: { required: ['seo_keyword_research', 'platform_strategy'], recommended: ['content_gap_analysis', 'market_trends_research'] },
};

// Tool name label mapping
const TOOL_LABELS: Record<string, string> = {
  voice_analysis: 'Voice Analysis',
  brand_archetype: 'Brand Archetype',
  seo_keyword_research: 'SEO Keywords',
  audience_research: 'Audience Research',
  determine_competitors: 'Determine Competitors',
  competitive_analysis: 'Competitive Analysis',
  content_gap_analysis: 'Content Gap',
  market_trends_research: 'Market Trends',
  business_report: 'Business Report',
  icp_workshop: 'ICP Workshop',
  content_audit: 'Content Audit',
  platform_strategy: 'Platform Strategy',
  story_mining: 'Story Mining',
  content_calendar: 'Content Calendar',
};

export default function ResearchToolsLibrary() {
  // Raw selection; read it through `selectedTools` below, which drops unavailable tools.
  const [rawSelectedTools, setSelectedTools] = useState<string[]>([]);
  const [categoryFilter, setCategoryFilter] = useState<string>('all');
  const [searchQuery, setSearchQuery] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [selectedClientId, setSelectedClientId] = useState<string | null>(null);
  const [exportFormat, setExportFormat] = useState<'md' | 'docx' | 'pdf'>('docx');
  const [executionStatus, setExecutionStatus] = useState<Record<string, string>>({});
  // Per-tool failure reasons and the tools of the last run — kept after the run ends so
  // a partial batch's reasons stay visible instead of vanishing with a toast (F3).
  const [executionErrors, setExecutionErrors] = useState<Record<string, string>>({});
  const [lastRunTools, setLastRunTools] = useState<string[]>([]);
  const [notice, setNotice] = useState<string | null>(null);
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  // Fetch available tools
  const { data: tools = [], isLoading: toolsLoading, isError: toolsError } = useQuery({
    queryKey: ['research-tools'],
    queryFn: () => researchApi.listTools()
  });

  // One name per tool: the catalog's label wins; the static map only covers a catalog
  // that hasn't loaded (and tools it doesn't list).
  const toolLabels = useMemo<Record<string, string>>(
    () => ({ ...TOOL_LABELS, ...Object.fromEntries(tools.map((t: ResearchTool) => [t.name, t.label])) }),
    [tools]
  );

  // Apply registry disabled status — overrides backend status so UI stays in sync with registry
  const disabledToolIds = useMemo(() => getDisabledToolIds(), []);
  const effectiveTools = useMemo<ResearchTool[]>(
    () => tools.map((t: ResearchTool) =>
      disabledToolIds.has(t.name) ? { ...t, status: 'coming_soon' as const } : t
    ),
    [tools, disabledToolIds]
  );

  // The selection every read uses (display, pricing, the batch): unavailable tools drop
  // out. Derived rather than pruned in an effect, so it can never go stale.
  const selectedTools = useMemo(
    () => runnableSelection(rawSelectedTools, effectiveTools),
    [rawSelectedTools, effectiveTools]
  );

  // Fetch clients for client selector
  const { data: clients = [] } = useQuery<Client[]>({
    queryKey: ['clients'],
    queryFn: () => clientsApi.list(),
  });

  // Fetch client prerequisite status when client is selected
  const { data: clientPrerequisites } = useQuery({
    queryKey: ['client-prerequisites', selectedClientId],
    queryFn: () => selectedClientId ? researchApi.getClientPrerequisites(selectedClientId) : null,
    enabled: selectedClientId !== null,
  });

  // Fetch run history for the selected client to show completion indicators on cards
  const { data: clientHistory } = useQuery({
    queryKey: ['research-history', selectedClientId],
    queryFn: () => selectedClientId ? researchApi.getClientHistory(selectedClientId) : null,
    enabled: selectedClientId !== null,
    staleTime: 60 * 1000,
  });

  // Fetch deliverable count filtered by selected client to enable/disable the CTA.
  // Re-runs when selectedClientId changes so the button reflects the current client.
  const { data: deliverablesList = [] } = useQuery({
    queryKey: ['deliverables', 'list', selectedClientId],
    queryFn: () => deliverablesApi.list(selectedClientId ? { clientId: selectedClientId } : {}),
    staleTime: 30 * 1000,
  });
  const hasDeliverables = deliverablesList.length > 0;

  // Build per-tool execution status map: tool_name → { executed, executionCount, lastRun }
  const toolExecutionStatus = useMemo(() => {
    if (!clientHistory?.results) return {} as Record<string, { executed: boolean; executionCount: number; lastRun?: string }>;
    const map: Record<string, { executed: boolean; executionCount: number; lastRun?: string }> = {};
    clientHistory.results.forEach((result) => {
      const entry = map[result.toolName];
      if (!entry) {
        map[result.toolName] = { executed: true, executionCount: 1, lastRun: result.createdAt };
      } else {
        entry.executionCount += 1;
        // Keep the most recent run date
        if (!entry.lastRun || result.createdAt > entry.lastRun) {
          entry.lastRun = result.createdAt;
        }
      }
    });
    return map;
  }, [clientHistory]);

  // Real-time pricing preview with bundle detection
  const { data: pricing } = useQuery({
    queryKey: ['pricing-preview', selectedTools],
    queryFn: () => researchApi.getPricingPreview(selectedTools),
    enabled: selectedTools.length > 0
  });

  // Build completed tools set from client prerequisites
  const completedToolsForClient = clientPrerequisites?.completedTools || [];

  // Mutation: Generate research report
  const generateReportMutation = useMutation({
    mutationFn: async () => {
      if (!selectedClientId) throw new Error('No client selected');
      if (selectedTools.length === 0) throw new Error('No tools selected');

      // Step 1: Get research project ID
      const { projectId } = await researchApi.getResearchProject(selectedClientId);

      // Step 2: Ask the backend for the topologically-correct execution order.
      // Falls back to a local TOOL_PREREQUISITES sort when the endpoint is
      // unavailable (transient error, schema mismatch, etc.) so a network blip
      // never aborts the run before any tool has executed — matching the wizard's
      // behaviour at ResearchPanel.tsx:442-453.
      let orderedTools: string[];
      try {
        const { executionOrder } = await researchApi.getExecutionOrder(selectedTools, {
          clientId: selectedClientId,
        });
        orderedTools = executionOrder;
      } catch (orderErr) {
        console.error('execution-order endpoint unavailable, falling back to local topo sort', orderErr);
        // Local fallback: Kahn's algorithm over TOOL_PREREQUISITES required edges,
        // restricted to the selected set so unselected deps are never injected.
        const selected = new Set(selectedTools);
        const inDegree: Record<string, number> = {};
        const dependents: Record<string, string[]> = {};
        for (const tool of selectedTools) {
          inDegree[tool] = 0;
          dependents[tool] = [];
        }
        for (const tool of selectedTools) {
          for (const dep of (TOOL_PREREQUISITES[tool]?.required ?? [])) {
            if (selected.has(dep)) {
              inDegree[tool] = (inDegree[tool] ?? 0) + 1;
              dependents[dep].push(tool);
            }
          }
        }
        const queue = selectedTools.filter(t => inDegree[t] === 0);
        orderedTools = [];
        while (queue.length > 0) {
          const t = queue.shift()!;
          orderedTools.push(t);
          for (const dep of dependents[t]) {
            if (--inDegree[dep] === 0) queue.push(dep);
          }
        }
        // If a cycle exists (shouldn't happen with valid prereq data) fall back to original order
        if (orderedTools.length !== selectedTools.length) orderedTools = [...selectedTools];
      }
      setExecutionStatus({});
      setExecutionErrors({});
      setNotice(null);
      setLastRunTools(orderedTools);
      // GAP-RESEARCH-01: one failed tool no longer aborts the batch, and each failure
      // keeps the backend's reason. Every tool is attempted — the backend, not this
      // page, decides whether a dependent's prerequisites are satisfied.
      const clientId = selectedClientId;
      const outcome = await runResearchBatch(
        orderedTools,
        (tool) =>
          researchApi.run({ projectId, clientId, tool, params: {}, forceRefresh: true }),
        (tool, status, toolError) => {
          setExecutionStatus(prev => ({ ...prev, [tool]: status }));
          if (toolError) setExecutionErrors(prev => ({ ...prev, [tool]: toolError }));
        }
      );
      if (outcome.succeeded.length === 0) {
        throw new Error(
          'None of the selected research tools completed, so no report was generated. ' +
            'See Tool Execution Status below for each reason.'
        );
      }

      // Step 3: Create deliverable record in DB (matches wizard flow) — from the tools
      // that actually completed, not the full selection.
      const { deliverableId, fileName } = await researchApi.generateResearchReport({
        clientId: selectedClientId,
        tools: outcome.succeeded,
        format: exportFormat,
      });

      // Step 4: Download via blob fetch (matches wizard flow — surfaces errors as
      // JS exceptions rather than silently saving a JSON error file)
      const { blob, filename: resolvedFilename } = await deliverablesApi.download(
        deliverableId,
        exportFormat
      );
      const blobUrl = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = blobUrl;
      link.download = resolvedFilename || fileName;
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      URL.revokeObjectURL(blobUrl);

      return {
        deliverableId,
        fileName: resolvedFilename || fileName,
        ranCount: orderedTools.length,
        failed: outcome.failed,
      };
    },
    onSuccess: ({ ranCount, failed, fileName }: { ranCount: number; failed: BatchToolFailure[]; fileName: string }) => {
      setError(null);
      const done = ranCount - failed.length;
      // The new report makes "View Deliverables" available without a page reload.
      queryClient.invalidateQueries({ queryKey: ['deliverables'] });
      const finished = `${done} of ${ranCount} research tool${ranCount !== 1 ? 's' : ''} finished`;
      if (failed.length === 0) {
        toast.success(
          `${finished}. Your report (${fileName}) was downloaded; find it under Deliverables.`
        );
      } else {
        toast.warning(
          `${finished}. A partial report (${fileName}) was downloaded; ${failed.length} could not run.`
        );
      }
      if (failed.length === 0) {
        setSelectedTools([]);
        setExecutionStatus({});
        setExecutionErrors({});
        setLastRunTools([]);
        setNotice(null);
        return;
      }
      // Partial batch: keep the per-tool status visible, and leave only the tools that
      // didn't complete selected so they can be retried in one click.
      setSelectedTools(failed.map((f) => f.tool));
      setNotice(
        `Report generated from ${ranCount - failed.length} of ${ranCount} tools. ` +
          `${failed.length} could not run — the reasons are listed under Tool Execution ` +
          'Status. They are still selected so you can retry them.'
      );
    },
    onError: (err) => {
      setError(err instanceof Error ? err.message : 'Failed to generate report');
    },
  });

  // Filter tools by category and search
  const filteredTools = effectiveTools.filter((tool: ResearchTool) => {
    const matchesCategory = categoryFilter === 'all' || tool.category === categoryFilter;
    const matchesSearch = !searchQuery ||
      tool.label.toLowerCase().includes(searchQuery.toLowerCase()) ||
      (tool.description || '').toLowerCase().includes(searchQuery.toLowerCase());
    return matchesCategory && matchesSearch;
  });

  // Get unique categories
  const categories: string[] = ['all', ...new Set(effectiveTools.map((t: ResearchTool) => t.category).filter((c): c is string => Boolean(c)))];

  const handleToggleTool = (toolId: string) => {
    if (disabledToolIds.has(toolId)) return;
    setSelectedTools(prev =>
      prev.includes(toolId)
        ? prev.filter(id => id !== toolId)
        : [...prev, toolId]
    );
  };

  const handleClearSelection = () => {
    setSelectedTools([]);
  };

  const handleGenerateReport = () => {
    if (!selectedClientId) {
      setError('Please select a client');
      return;
    }
    if (selectedTools.length === 0) {
      setError('Please select at least one research tool');
      return;
    }
    setError(null);
    generateReportMutation.mutate();
  };

  if (toolsError) {
    return (
      <div className="flex items-center justify-center h-96 text-red-500">
        <AlertCircle className="h-5 w-5 mr-2" />
        <span>Failed to load research tools. Please refresh the page.</span>
      </div>
    );
  }

  if (toolsLoading) {
    return (
      <div className="flex items-center justify-center h-96">
        <div className="animate-spin rounded-full h-12 w-12 border-b-2 border-blue-600"></div>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex justify-between items-center">
        <div>
          <h1 className="text-2xl font-bold text-gray-900 dark:text-gray-100">
            Research Tools Library
          </h1>
          <p className="text-sm text-gray-600 dark:text-gray-400 mt-1">
            Generate comprehensive research reports tailored to your client
          </p>
        </div>
        <button
          onClick={() => navigate('/dashboard/deliverables')}
          disabled={!hasDeliverables}
          title={!hasDeliverables ? 'Generate a deliverable first' : 'View your deliverables'}
          className="flex items-center gap-2 px-4 py-2 text-sm font-medium rounded-lg transition-colors disabled:opacity-50 disabled:cursor-not-allowed border border-gray-300 dark:border-neutral-600 text-gray-700 dark:text-gray-300 hover:bg-gray-100 dark:hover:bg-neutral-800 enabled:border-blue-600 enabled:text-blue-600 enabled:dark:text-blue-400 enabled:hover:bg-blue-50 enabled:dark:hover:bg-blue-950"
        >
          <FileOutput className="h-4 w-4" />
          View Deliverables
        </button>
      </div>

      {/* Client & Format Selector */}
      <div className="bg-white dark:bg-neutral-900 rounded-lg border border-gray-200 dark:border-neutral-700 p-4">
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {/* Client Selector */}
          <div>
            <label htmlFor="library-client" className="block text-sm font-medium text-gray-900 dark:text-gray-100 mb-2">
              Select Client for Research Report
            </label>
            <select
              id="library-client"
              value={selectedClientId || ''}
              onChange={(e) => setSelectedClientId(e.target.value || null)}
              className="w-full px-4 py-2 border border-gray-300 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-800 text-gray-900 dark:text-gray-100 focus:ring-2 focus:ring-blue-500 focus:border-transparent"
            >
              <option value="">Choose a client...</option>
              {clients.map((client: Client) => (
                <option key={client.id} value={client.id}>
                  {client.name}
                </option>
              ))}
            </select>
            {selectedClientId && completedToolsForClient.length > 0 && (
              <p className="text-sm text-gray-600 dark:text-gray-400 mt-2">
                {completedToolsForClient.length} research tool{completedToolsForClient.length !== 1 ? 's' : ''} previously completed for this client
              </p>
            )}
          </div>

          {/* Format Selector */}
          <div>
            <label htmlFor="library-export-format" className="block text-sm font-medium text-gray-900 dark:text-gray-100 mb-2">
              Export Format
            </label>
            <select
              id="library-export-format"
              value={exportFormat}
              onChange={(e) => setExportFormat(e.target.value as 'md' | 'docx' | 'pdf')}
              className="w-full px-4 py-2 border border-gray-300 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-800 text-gray-900 dark:text-gray-100 focus:ring-2 focus:ring-blue-500 focus:border-transparent"
            >
              <option value="md">Markdown (.md)</option>
              <option value="docx">Word Document (.docx)</option>
              <option value="pdf">PDF Document (.pdf)</option>
            </select>
          </div>
        </div>
      </div>

      {/* Search and Filters */}
      <div className="bg-white dark:bg-neutral-900 rounded-lg border border-gray-200 dark:border-neutral-700 p-4">
        <div className="flex gap-4">
          {/* Search */}
          <div className="flex-1 relative">
            <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-gray-400" />
            <input
              type="text"
              placeholder="Search tools..."
              aria-label="Search research tools"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              className="w-full pl-10 pr-4 py-2 border border-gray-300 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-800 text-gray-900 dark:text-gray-100 focus:ring-2 focus:ring-blue-500 focus:border-transparent"
            />
          </div>

          {/* Category Filter */}
          <div className="flex items-center gap-2">
            <Filter className="h-4 w-4 flex-shrink-0 text-gray-400" />
            <div className="flex flex-wrap gap-2">
              {categories.map((category: string) => (
                <button
                  key={category}
                  onClick={() => setCategoryFilter(category)}
                  className={`px-4 py-2 rounded-lg text-sm font-medium transition-colors ${
                    categoryFilter === category
                      ? 'bg-blue-600 text-white'
                      : 'bg-gray-100 dark:bg-neutral-800 text-gray-700 dark:text-gray-300 hover:bg-gray-200 dark:hover:bg-neutral-700'
                  }`}
                >
                  {humanizeEnum(category)}
                </button>
              ))}
            </div>
          </div>
        </div>
      </div>

      {/* Prerequisite Legend */}
      <div className="bg-blue-50 dark:bg-blue-900/20 border border-blue-200 dark:border-blue-800 rounded-lg p-4">
        <div className="flex items-start gap-3">
          <Info className="h-5 w-5 text-blue-600 dark:text-blue-400 flex-shrink-0 mt-0.5" />
          <div className="flex-1">
            <h2 className="text-sm font-semibold text-blue-900 dark:text-blue-100 mb-2">
              Tool Prerequisites Guide
            </h2>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-sm">
              <div className="flex items-start gap-2">
                <Link2 className="h-4 w-4 text-red-600 dark:text-red-400 flex-shrink-0 mt-0.5" />
                <div>
                  <span className="inline-flex items-center rounded-full bg-red-100 dark:bg-red-900/30 px-2 py-0.5 text-xs font-medium text-red-700 dark:text-red-400 mr-2">
                    Required
                  </span>
                  <span className="text-blue-900 dark:text-blue-100">Tools that must be completed first</span>
                </div>
              </div>
              <div className="flex items-start gap-2">
                <Link2 className="h-4 w-4 text-amber-600 dark:text-amber-400 flex-shrink-0 mt-0.5" />
                <div>
                  <span className="inline-flex items-center rounded-full bg-amber-100 dark:bg-amber-900/30 px-2 py-0.5 text-xs font-medium text-amber-700 dark:text-amber-400 mr-2">
                    Recommended
                  </span>
                  <span className="text-blue-900 dark:text-blue-100">Enhances results of this tool</span>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>

      {/* Error Alert */}
      {error && (
        <div className="rounded-lg bg-red-50 dark:bg-red-900/20 border border-red-200 dark:border-red-800 p-4">
          <div className="flex items-start gap-3">
            <AlertCircle className="h-5 w-5 text-red-600 dark:text-red-400 flex-shrink-0 mt-0.5" />
            <div>
              <h2 className="text-sm font-medium text-red-900 dark:text-red-100">Error</h2>
              <p className="text-sm text-red-700 dark:text-red-300 mt-1">{error}</p>
            </div>
            <button
              onClick={() => setError(null)}
              className="ml-auto text-red-600 dark:text-red-400 hover:text-red-800 dark:hover:text-red-200"
            >
              ×
            </button>
          </div>
        </div>
      )}

      {/* Partial-batch notice */}
      {notice && (
        <div
          role="status"
          className="rounded-lg bg-amber-50 dark:bg-amber-900/20 border border-amber-200 dark:border-amber-800 p-4"
        >
          <div className="flex items-start gap-3">
            <AlertCircle className="h-5 w-5 text-amber-600 dark:text-amber-400 flex-shrink-0 mt-0.5" />
            <p className="text-sm text-amber-800 dark:text-amber-200">{notice}</p>
            <button
              onClick={() => setNotice(null)}
              aria-label="Dismiss notice"
              className="ml-auto text-amber-600 dark:text-amber-400 hover:text-amber-800 dark:hover:text-amber-200"
            >
              ×
            </button>
          </div>
        </div>
      )}

      {/* Execution Status — rendered from the last run, not the live selection, so it
          survives the selection being reset after a partial batch. */}
      {lastRunTools.length > 0 && (
        <div className="rounded-lg bg-blue-50 dark:bg-blue-900/20 border border-blue-200 dark:border-blue-800 p-4">
          <h2 className="text-sm font-semibold text-blue-900 dark:text-blue-100 mb-3">
            Tool Execution Status
          </h2>
          <ToolRunStatusList
            items={lastRunTools.map((tool): ToolStatusItem => ({
              name: tool,
              label: toolLabels[tool] || tool,
              status: (executionStatus[tool] ?? 'pending') as ToolStatusItem['status'],
              error: executionErrors[tool],
            }))}
          />
        </div>
      )}

      {/* Tools Grid */}
      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
        {filteredTools.map((tool: ResearchTool) => (
          <ToolCard
            key={tool.name}
            tool={tool}
            isSelected={selectedTools.includes(tool.name)}
            onToggle={() => handleToggleTool(tool.name)}
            prerequisites={TOOL_PREREQUISITES[tool.name] || { required: [], recommended: [] }}
            completedTools={completedToolsForClient}
            executionStatus={toolExecutionStatus[tool.name]}
            toolLabels={toolLabels}
          />
        ))}
      </div>

      {/* Action Bar */}
      {selectedTools.length > 0 && (
        <div className="fixed bottom-0 left-0 right-0 bg-white dark:bg-neutral-900 border-t border-gray-200 dark:border-neutral-700 p-4 shadow-lg">
          <div className="max-w-7xl mx-auto flex items-center justify-between">
            <div className="text-sm text-gray-600 dark:text-gray-400">
              {selectedTools.length} tool{selectedTools.length !== 1 ? 's' : ''} selected
              {pricing && (
                <span className="ml-2 font-medium text-gray-900 dark:text-gray-100">
                  • {pricing.finalCost} credits
                </span>
              )}
            </div>
            <div className="flex gap-3">
              <button
                onClick={handleClearSelection}
                disabled={generateReportMutation.isPending}
                className="px-4 py-2 text-sm font-medium text-gray-700 dark:text-gray-300 hover:bg-gray-100 dark:hover:bg-neutral-800 rounded-lg transition-colors disabled:opacity-50"
              >
                Clear Selection
              </button>
              <button
                onClick={handleGenerateReport}
                disabled={!selectedClientId || generateReportMutation.isPending}
                className="px-6 py-2 text-sm font-medium text-white bg-blue-600 hover:bg-blue-700 rounded-lg transition-colors disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-2"
              >
                {generateReportMutation.isPending && (
                  <Loader2 className="h-4 w-4 animate-spin" />
                )}
                Generate Report
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
