import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Download } from 'lucide-react';
import { useAuth } from '@/contexts/AuthContext';
import {
  downloadBlob,
  downloadJson,
  exportInstanceFiles,
  exportInstanceForExit,
  getWorkspaceClosePlan,
} from '@/api/privacyApi';
import { wipePlanFileCount } from '@/utils/wipePlan';
import { CloseWorkspacePanel } from './CloseWorkspacePanel';

/** Extract the server's `detail` from an axios-style error. */
function detailOf(err: unknown, fallback: string): string {
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  return typeof detail === 'string' ? detail : fallback;
}

/** Today's date as YYYY-MM-DD, for download file names. */
function today(): string {
  return new Date().toISOString().slice(0, 10);
}

const card = 'rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6';
const stepButton =
  'inline-flex items-center gap-2 rounded-lg border border-neutral-300 dark:border-neutral-700 bg-white dark:bg-neutral-800 px-4 py-2 text-sm font-medium text-neutral-700 dark:text-neutral-300 hover:bg-neutral-50 dark:hover:bg-neutral-700 disabled:opacity-60';

/**
 * Settings → Data (administrators only): download the whole database, and close
 * the workspace at a client exit.
 *
 * The downloads return an export id (`X-Export-Id`) once they have fully
 * arrived. Closing the workspace needs those ids, so they live here and are
 * handed to the close panel: only downloads this browser actually received can
 * unlock it (Codex review of 079ef4a). Closing follows the account rule: locked
 * at once, restorable by support for 30 days, then erased automatically.
 */
export function DataTab() {
  const { logout } = useAuth();
  const plan = useQuery({ queryKey: ['workspace-close-plan'], queryFn: getWorkspaceClosePlan });
  const [dataId, setDataId] = useState<string | null>(null);
  const [filesId, setFilesId] = useState<string | null>(null);
  const [filesNote, setFilesNote] = useState<string | null>(null);
  const [busy, setBusy] = useState<'data' | 'files' | null>(null);
  const [error, setError] = useState<string | null>(null);

  const filesCount = wipePlanFileCount(plan.data?.files);

  const downloadData = async () => {
    setBusy('data');
    setError(null);
    try {
      const { body, exportId } = await exportInstanceForExit();
      downloadJson(body, `workspace_export_${today()}`);
      if (!exportId) {
        setError(
          'The download was incomplete (some tables could not be read), so it cannot be used to close the workspace. Contact support.'
        );
        return;
      }
      setDataId(exportId);
    } catch (err) {
      setError(detailOf(err, 'The database download failed. Please try again.'));
    } finally {
      setBusy(null);
    }
  };

  const downloadFiles = async () => {
    setBusy('files');
    setError(null);
    try {
      const { body, exportId, included, missing } = await exportInstanceFiles();
      downloadBlob(body, `workspace_files_${today()}.zip`);
      if (!exportId) {
        setError('The files download did not finish. Please try again.');
        return;
      }
      setFilesId(exportId);
      setFilesNote(
        included !== undefined
          ? `The zip contains ${included} file${included === 1 ? '' : 's'}.` +
              (missing ? ` ${missing} referenced file${missing === 1 ? ' was' : 's were'} already gone from storage and ${missing === 1 ? 'is' : 'are'} listed in manifest.json.` : '')
          : null
      );
    } catch (err) {
      setError(detailOf(err, 'The files download failed. Please try again.'));
    } finally {
      setBusy(null);
    }
  };

  /** After closing, every account is deactivated, including this one. */
  const signOut = async () => {
    try {
      await logout();
    } catch {
      // Expected: closing revoked this session, so the server-side logout can
      // 401. logout() clears local auth state in its `finally` regardless.
    }
  };

  return (
    <div className="space-y-4">
      <div className={card}>
        <h2 className="text-lg font-semibold text-neutral-900 dark:text-neutral-100 mb-1">
          Download whole database
        </h2>
        <p className="text-sm text-neutral-600 dark:text-neutral-400 mb-4">
          Everything in this workspace: every table as JSON, with passwords and other secrets
          redacted, plus a zip of the media and export files the records point at. Use it as a
          backup, for a migration, or as the customer&apos;s copy when they leave.
        </p>
        <div className="flex flex-wrap gap-2">
          <button type="button" onClick={downloadData} disabled={busy !== null} className={stepButton}>
            <Download className="h-4 w-4" />
            {busy === 'data' ? 'Preparing…' : dataId ? '✓ Data downloaded' : 'Download data (JSON)'}
          </button>
          {filesCount > 0 && (
            <button type="button" onClick={downloadFiles} disabled={busy !== null} className={stepButton}>
              <Download className="h-4 w-4" />
              {busy === 'files' ? 'Preparing…' : filesId ? '✓ Files downloaded' : `Download files (${filesCount} referenced, zip)`}
            </button>
          )}
        </div>
        {plan.data && filesCount === 0 && (
          <p className="mt-2 text-xs text-neutral-500 dark:text-neutral-400">This workspace has no media or export files.</p>
        )}
        {filesNote && <p className="mt-2 text-xs text-neutral-600 dark:text-neutral-400">{filesNote}</p>}
        {error && <p role="alert" className="mt-3 text-sm text-red-600 dark:text-red-400">{error}</p>}
      </div>

      <div className={card}>
        <h2 className="text-lg font-semibold text-neutral-900 dark:text-neutral-100 mb-1">Close workspace</h2>
        <p className="text-sm text-neutral-600 dark:text-neutral-400 mb-4">
          For a client exit. Closing signs everyone out and locks the workspace straight away.
          For {plan.data?.recovery_days ?? 30} days support can restore it if you ask; after that
          every user, client, post, file and log is erased automatically. To have it erased sooner,
          email <a className="underline" href="mailto:support@content-jumpstart.com">support@content-jumpstart.com</a>.
        </p>
        {plan.isError && (
          <p role="alert" className="text-sm text-red-600 dark:text-red-400">
            {detailOf(plan.error, 'Could not check the workspace. Please reload the page.')}
          </p>
        )}
        {plan.data && (
          <CloseWorkspacePanel
            plan={plan.data}
            dataExportId={dataId}
            filesExportId={filesId}
            onClosed={signOut}
          />
        )}
      </div>
    </div>
  );
}
