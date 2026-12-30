import { useState } from 'react';
import { closeWorkspace, type WorkspaceWipePlan } from '@/api/privacyApi';
import { wipePlanFileCount } from '@/utils/wipePlan';

/** Extract the server's `detail` from an axios-style error. */
function detailOf(err: unknown, fallback: string): string {
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  return typeof detail === 'string' ? detail : fallback;
}

interface CloseWorkspacePanelProps {
  /** What closing would erase (GET /api/privacy/instance/close). */
  plan: WorkspaceWipePlan;
  /** X-Export-Id of a data download that fully arrived in this browser, if any. */
  dataExportId: string | null;
  /** X-Export-Id of a files download that fully arrived in this browser, if any. */
  filesExportId: string | null;
  /** Called after the close; the caller's session is revoked, so sign out. */
  onClosed: () => Promise<void>;
}

/**
 * Close the workspace at a client exit (superuser only; Settings → Data).
 *
 * Shows what would be erased, then unlocks only once the whole database has
 * been downloaded in this browser (the data export, plus the files when there
 * are any: the server needs their export ids) and the phrase is typed. Closing
 * follows the account rule: locked now, restorable by support for
 * `recovery_days`, then erased automatically. Skipping the export check (with a
 * written reason) is deliberately API-only — see docs/RUNBOOK_WORKSPACE_EXIT.md.
 */
export function CloseWorkspacePanel({ plan, dataExportId, filesExportId, onClosed }: CloseWorkspacePanelProps) {
  const [open, setOpen] = useState(false);
  const [phrase, setPhrase] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const filesRequired = plan.export.files_required;
  const exportsReady = !!dataExportId && (!filesRequired || !!filesExportId);
  const tableCounts = Object.values(plan.tables);
  const rows = tableCounts.reduce((sum, n) => sum + n, 0);
  const files = wipePlanFileCount(plan.files);

  const cancel = () => {
    setOpen(false);
    setPhrase('');
    setError(null);
  };

  const close = async () => {
    if (!dataExportId) return;
    setBusy(true);
    setError(null);
    try {
      await closeWorkspace({
        confirm: phrase,
        export_id: dataExportId,
        ...(filesRequired && filesExportId ? { files_export_id: filesExportId } : {}),
      });
    } catch (err) {
      setError(detailOf(err, 'The workspace could not be closed. Nothing was changed.'));
      setBusy(false);
      return;
    }
    await onClosed();
  };

  if (plan.closing || plan.closed) {
    return (
      <p className="text-sm text-neutral-700 dark:text-neutral-300">
        This workspace is already closed.
      </p>
    );
  }

  if (!open) {
    return (
      <button type="button" onClick={() => setOpen(true)}
        className="w-full rounded-lg border border-red-300 dark:border-red-700 bg-white dark:bg-neutral-800 px-4 py-2 text-sm font-medium text-red-700 dark:text-red-400 hover:bg-red-50 dark:hover:bg-red-900/20 text-left">
        Close Workspace (client exit)
      </button>
    );
  }

  return (
    <div className="rounded-lg border border-red-300 dark:border-red-700 p-4 space-y-3">
      <p className="text-sm text-neutral-700 dark:text-neutral-300">
        After {plan.recovery_days} days this erases {rows} records across {tableCounts.length} tables,
        and {files} files.
      </p>
      {!exportsReady && (
        <p className="text-sm font-medium text-red-700 dark:text-red-400">
          First download the whole database above ({filesRequired ? 'data and files' : 'data'}). Closing
          unlocks once {filesRequired ? 'both downloads have' : 'the download has'} finished in this window.
        </p>
      )}
      <label className="block text-sm text-neutral-700 dark:text-neutral-300">
        Type <strong>{plan.confirm_phrase}</strong> to confirm
        <input value={phrase} onChange={(e) => setPhrase(e.target.value)} autoComplete="off"
          aria-label={`Type ${plan.confirm_phrase} to confirm`}
          className="mt-2 w-full rounded-lg border border-neutral-300 dark:border-neutral-700 bg-white dark:bg-neutral-800 px-3 py-2 text-sm text-neutral-900 dark:text-neutral-100" />
      </label>
      {error && <p role="alert" className="text-sm text-red-600 dark:text-red-400">{error}</p>}
      <div className="flex gap-2">
        <button type="button" onClick={close}
          disabled={!exportsReady || phrase !== plan.confirm_phrase || busy}
          className="flex-1 rounded-lg bg-red-600 px-4 py-2 text-sm font-medium text-white hover:bg-red-700 disabled:opacity-50">
          {busy ? 'Closing…' : 'Close workspace'}
        </button>
        <button type="button" onClick={cancel} disabled={busy}
          className="flex-1 rounded-lg border border-neutral-300 dark:border-neutral-700 bg-white dark:bg-neutral-800 px-4 py-2 text-sm font-medium text-neutral-700 dark:text-neutral-300">
          Cancel
        </button>
      </div>
    </div>
  );
}
