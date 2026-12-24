import React, { useRef, useState } from 'react';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Button } from '@/components/ui/Button';
import { Alert, AlertDescription } from '@/components/ui/Alert';
import { AlertTriangle, Download, Trash2 } from 'lucide-react';

interface DeleteClientDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  clientId: string;
  clientName: string;
  /** Number of the client's projects that the archive will hide; undefined when unknown (no count is shown). */
  projectCount: number | undefined;
  /** Soft delete — archives the client, recoverable within 90 days */
  onConfirmDelete: () => Promise<void>;
  /** Hard delete — permanently erases all client data (GDPR right-to-erasure) */
  onConfirmPermanentDelete?: () => Promise<void>;
  onExportData?: () => Promise<void>;
}

export function DeleteClientDialog({
  open,
  onOpenChange,
  clientName,
  projectCount,
  onConfirmDelete,
  onConfirmPermanentDelete,
  onExportData,
}: DeleteClientDialogProps) {
  const [isDeleting, setIsDeleting] = useState(false);
  const [hasExported, setHasExported] = useState(false);
  const [showPermanent, setShowPermanent] = useState(false);
  const [confirmText, setConfirmText] = useState('');

  const handleExport = async () => {
    if (onExportData) {
      await onExportData();
      setHasExported(true);
    }
  };

  // Set synchronously: `isDeleting` flips a tick after the click, so a fast double click
  // would send the archive twice (the second answers "Client not found", QA #341).
  const inFlight = useRef(false);

  /**
   * Runs a confirmed action once. The caller's mutation reports a failure (toast), so a
   * rejection only keeps the dialog open for another try.
   */
  const runOnce = async (action: () => Promise<void>) => {
    if (inFlight.current) return;
    inFlight.current = true;
    setIsDeleting(true);
    try {
      await action();
      onOpenChange(false);
    } catch {
      // Reported by the caller (toast); stay open so the user can retry or cancel.
    } finally {
      inFlight.current = false;
      setIsDeleting(false);
    }
  };

  const handleArchive = () => runOnce(onConfirmDelete);

  const handlePermanentDelete = () => {
    if (!onConfirmPermanentDelete) return Promise.resolve();
    return runOnce(onConfirmPermanentDelete);
  };

  const isPermanentConfirmed = confirmText === clientName;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-[520px]">
        <DialogHeader>
          <DialogTitle>
            <span className="flex items-center gap-2">
              <AlertTriangle className="h-5 w-5 text-amber-500" />
              Archive {clientName}?
            </span>
          </DialogTitle>
          <DialogDescription>
            {projectCount === undefined
              ? `${clientName} and its projects will be hidden.`
              : `${clientName} and its ${projectCount} project(s) will be hidden.`}{' '}
            You can restore them from Show Archived within 90 days. Its scheduled posts will be
            cancelled; those still in the future are re-queued if you restore it.
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-4">
          {onExportData && !hasExported && (
            <Button
              variant="outline"
              className="w-full"
              onClick={handleExport}
              disabled={isDeleting}
            >
              <Download className="h-4 w-4 mr-2" />
              Export Data First
            </Button>
          )}

          {hasExported && (
            <Alert>
              <AlertDescription>
                ✓ Data exported successfully.
              </AlertDescription>
            </Alert>
          )}

          {onConfirmPermanentDelete && !showPermanent && (
            <button
              type="button"
              onClick={() => setShowPermanent(true)}
              className="text-xs text-red-600 dark:text-red-400 underline underline-offset-2 hover:no-underline"
            >
              Need to permanently erase all data (GDPR right-to-erasure)?
            </button>
          )}

          {showPermanent && (
            <div className="space-y-3 rounded-lg border border-red-300 dark:border-red-700 p-4 bg-red-50 dark:bg-red-900/10">
              <Alert variant="danger">
                <AlertTriangle className="h-4 w-4" />
                <AlertDescription>
                  <strong>Permanent erasure — cannot be undone.</strong> All client data will be
                  immediately and permanently deleted. This satisfies GDPR Art. 17 and CCPA
                  deletion requests.
                </AlertDescription>
              </Alert>
              <p className="text-sm text-neutral-700 dark:text-neutral-300">
                Type <strong>{clientName}</strong> to confirm:
              </p>
              <input
                type="text"
                value={confirmText}
                onChange={e => setConfirmText(e.target.value)}
                placeholder={clientName}
                className="w-full rounded-md border border-neutral-300 dark:border-neutral-600 bg-white dark:bg-neutral-900 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-red-500"
                disabled={isDeleting}
              />
              <Button
                variant="danger"
                className="w-full"
                onClick={handlePermanentDelete}
                disabled={!isPermanentConfirmed || isDeleting}
              >
                <Trash2 className="h-4 w-4 mr-2" />
                {isDeleting ? 'Deleting permanently...' : 'Permanently Delete All Data'}
              </Button>
            </div>
          )}
        </div>

        <DialogFooter>
          <Button
            variant="outline"
            onClick={() => onOpenChange(false)}
            disabled={isDeleting}
          >
            Cancel
          </Button>
          <Button
            variant="primary"
            onClick={handleArchive}
            disabled={isDeleting}
          >
            {isDeleting ? 'Archiving...' : 'Archive client'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
