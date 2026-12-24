import { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import { useSingleFlight } from '@/hooks/useSingleFlight';
import { failureMessage } from '@/utils/mutationError';
import type { DeliverableDetails, MarkDeliveredInput } from '@/types/domain';
import { deliverablesApi } from '@/api/deliverables';
import { formatFileSize } from '@/utils/formatters';
import { format } from 'date-fns';
import { CheckCircle, X } from 'lucide-react';
import { Button, Input, Textarea } from '@/components/ui';
import { AccessibleOverlay, OverlayTitle } from '@/components/ui/AccessibleOverlay';

interface Props {
  deliverable: DeliverableDetails;
  /** Start with the Mark Delivered form open (already-delivered deliverables never open it). */
  openMarkForm?: boolean;
}

interface MarkDialogProps {
  deliverable: DeliverableDetails | null;
  onClose: () => void;
  onSubmit: (input: MarkDeliveredInput) => void | Promise<unknown>;
  isSubmitting: boolean;
}

/**
 * Whether a proof link is acceptable: empty, or an http(s) URL of at most 2048 characters.
 *
 * @param value - The Proof URL field.
 */
function isValidProofUrl(value: string): boolean {
  const v = value.trim();
  if (!v) return true;
  if (v.length > 2048 || /\s/.test(v)) return false;
  try {
    const u = new URL(v);
    return (u.protocol === 'http:' || u.protocol === 'https:') && u.hostname.length > 0;
  } catch {
    return false;
  }
}

function MarkDeliveredDialog({ deliverable, onClose, onSubmit, isSubmitting }: MarkDialogProps) {
  const [proofUrl, setProofUrl] = useState('');
  const [proofNotes, setProofNotes] = useState('');
  const [proofError, setProofError] = useState<string | null>(null);
  const submit = useSingleFlight((input: MarkDeliveredInput) => Promise.resolve(onSubmit(input)));

  if (!deliverable) return null;

  const handleConfirm = () => {
    if (!isValidProofUrl(proofUrl)) {
      setProofError('Enter a valid link starting with http:// or https:// (or leave it empty).');
      return;
    }
    setProofError(null);
    submit({
      deliveredAt: new Date().toISOString(),
      proofUrl: proofUrl.trim() || undefined,
      proofNotes: proofNotes || undefined,
    });
  };

  return (
    <AccessibleOverlay
      open
      onClose={onClose}
      className="fixed inset-0 z-50 flex items-center justify-center bg-neutral-900/40 dark:bg-black/60 px-4"
    >
      <div className="w-full max-w-lg rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6 shadow-xl">
        <div className="flex items-center justify-between mb-4">
          <div>
            <OverlayTitle className="text-lg font-semibold text-neutral-900 dark:text-neutral-100">Mark Delivered</OverlayTitle>
            <p className="text-sm text-neutral-600 dark:text-neutral-400 mt-1">Deliverable ID: {deliverable.id}</p>
          </div>
          <Button variant="ghost" size="icon" aria-label="Close dialog" onClick={onClose}>
            <X className="h-5 w-5" />
          </Button>
        </div>
        <div className="space-y-4">
          <Input
            type="url"
            label="Proof URL (optional)"
            value={proofUrl}
            onChange={(e) => {
              setProofUrl(e.target.value);
              setProofError(null);
            }}
            placeholder="https://example.com/proof"
            helperText="Link to email confirmation, screenshot, or other proof"
            error={proofError ?? undefined}
          />
          <Textarea
            label="Delivery Notes (optional)"
            value={proofNotes}
            onChange={(e) => setProofNotes(e.target.value)}
            rows={3}
            placeholder="Add any relevant notes about the delivery..."
          />
        </div>
        <div className="mt-6 flex justify-end gap-3">
          <Button variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button
            variant="success"
            disabled={isSubmitting}
            onClick={handleConfirm}
          >
            <CheckCircle className="h-4 w-4" />
            {isSubmitting ? 'Marking Delivered...' : 'Mark Delivered'}
          </Button>
        </div>
      </div>
    </AccessibleOverlay>
  );
}

export function OverviewTab({ deliverable, openMarkForm = false }: Props) {
  const [showMarkDialog, setShowMarkDialog] = useState(openMarkForm && deliverable.status !== 'delivered');
  const queryClient = useQueryClient();

  const markDelivered = useMutation({
    mutationFn: (input: MarkDeliveredInput) => deliverablesApi.markDelivered(deliverable.id, input),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['deliverables'] });
      queryClient.invalidateQueries({ queryKey: ['deliverable-details', deliverable.id] });
      setShowMarkDialog(false);
      toast.success('Marked as delivered');
    },
    onError: (error: unknown) => toast.error(failureMessage("Couldn't mark this deliverable delivered", error)),
  });

  return (
    <div className="space-y-4 p-6">
      {/* Format & Size */}
      <div className="grid grid-cols-2 gap-4">
        <div>
          <div className="text-xs font-medium text-neutral-500 dark:text-neutral-400 uppercase">Format</div>
          <div className="mt-1 text-sm font-medium text-neutral-900 dark:text-neutral-100">{deliverable.format.toUpperCase()}</div>
        </div>
        <div>
          <div className="text-xs font-medium text-neutral-500 dark:text-neutral-400 uppercase">File Size</div>
          <div className="mt-1 text-sm text-neutral-900 dark:text-neutral-100">{formatFileSize(deliverable.fileSizeBytes)}</div>
        </div>
      </div>

      {/* Dates */}
      <div className="grid grid-cols-2 gap-4">
        <div>
          <div className="text-xs font-medium text-neutral-500 dark:text-neutral-400 uppercase">Created</div>
          <div className="mt-1 text-sm text-neutral-900 dark:text-neutral-100">{format(new Date(deliverable.createdAt), 'PPp')}</div>
        </div>
        <div>
          <div className="text-xs font-medium text-neutral-500 dark:text-neutral-400 uppercase">Delivered</div>
          <div className="mt-1 text-sm">
            {deliverable.deliveredAt
              ? <span className="text-neutral-900 dark:text-neutral-100">{format(new Date(deliverable.deliveredAt), 'PPp')}</span>
              : <span className="text-neutral-400 dark:text-neutral-500">Not delivered</span>
            }
          </div>
        </div>
      </div>

      {/* Modified Date */}
      {deliverable.fileModifiedAt && (
        <div>
          <div className="text-xs font-medium text-neutral-500 dark:text-neutral-400 uppercase">Last Modified</div>
          <div className="mt-1 text-sm text-neutral-900 dark:text-neutral-100">{format(new Date(deliverable.fileModifiedAt), 'PPp')}</div>
        </div>
      )}

      {/* Status */}
      <div>
        <div className="text-xs font-medium text-neutral-500 dark:text-neutral-400 uppercase">Status</div>
        <div className="mt-1 flex items-center gap-3">
          <span className={`inline-flex px-2 py-1 text-xs font-medium rounded-full ${
            deliverable.status === 'delivered' ? 'bg-green-100 dark:bg-green-900/20 text-green-800 dark:text-green-300' :
            deliverable.status === 'ready' ? 'bg-blue-100 dark:bg-blue-900/20 text-blue-800 dark:text-blue-300' :
            'bg-neutral-100 dark:bg-neutral-800 text-neutral-800 dark:text-neutral-300'
          }`}>
            {deliverable.status}
          </span>
          {deliverable.status !== 'delivered' && (
            <Button
              variant="success"
              size="sm"
              onClick={() => setShowMarkDialog(true)}
            >
              <CheckCircle className="h-4 w-4" />
              Mark Delivered
            </Button>
          )}
        </div>
      </div>

      {/* IDs */}
      <div className="pt-4 border-t border-neutral-200 dark:border-neutral-700">
        <div className="space-y-3">
          <div>
            <div className="text-xs font-medium text-neutral-500 dark:text-neutral-400 uppercase">Deliverable ID</div>
            <div className="mt-1 font-mono text-xs text-neutral-700 dark:text-neutral-300">{deliverable.id}</div>
          </div>

          <div>
            <div className="text-xs font-medium text-neutral-500 dark:text-neutral-400 uppercase">Project ID</div>
            <div className="mt-1 font-mono text-xs text-neutral-700 dark:text-neutral-300">{deliverable.projectId}</div>
          </div>

          <div>
            <div className="text-xs font-medium text-neutral-500 dark:text-neutral-400 uppercase">Client ID</div>
            <div className="mt-1 font-mono text-xs text-neutral-700 dark:text-neutral-300">{deliverable.clientId}</div>
          </div>

          {deliverable.runId && (
            <div>
              <div className="text-xs font-medium text-neutral-500 dark:text-neutral-400 uppercase">Run ID</div>
              <div className="mt-1 font-mono text-xs text-neutral-700 dark:text-neutral-300">{deliverable.runId}</div>
            </div>
          )}
        </div>
      </div>

      {/* Path */}
      <div>
        <div className="text-xs font-medium text-neutral-500 dark:text-neutral-400 uppercase">File Path</div>
        <div className="mt-1 font-mono text-xs text-neutral-700 dark:text-neutral-300 break-all bg-neutral-50 dark:bg-neutral-800/50 p-2 rounded">
          {deliverable.path}
        </div>
      </div>

      {/* Checksum */}
      {deliverable.checksum && (
        <div>
          <div className="text-xs font-medium text-neutral-500 dark:text-neutral-400 uppercase">Checksum</div>
          <div className="mt-1 font-mono text-xs text-neutral-700 dark:text-neutral-300 break-all bg-neutral-50 dark:bg-neutral-800/50 p-2 rounded">
            {deliverable.checksum}
          </div>
        </div>
      )}

      {/* Proof */}
      {(deliverable.proofUrl || deliverable.proofNotes) && (
        <div className="pt-4 border-t border-neutral-200 dark:border-neutral-700">
          <div className="text-xs font-medium text-neutral-500 dark:text-neutral-400 uppercase mb-2">Delivery Proof</div>
          {deliverable.proofUrl && (
            <div className="mb-2">
              <a
                href={deliverable.proofUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="text-sm text-blue-600 dark:text-blue-400 hover:text-blue-800 dark:hover:text-blue-300 underline"
              >
                View Proof
              </a>
            </div>
          )}
          {deliverable.proofNotes && (
            <div className="text-sm text-neutral-600 dark:text-neutral-300 bg-neutral-50 dark:bg-neutral-800/50 p-3 rounded">
              {deliverable.proofNotes}
            </div>
          )}
        </div>
      )}

      {/* Mark Delivered Dialog */}
      {showMarkDialog && (
        <MarkDeliveredDialog
          deliverable={deliverable}
          onClose={() => setShowMarkDialog(false)}
          onSubmit={(input) => markDelivered.mutateAsync(input)}
          isSubmitting={markDelivered.isPending}
        />
      )}
    </div>
  );
}
