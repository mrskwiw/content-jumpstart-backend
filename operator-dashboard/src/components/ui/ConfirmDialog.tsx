import { AccessibleOverlay, OverlayTitle } from '@/components/ui/AccessibleOverlay';

/** Props for {@link ConfirmDialog}. */
export interface ConfirmDialogProps {
  /** Whether the dialog is shown. */
  open: boolean;
  /** Question heading, e.g. `Make Ada an admin?`. */
  title: string;
  /** One or two sentences on what will happen. */
  description: string;
  /** Label of the confirming button. */
  confirmLabel: string;
  /** Label of the dismissing button (default `Cancel`). */
  cancelLabel?: string;
  /** Style the confirm button as destructive. */
  destructive?: boolean;
  /** Disable both buttons while the confirmed action runs. */
  busy?: boolean;
  /** Called when the user confirms. */
  onConfirm: () => void;
  /** Called on Cancel, Escape or backdrop dismissal. */
  onCancel: () => void;
}

/**
 * A small styled confirmation dialog (same look as the Team "Leave" dialog), used instead of
 * the native `confirm()` that some browsers and automation suppress.
 *
 * @param props - See {@link ConfirmDialogProps}.
 * @returns The dialog, or null while closed.
 */
export function ConfirmDialog({
  open,
  title,
  description,
  confirmLabel,
  cancelLabel = 'Cancel',
  destructive = false,
  busy = false,
  onConfirm,
  onCancel,
}: ConfirmDialogProps) {
  return (
    <AccessibleOverlay
      open={open}
      onClose={onCancel}
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
    >
      <div className="w-full max-w-md rounded-lg bg-white p-6 shadow-xl dark:bg-neutral-900">
        <OverlayTitle className="text-base font-semibold text-neutral-900 dark:text-neutral-100">
          {title}
        </OverlayTitle>
        <p className="mt-2 text-sm text-neutral-600 dark:text-neutral-300">{description}</p>
        <div className="mt-5 flex justify-end gap-2">
          <button
            type="button"
            onClick={onCancel}
            disabled={busy}
            className="rounded-md border border-neutral-300 px-3 py-2 text-sm text-neutral-700 hover:bg-neutral-50 disabled:opacity-50 dark:border-neutral-600 dark:text-neutral-200 dark:hover:bg-neutral-800"
          >
            {cancelLabel}
          </button>
          <button
            type="button"
            onClick={onConfirm}
            disabled={busy}
            className={`rounded-md px-3 py-2 text-sm font-medium text-white disabled:opacity-50 ${
              destructive ? 'bg-red-600 hover:bg-red-700' : 'bg-primary-600 hover:bg-primary-700'
            }`}
          >
            {confirmLabel}
          </button>
        </div>
      </div>
    </AccessibleOverlay>
  );
}
