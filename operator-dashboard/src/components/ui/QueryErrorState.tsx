import { AlertCircle, RefreshCw } from 'lucide-react';
import { Button } from './Button';
import { getApiErrorMessage } from '@/utils/apiError';

export interface QueryErrorStateProps {
  /** What failed to load, e.g. "Couldn't load your clients". */
  title: string;
  /** The query error; rendered through getApiErrorMessage (429s say when to retry). */
  error: unknown;
  /** Refetch the failed query/queries. */
  onRetry: () => void;
  /** True while the retry is in flight - disables the button. */
  retrying?: boolean;
  className?: string;
}

/**
 * Visible failure state for a React Query read (Bug #301).
 *
 * Use it wherever a failed query would otherwise fall through to `data ?? []` and
 * render as zeros or an empty state - a rate-limited or failed request must not look
 * like "you have no data".
 */
export function QueryErrorState({ title, error, onRetry, retrying = false, className = '' }: QueryErrorStateProps) {
  return (
    <div
      role="alert"
      className={`flex items-start justify-between gap-4 rounded-lg border border-red-200 dark:border-red-800 bg-red-50 dark:bg-red-900/20 p-4 ${className}`}
    >
      <div className="flex items-start gap-3">
        <AlertCircle className="mt-0.5 h-5 w-5 flex-shrink-0 text-red-600 dark:text-red-400" aria-hidden="true" />
        <div>
          <p className="text-sm font-medium text-red-900 dark:text-red-100">{title}</p>
          <p className="text-sm text-red-800 dark:text-red-200">
            {getApiErrorMessage(error, 'Something went wrong. Please try again.')}
          </p>
        </div>
      </div>
      <Button variant="outline" size="sm" onClick={onRetry} disabled={retrying}>
        <RefreshCw className={`h-4 w-4 ${retrying ? 'animate-spin' : ''}`} aria-hidden="true" />
        Retry
      </Button>
    </div>
  );
}
