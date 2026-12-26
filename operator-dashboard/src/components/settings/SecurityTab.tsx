import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useAuth } from '@/contexts/AuthContext';
import { authApi, isLogoutPending, markLogoutPending } from '@/api/auth';
import { exportMyData, deleteMyAccount, downloadJson } from '@/api/privacyApi';
import { MFAPanel } from './MFAPanel';

/** Extract a human-readable message from an axios-style error. */
function errorMessage(err: unknown, fallback: string): string {
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  if (typeof detail === 'string') return detail;
  if (detail && typeof detail === 'object') {
    const d = detail as { message?: string; requirements?: string[] };
    if (d.requirements?.length) return `${d.message ?? 'Invalid password'}: ${d.requirements.join('; ')}`;
    if (d.message) return d.message;
  }
  return fallback;
}

function ChangePasswordModal({ onClose, onSignOut }: { onClose: () => void; onSignOut: () => void }) {
  const [current, setCurrent] = useState('');
  const [next, setNext] = useState('');
  const [confirm, setConfirm] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState(false);
  const [submitting, setSubmitting] = useState(false);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    if (next !== confirm) {
      setError('New password and confirmation do not match');
      return;
    }
    if (next.length < 8) {
      setError('New password must be at least 8 characters');
      return;
    }
    setSubmitting(true);
    try {
      await authApi.changePassword(current, next);
      setSuccess(true);
    } catch (err) {
      setError(errorMessage(err, 'Failed to change password'));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4" role="dialog" aria-modal="true">
      <div className="w-full max-w-md rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6 shadow-xl">
        <h2 className="text-lg font-semibold text-neutral-900 dark:text-neutral-100 mb-4">Change Password</h2>
        {success ? (
          <div className="space-y-4">
            <p className="text-sm text-green-700 dark:text-green-400">Your password has been updated. For your security, all sessions have been signed out — please sign in again with your new password.</p>
            <button onClick={onSignOut} className="w-full rounded-lg bg-primary-600 px-4 py-2 text-sm font-medium text-white hover:bg-primary-700">Sign In Again</button>
          </div>
        ) : (
          <form onSubmit={submit} className="space-y-3">
            <input type="password" autoComplete="current-password" placeholder="Current password" value={current} onChange={(e) => setCurrent(e.target.value)} required
              className="w-full rounded-lg border border-neutral-300 dark:border-neutral-700 bg-white dark:bg-neutral-800 px-3 py-2 text-sm text-neutral-900 dark:text-neutral-100" />
            <input type="password" autoComplete="new-password" placeholder="New password" value={next} onChange={(e) => setNext(e.target.value)} required
              className="w-full rounded-lg border border-neutral-300 dark:border-neutral-700 bg-white dark:bg-neutral-800 px-3 py-2 text-sm text-neutral-900 dark:text-neutral-100" />
            <input type="password" autoComplete="new-password" placeholder="Confirm new password" value={confirm} onChange={(e) => setConfirm(e.target.value)} required
              className="w-full rounded-lg border border-neutral-300 dark:border-neutral-700 bg-white dark:bg-neutral-800 px-3 py-2 text-sm text-neutral-900 dark:text-neutral-100" />
            <p className="text-xs text-neutral-500 dark:text-neutral-400">At least 8 characters, with an uppercase letter, a lowercase letter, and a digit.</p>
            {error && <p className="text-sm text-red-600 dark:text-red-400">{error}</p>}
            <div className="flex gap-2 pt-1">
              <button type="button" onClick={onClose} disabled={submitting}
                className="flex-1 rounded-lg border border-neutral-300 dark:border-neutral-700 bg-white dark:bg-neutral-800 px-4 py-2 text-sm font-medium text-neutral-700 dark:text-neutral-300 hover:bg-neutral-50 dark:hover:bg-neutral-700">Cancel</button>
              <button type="submit" disabled={submitting}
                className="flex-1 rounded-lg bg-primary-600 px-4 py-2 text-sm font-medium text-white hover:bg-primary-700 disabled:opacity-60">{submitting ? 'Saving…' : 'Update Password'}</button>
            </div>
          </form>
        )}
      </div>
    </div>
  );
}

export function SecurityTab() {
  const { user, isAuthenticated, logout } = useAuth();
  const navigate = useNavigate();
  const [showChangePassword, setShowChangePassword] = useState(false);
  const [exportError, setExportError] = useState<string | null>(null);
  const [exportingMine, setExportingMine] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [deleteText, setDeleteText] = useState('');
  const [deletePassword, setDeletePassword] = useState('');
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const isSuperuser = !!user?.isSuperuser;

  /** Download the signed-in user's own data (GDPR Art. 15); available to everyone. */
  const handleMyExport = async () => {
    setExportError(null);
    setExportingMine(true);
    try {
      const data = await exportMyData();
      const stamp = new Date().toISOString().slice(0, 10);
      downloadJson(data, `my_data_export_${stamp}`);
    } catch (err) {
      setExportError(errorMessage(err, 'Export failed'));
    } finally {
      setExportingMine(false);
    }
  };

  const closeDeleteConfirm = () => {
    setConfirmDelete(false);
    setDeleteText('');
    setDeletePassword('');
    setDeleteError(null);
  };

  /**
   * Delete the account (BUGS #287). The server revokes every session, so on success
   * the only sensible next state is signed out. A refusal (the last administrator)
   * keeps the user signed in and shows the server's reason.
   */
  const handleDelete = async () => {
    setDeleteError(null);
    setDeleting(true);
    try {
      await deleteMyAccount(deletePassword);
    } catch (err) {
      setDeleteError(errorMessage(err, 'Could not delete the account. Please contact support.'));
      setDeleting(false);
      return;
    }
    try {
      await logout();
    } catch {
      // Expected, not swallowed: the delete already revoked every session, so the
      // server-side logout call can 401. logout() clears local auth state in its
      // `finally`, which is the part that matters here.
    }
  };

  /**
   * AUTH-COOKIES: the session lives in httpOnly cookies JS cannot clear, so sign out
   * through AuthContext (server logout + state/query-cache reset), then clear the
   * remaining non-auth browser prefs and go to /login.
   */
  const handleSignOut = async () => {
    try {
      await logout();
    } catch {
      // Expected, not swallowed: the server-side call can 401 when the session is already
      // revoked (e.g. after a password change); logout() clears local auth state in its
      // `finally`, which is what matters.
    }
    // Keep an unconfirmed server logout owed across the wipe (bug #347): boot sends
    // it again while the flag is set.
    const logoutPending = isLogoutPending();
    localStorage.clear();
    if (logoutPending) markLogoutPending();
    navigate('/login');
  };

  return (
    <div className="space-y-4">
      <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6">
        <h2 className="text-lg font-semibold text-neutral-900 dark:text-neutral-100 mb-4">Session Management</h2>
        <div className="space-y-3">
          <div className="flex items-center justify-between text-sm">
            <span className="text-neutral-700 dark:text-neutral-300">Active Session</span>
            <span className="font-mono text-xs text-neutral-500 dark:text-neutral-400">
              {isAuthenticated ? 'Authenticated' : 'Not authenticated'}
            </span>
          </div>
          <button onClick={handleSignOut} className="w-full rounded-lg border border-red-300 dark:border-red-700 bg-red-50 dark:bg-red-900/20 px-4 py-2 text-sm font-medium text-red-700 dark:text-red-400 hover:bg-red-100 dark:hover:bg-red-900/30">
            Sign Out & Clear Session
          </button>
        </div>
      </div>

      <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6">
        <h2 className="text-lg font-semibold text-neutral-900 dark:text-neutral-100 mb-4">Password & Authentication</h2>
        <div className="space-y-3">
          <button onClick={() => setShowChangePassword(true)} className="w-full rounded-lg border border-neutral-300 dark:border-neutral-700 bg-white dark:bg-neutral-800 px-4 py-2 text-sm font-medium text-neutral-700 dark:text-neutral-300 hover:bg-neutral-50 dark:hover:bg-neutral-700">Change Password</button>
          {/* BUGS #172: real TOTP enrollment, replacing a toggle that was wired to nothing. */}
          <div className="border-t border-neutral-200 dark:border-neutral-700 pt-3">
            <MFAPanel />
          </div>
        </div>
      </div>

      <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6">
        <h2 className="text-lg font-semibold text-neutral-900 dark:text-neutral-100 mb-4">Data & Privacy</h2>
        <div className="space-y-3">
          <button onClick={handleMyExport} disabled={exportingMine}
            className="w-full rounded-lg border border-neutral-300 dark:border-neutral-700 bg-white dark:bg-neutral-800 px-4 py-2 text-sm font-medium text-neutral-700 dark:text-neutral-300 hover:bg-neutral-50 dark:hover:bg-neutral-700 text-left disabled:opacity-60">
            {exportingMine ? 'Preparing your data…' : 'Download My Data'}
          </button>
          <p className="text-xs text-neutral-500 dark:text-neutral-400">Your account record plus the clients, projects and content you created, as JSON. Secrets are redacted.</p>
          <p className="text-xs text-neutral-500 dark:text-neutral-400">
            {isSuperuser
              ? 'The whole-database download and closing the workspace are under Settings → Data.'
              : "Per-client exports are available from each client's page."}
          </p>
          {exportError && <p role="alert" className="text-sm text-red-600 dark:text-red-400">{exportError}</p>}
          {/* BUGS #287: the privacy notice (section 15) points here for deletion, so this
              must work — it was a disabled "coming soon" stub, a dead end. */}
          <button onClick={() => setConfirmDelete(true)} disabled={confirmDelete}
            className="w-full rounded-lg border border-red-300 dark:border-red-700 bg-white dark:bg-neutral-800 px-4 py-2 text-sm font-medium text-red-700 dark:text-red-400 hover:bg-red-50 dark:hover:bg-red-900/20 text-left disabled:opacity-60">
            Delete My Account
          </button>
          {confirmDelete && (
            // Irreversible for the user, so it takes a typed confirmation rather than a
            // second click that muscle memory can supply.
            <div className="rounded-lg border border-red-300 dark:border-red-700 p-4">
              <p className="text-sm text-neutral-700 dark:text-neutral-300">
                This deactivates your account and signs you out everywhere. For 30 days
                an administrator can restore it if you ask; after that your personal data is
                erased automatically. To have it erased sooner, email{' '}
                <a className="underline" href="mailto:support@content-jumpstart.com">support@content-jumpstart.com</a>.
                Clients and projects you created stay with the workspace. Type{' '}
                <strong>DELETE</strong> and enter your current password to confirm.
              </p>
              <input value={deleteText} onChange={(e) => setDeleteText(e.target.value)}
                aria-label="Type DELETE to confirm" autoComplete="off"
                className="mt-3 w-full rounded-lg border border-neutral-300 dark:border-neutral-700 bg-white dark:bg-neutral-800 px-3 py-2 text-sm text-neutral-900 dark:text-neutral-100" />
              <input type="password" value={deletePassword} onChange={(e) => setDeletePassword(e.target.value)}
                aria-label="Current password" placeholder="Current password" autoComplete="current-password"
                className="mt-3 w-full rounded-lg border border-neutral-300 dark:border-neutral-700 bg-white dark:bg-neutral-800 px-3 py-2 text-sm text-neutral-900 dark:text-neutral-100" />
              {deleteError && <p role="alert" className="mt-2 text-sm text-red-600 dark:text-red-400">{deleteError}</p>}
              <div className="mt-3 flex gap-2">
                <button type="button" onClick={handleDelete} disabled={deleteText !== 'DELETE' || !deletePassword || deleting}
                  className="flex-1 rounded-lg bg-red-600 px-4 py-2 text-sm font-medium text-white hover:bg-red-700 disabled:opacity-50">
                  {deleting ? 'Deleting…' : 'Confirm deletion'}
                </button>
                <button type="button" onClick={closeDeleteConfirm} disabled={deleting}
                  className="flex-1 rounded-lg border border-neutral-300 dark:border-neutral-700 bg-white dark:bg-neutral-800 px-4 py-2 text-sm font-medium text-neutral-700 dark:text-neutral-300">
                  Cancel
                </button>
              </div>
            </div>
          )}
        </div>
      </div>

      {showChangePassword && <ChangePasswordModal onClose={() => setShowChangePassword(false)} onSignOut={handleSignOut} />}
    </div>
  );
}
