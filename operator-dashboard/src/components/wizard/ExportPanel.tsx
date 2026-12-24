import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { generatorApi } from '@/api/generator';
import { researchApi } from '@/api/research';
import { deliverablesApi } from '@/api/deliverables';
import { getHttpStatus } from '@/api/errors';
import { getApiErrorMessage } from '@/utils/apiError';
import { downloadErrorMessage, downloadHint } from '@/utils/deliverableDownload';
import type { Deliverable, ExportInput, ExportTarget } from '@/types/domain';
import { Download, Loader2, CheckCircle, FlaskConical, FileOutput, Info } from 'lucide-react';

interface Props {
  projectId: string;
  clientId: string;
  onExported?: () => void;
}

/**
 * Builds the user-facing export failure message. Server-side (5xx) and non-HTTP
 * failures use fixed copy so a raw exception string never reaches the UI; 4xx
 * responses carry authored, user-actionable text. Export costs no credits.
 */
function exportErrorMessage(error: unknown): string {
  const status = getHttpStatus(error);
  if (status !== undefined && status >= 400 && status < 500) {
    return `Export failed: ${getApiErrorMessage(error, 'The request was rejected.')}`;
  }
  if (status === undefined && (error as { code?: string } | null)?.code === 'ERR_NETWORK') {
    return 'Export failed: network error. Check your connection and try again.';
  }
  if (status === undefined) {
    return 'Export failed: the response from the server could not be read. Please try again.';
  }
  return 'Export failed: the server hit an error building your file. Please try again.';
}

/** Last path segment of a deliverable's storage path, used as its display filename. */
function deliverableFilename(d: Deliverable): string {
  return (d.path || '').split(/[\\/]/).pop() || `deliverable.${d.format}`;
}

export function ExportPanel({ projectId, clientId, onExported }: Props) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const [format, setFormat] = useState<'txt' | 'md' | 'docx'>('docx');
  // Auto-set export target based on format (no UI selection needed)
  const [includeAuditLog, setIncludeAuditLog] = useState(false);
  // null = the user hasn't touched the checkbox: it then follows whether any research
  // exists (issue-061), so it is never pre-checked for a project with none.
  const [researchChoice, setResearchChoice] = useState<boolean | null>(null);

  // Fetch research results for preview
  // IMPORTANT: Query by projectId to match what will be included in export
  const { data: researchResults } = useQuery({
    queryKey: ['research-results', projectId],
    queryFn: () => researchApi.getProjectResearchResults(projectId),
    enabled: !!projectId,
  });

  // Check if the client has any deliverables to enable the "View Deliverables" CTA
  const { data: clientDeliverables = [] } = useQuery({
    queryKey: ['deliverables', 'list', clientId],
    queryFn: () => deliverablesApi.list({ clientId }),
    enabled: !!clientId,
    staleTime: 30 * 1000,
  });
  const hasDeliverables = clientDeliverables.length > 0;

  const completedResearch = researchResults?.results?.filter(r => r.status === 'completed') || [];
  const includeResearch = researchChoice ?? completedResearch.length > 0;
  // REMOVED: totalInvestment calculation (credit-only system)

  const exportMut = useMutation({
    mutationFn: (input: ExportInput) => generatorApi.exportPackage(input),
    onSuccess: () => {
      setDownloadError(null);
      // Same key `hasDeliverables` reads, so View Deliverables enables right away.
      void queryClient.invalidateQueries({ queryKey: ['deliverables', 'list', clientId] });
      onExported?.();
    },
  });

  /** Fetches the exported file and triggers a browser download. */
  const handleDownload = async (d: Deliverable) => {
    setDownloadError(null);
    try {
      const { blob, filename } = await deliverablesApi.download(d.id, downloadHint(d.format, d.path));
      const url = window.URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = filename;
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      window.URL.revokeObjectURL(url);
    } catch (error) {
      setDownloadError(
        downloadErrorMessage(error, 'Download failed. Use View Deliverables to try again.')
      );
    }
  };

  const handleExport = () => {
    // Auto-set export target based on format
    const exportTarget: ExportTarget = format === 'md' ? 'markdown' : format;

    exportMut.mutate({
      projectId,
      clientId,
      format,
      target: exportTarget,
      includeAuditLog,
      includeResearch,
    });
  };

  return (
    <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6 shadow-sm space-y-4">
      {/* Header */}
      <div className="flex items-start justify-between gap-4">
        <div>
          <h2 className="text-sm font-semibold text-neutral-900 dark:text-neutral-100">Export Package</h2>
          <p className="text-xs text-neutral-600 dark:text-neutral-400">Select file format for your content package.</p>
        </div>
        <button
          onClick={() => navigate('/dashboard/deliverables')}
          disabled={!hasDeliverables}
          title={!hasDeliverables ? 'Generate a deliverable first' : 'View your deliverables'}
          className="inline-flex flex-shrink-0 items-center gap-1.5 rounded-md border px-3 py-1.5 text-xs font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-50 border-blue-600 text-blue-600 dark:text-blue-400 hover:bg-blue-50 dark:hover:bg-blue-900/20 disabled:border-neutral-300 disabled:text-neutral-400 dark:disabled:border-neutral-600 dark:disabled:text-neutral-500"
        >
          <FileOutput className="h-3.5 w-3.5" />
          View Deliverables
        </button>
      </div>

      {/* File Format & Options */}
      <div className="flex items-center justify-between gap-3 pt-2 border-t border-neutral-200 dark:border-neutral-700">
        <div className="flex items-center gap-3">
          <div className="flex items-center gap-2">
            <label className="text-sm font-medium text-neutral-700 dark:text-neutral-300">File Format:</label>
            <select
              className="rounded-md border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 px-3 py-2 text-sm text-neutral-800 dark:text-neutral-200"
              value={format}
              onChange={(e) => setFormat(e.target.value as 'txt' | 'md' | 'docx')}
            >
              <option value="docx">DOCX</option>
              <option value="md">Markdown</option>
              <option value="txt">TXT</option>
            </select>
          </div>
          <label className="inline-flex items-center gap-2 text-sm text-neutral-700 dark:text-neutral-300 cursor-pointer">
            <input
              type="checkbox"
              checked={includeAuditLog}
              onChange={(e) => setIncludeAuditLog(e.target.checked)}
              className="h-4 w-4 rounded border-neutral-300 dark:border-neutral-600 text-blue-600 focus:ring-blue-500 dark:focus:ring-blue-400"
            />
            Include audit log
          </label>
          <label className="inline-flex items-center gap-2 rounded-md border-2 border-amber-300 dark:border-amber-800 bg-amber-50 dark:bg-amber-900/20 px-3 py-2 text-sm font-medium text-amber-900 dark:text-amber-100 hover:bg-amber-100 dark:hover:bg-amber-900/30 transition-colors cursor-pointer">
            <input
              type="checkbox"
              checked={includeResearch}
              onChange={(e) => setResearchChoice(e.target.checked)}
              className="h-4 w-4 rounded border-amber-400 dark:border-amber-700 text-amber-600 focus:ring-amber-500 dark:focus:ring-amber-400"
            />
            <FlaskConical className="h-4 w-4" />
            Include research results
            {completedResearch.length > 0 && (
              <span className="ml-1 rounded-full bg-amber-200 dark:bg-amber-900/40 px-2 py-0.5 text-xs font-semibold text-amber-900 dark:text-amber-200">
                {completedResearch.length}
              </span>
            )}
          </label>
        </div>
        <button
          disabled={exportMut.isPending}
          onClick={handleExport}
          className="inline-flex items-center gap-2 rounded-md bg-indigo-600 px-4 py-2 text-sm font-semibold text-white shadow-sm hover:bg-indigo-700 dark:hover:bg-indigo-800 disabled:opacity-50 transition-colors"
        >
          {exportMut.isPending ? <Loader2 className="h-4 w-4 animate-spin" /> : <Download className="h-4 w-4" />}
          {exportMut.isPending ? 'Exporting...' : 'Export'}
        </button>
      </div>

      {/* Research Preview */}
      {includeResearch && completedResearch.length > 0 && (
        <div className="mt-4 rounded-lg border border-amber-200 dark:border-amber-800 bg-amber-50 dark:bg-amber-900/20 p-4">
          <div className="flex items-start gap-3">
            <Info className="h-5 w-5 text-amber-600 flex-shrink-0 mt-0.5" />
            <div className="flex-1">
              <h3 className="text-sm font-semibold text-amber-900 dark:text-amber-100 mb-2">
                Research Results to Include
              </h3>
              <div className="flex items-center gap-4 mb-3 text-sm text-amber-800 dark:text-amber-200">
                <span className="flex items-center gap-1.5">
                  <FlaskConical className="h-4 w-4" />
                  <strong>{completedResearch.length}</strong> {completedResearch.length === 1 ? 'tool' : 'tools'}
                </span>
                {/* REMOVED: Dollar investment display (credit-only system) */}
              </div>
              <div className="flex flex-wrap gap-2">
                {completedResearch.map((result) => (
                  <span
                    key={result.id}
                    className="inline-flex items-center gap-1 rounded-md bg-white dark:bg-neutral-900 px-2.5 py-1 text-xs font-medium text-amber-900 dark:text-amber-100 border border-amber-300 dark:border-amber-700"
                  >
                    {result.toolLabel}
                    {/* REMOVED: Tool price display (credit-only system) */}
                  </span>
                ))}
              </div>
              <p className="mt-3 text-xs text-amber-700 dark:text-amber-300">
                Research findings will be formatted and appended to your deliverable with detailed insights and recommendations.
              </p>
            </div>
          </div>
        </div>
      )}

      {researchResults && completedResearch.length === 0 && (
        <div className="mt-4 rounded-lg border border-neutral-200 dark:border-neutral-700 bg-neutral-50 dark:bg-neutral-800 p-4">
          <div className="flex items-start gap-3">
            <Info className="h-5 w-5 text-neutral-500 dark:text-neutral-400 flex-shrink-0 mt-0.5" />
            <div>
              <p className="text-sm text-neutral-600 dark:text-neutral-400">
                No research results available for this client. Research tools can be run from the Wizard.
              </p>
            </div>
          </div>
        </div>
      )}

      {exportMut.isSuccess && exportMut.data && (
        <div role="status" className="mt-3 flex items-center gap-2 rounded-md bg-green-50 dark:bg-green-900/20 px-3 py-2 text-sm text-green-700 dark:text-green-300">
          <CheckCircle className="h-4 w-4" />
          <span>Exported: {deliverableFilename(exportMut.data)}</span>
          <button
            type="button"
            onClick={() => void handleDownload(exportMut.data)}
            className="ml-2 inline-flex items-center gap-1 font-medium underline"
          >
            <Download className="h-3.5 w-3.5" />
            Download
          </button>
        </div>
      )}
      {exportMut.isError && (
        <div role="alert" className="mt-3 rounded-md bg-rose-50 dark:bg-rose-900/20 px-3 py-2 text-sm text-rose-700 dark:text-rose-300">
          {exportErrorMessage(exportMut.error)}
        </div>
      )}
      {downloadError && (
        <div role="alert" className="mt-3 rounded-md bg-rose-50 dark:bg-rose-900/20 px-3 py-2 text-sm text-rose-700 dark:text-rose-300">
          {downloadError}
        </div>
      )}
    </div>
  );
}
