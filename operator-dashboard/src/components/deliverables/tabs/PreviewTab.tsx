import type { DeliverableDetails } from '@/types/domain';
import { FileText, AlertCircle, Download } from 'lucide-react';
import { useDeliverableDownload } from '@/hooks/useDeliverableDownload';
// Use PrismLight (tree-shaken build) with only markdown registered
// Reduces bundle by ~500KB vs full Prism import (was loading 185 languages)
import { PrismLight as SyntaxHighlighter } from 'react-syntax-highlighter';
import markdown from 'react-syntax-highlighter/dist/esm/languages/prism/markdown';
import { vscDarkPlus } from 'react-syntax-highlighter/dist/esm/styles/prism';

SyntaxHighlighter.registerLanguage('markdown', markdown);

interface Props {
  deliverable: DeliverableDetails;
}

// Markdown preview with syntax highlighting
function MarkdownPreview({ content }: { content: string }) {
  return (
    <SyntaxHighlighter
      language="markdown"
      style={vscDarkPlus}
      customStyle={{
        margin: 0,
        borderRadius: 0,
        fontSize: '13px',
        lineHeight: '1.5',
      }}
      showLineNumbers
      wrapLongLines
    >
      {content}
    </SyntaxHighlighter>
  );
}

/** Binary formats the server cannot turn into text; they are downloaded to be read. */
const DOWNLOAD_ONLY_FORMATS = ['docx', 'pdf'];

export function PreviewTab({ deliverable }: Props) {
  const { download, downloadingId } = useDeliverableDownload();

  if (DOWNLOAD_ONLY_FORMATS.includes(deliverable.format.toLowerCase())) {
    return (
      <div className="flex flex-col items-center justify-center h-64 p-6">
        <FileText className="h-12 w-12 text-slate-300 mb-3" />
        <p className="text-slate-600 dark:text-neutral-300 text-sm text-center font-medium">Download to view</p>
        <p className="text-slate-400 text-xs text-center mt-1">
          {deliverable.format.toUpperCase()} files can't be previewed here.
        </p>
        <button
          type="button"
          onClick={() => void download(deliverable)}
          disabled={downloadingId === deliverable.id}
          className="mt-4 inline-flex items-center gap-2 rounded-lg bg-primary-600 px-4 py-2 text-sm font-medium text-white hover:bg-primary-700 disabled:opacity-50"
        >
          <Download className="h-4 w-4" />
          {downloadingId === deliverable.id ? 'Downloading...' : 'Download'}
        </button>
      </div>
    );
  }

  if (!deliverable.filePreview) {
    return (
      <div className="flex flex-col items-center justify-center h-64 p-6">
        <AlertCircle className="h-12 w-12 text-slate-300 mb-3" />
        <p className="text-slate-500 text-sm text-center">
          File preview not available
        </p>
        <p className="text-slate-400 text-xs text-center mt-1">
          The file may not exist or cannot be previewed
        </p>
      </div>
    );
  }

  const isMarkdown = deliverable.format === 'txt' || deliverable.path.endsWith('.md');
  const charCount = deliverable.filePreview.length;

  return (
    <div className="flex flex-col h-full">
      {/* Header with info */}
      <div className="flex items-center justify-between px-6 py-3 border-b border-slate-200 dark:border-neutral-700 bg-slate-50 dark:bg-neutral-800">
        <div className="flex items-center gap-2 text-sm text-slate-600 dark:text-neutral-400">
          <FileText className="h-4 w-4" />
          <span>
            {charCount.toLocaleString()} characters
            {deliverable.filePreviewTruncated && ' (truncated)'}
          </span>
        </div>
        {deliverable.filePreviewTruncated && (
          <div className="text-xs text-orange-600 dark:text-orange-400">
            Preview limited to first 5,000 characters
          </div>
        )}
      </div>

      {/* Content preview */}
      <div className="flex-1 overflow-y-auto">
        {isMarkdown ? (
          <MarkdownPreview content={deliverable.filePreview} />
        ) : (
          <pre className="p-6 text-xs font-mono text-slate-700 dark:text-neutral-300 whitespace-pre-wrap bg-slate-50 dark:bg-neutral-900">
            {deliverable.filePreview}
          </pre>
        )}
      </div>
    </div>
  );
}
