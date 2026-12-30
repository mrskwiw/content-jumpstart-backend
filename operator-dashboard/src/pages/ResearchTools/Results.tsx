import React, { useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { researchApi, clientsApi } from '@/api';
import { ResultCard } from '../../components/research/ResultCard';
import { ResultDetailModal } from '../../components/research/ResultDetailModal';
import { Filter, FileSearch } from 'lucide-react';
import { ResearchResult } from '../../types/domain';
import { humanizeEnum } from '@/utils/researchFormat';
import { QueryErrorState } from '@/components/ui/QueryErrorState';

export default function ResearchResults() {
  const [filters, setFilters] = useState({
    toolType: 'all',
    clientId: 'all',
    dateRange: '30'
  });
  const [selectedResult, setSelectedResult] = useState<ResearchResult | null>(null);

  const { data: results, isLoading, isError: resultsFailed, error: resultsError, refetch: refetchResults, isFetching: resultsFetching } = useQuery({
    queryKey: ['research-results', filters],
    queryFn: () =>
      researchApi.getAllResults({
        toolName: filters.toolType,
        clientId: filters.clientId,
        days: parseInt(filters.dateRange, 10),
      }),
  });

  // Client names for the filter and the rows (results only carry a clientId).
  const { data: clients = [], isError: clientsFailed, refetch: refetchClients } = useQuery({
    queryKey: ['clients'],
    queryFn: () => clientsApi.list(),
  });
  const clientNames = useMemo(
    () => new Map(clients.map((c) => [c.id, c.name] as const)),
    [clients]
  );

  const { data: tools = [] } = useQuery({
    queryKey: ['research-tools'],
    queryFn: () => researchApi.listTools(),
  });

  // The catalog is authoritative; if it fails to load, fall back to the tools seen in the
  // results (plus the current selection) so the filter never disappears.
  const toolOptions = useMemo(() => {
    if (tools.length > 0) {
      return tools.map((t) => ({ name: t.name, label: t.label || humanizeEnum(t.name) }));
    }
    const names = new Set<string>((results?.results ?? []).map((r: ResearchResult) => r.toolName));
    if (filters.toolType !== 'all') names.add(filters.toolType);
    return [...names].map((name) => ({ name, label: humanizeEnum(name) }));
  }, [tools, results, filters.toolType]);

  if (isLoading) {
    return (
      <div className="flex items-center justify-center h-96">
        <div className="animate-spin rounded-full h-12 w-12 border-b-2 border-blue-600"></div>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      {/* Header */}
      <div>
        <h1 className="text-2xl font-bold text-gray-900 dark:text-gray-100">
          Research Results
        </h1>
        <p className="text-sm text-gray-600 dark:text-gray-400 mt-1">
          Browse and manage past research outputs
        </p>
      </div>

      {/* Filter Bar */}
      <div className="bg-white dark:bg-neutral-900 rounded-lg border border-gray-200 dark:border-neutral-700 p-4">
        <div className="flex flex-wrap items-center gap-4">
          <Filter className="h-4 w-4 text-gray-400" />

          <select
            aria-label="Filter by tool"
            value={filters.toolType}
            onChange={(e) => setFilters({ ...filters, toolType: e.target.value })}
            className="min-w-0 max-w-full px-3 py-2 border border-gray-300 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-800 text-gray-900 dark:text-gray-100 focus:ring-2 focus:ring-blue-500"
          >
            <option value="all">All Tools</option>
            {toolOptions.map((t) => (
              <option key={t.name} value={t.name}>
                {t.label}
              </option>
            ))}
          </select>

          <select
            aria-label="Filter by client"
            value={filters.clientId}
            onChange={(e) => setFilters({ ...filters, clientId: e.target.value })}
            className="min-w-0 max-w-full px-3 py-2 border border-gray-300 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-800 text-gray-900 dark:text-gray-100 focus:ring-2 focus:ring-blue-500"
          >
            <option value="all">All Clients</option>
            {clients.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name}
              </option>
            ))}
          </select>

          <select
            aria-label="Date range"
            value={filters.dateRange}
            onChange={(e) => setFilters({ ...filters, dateRange: e.target.value })}
            className="min-w-0 max-w-full px-3 py-2 border border-gray-300 dark:border-neutral-600 rounded-lg bg-white dark:bg-neutral-800 text-gray-900 dark:text-gray-100 focus:ring-2 focus:ring-blue-500"
          >
            <option value="7">Last 7 days</option>
            <option value="30">Last 30 days</option>
            <option value="90">Last 90 days</option>
            <option value="365">Last year</option>
          </select>
        </div>
      </div>

      {clientsFailed && (
        <div role="alert" className="flex items-center justify-between rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-800 dark:border-amber-800 dark:bg-amber-900/20 dark:text-amber-200">
          <span>Client names could not be loaded, so runs show no client.</span>
          <button type="button" onClick={() => refetchClients()} className="font-medium underline">
            Retry
          </button>
        </div>
      )}

      {/* Results Stats */}
      {results && results.results.length > 0 && (
        <div className="bg-white dark:bg-neutral-900 rounded-lg border border-gray-200 dark:border-neutral-700 p-4">
          <div className="text-sm text-gray-600 dark:text-gray-400">
            {results.total} result{results.total !== 1 ? 's' : ''} found
          </div>
        </div>
      )}

      {/* Results List */}
      <div className="space-y-3">
        {resultsFailed && !results ? (
          <QueryErrorState
            title="Couldn't load research results"
            error={resultsError}
            onRetry={() => void refetchResults()}
            retrying={resultsFetching}
          />
        ) : results && results.results.length > 0 ? (
          results.results.map((result: ResearchResult) => (
            <ResultCard
              key={result.id}
              result={result}
              clientName={clientNames.get(result.clientId)}
              onView={() => setSelectedResult(result)}
            />
          ))
        ) : (
          <div className="text-center py-16 bg-white dark:bg-neutral-900 rounded-lg border border-gray-200 dark:border-neutral-700">
            <FileSearch className="h-12 w-12 text-gray-400 mx-auto mb-3" />
            <p className="text-gray-500 dark:text-gray-400 mb-1">
              No research results found
            </p>
            <p className="text-sm text-gray-400 dark:text-gray-500">
              Run research tools from the Library to see results here
            </p>
          </div>
        )}
      </div>

      {/* Result Detail Modal */}
      {selectedResult && (
        <ResultDetailModal
          result={selectedResult}
          onClose={() => setSelectedResult(null)}
        />
      )}
    </div>
  );
}
