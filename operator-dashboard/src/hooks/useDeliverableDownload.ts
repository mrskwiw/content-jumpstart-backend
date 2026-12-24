import { useCallback, useRef, useState } from 'react';
import { toast } from 'sonner';
import { deliverablesApi } from '@/api/deliverables';
import { downloadErrorMessage, downloadHint } from '@/utils/deliverableDownload';
import type { Deliverable } from '@/types/domain';

/**
 * Downloads a deliverable file, with one request per click and a toast on failure.
 *
 * A second click while a download is running is ignored (synchronously, so a fast double
 * click cannot send two). Failures toast friendly copy (a missing file says to export the
 * project again; a 429 says when to retry), never a native `alert()` or raw axios text.
 *
 * @returns `download(deliverable)` and the id currently downloading (for a busy state).
 */
export function useDeliverableDownload() {
  const [downloadingId, setDownloadingId] = useState<string | null>(null);
  const inFlight = useRef(false);

  const download = useCallback(async (deliverable: Deliverable) => {
    if (inFlight.current) return;
    inFlight.current = true;
    setDownloadingId(deliverable.id);
    try {
      const { blob, filename } = await deliverablesApi.download(
        deliverable.id,
        downloadHint(deliverable.format, deliverable.path),
      );
      const url = window.URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = filename;
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      window.URL.revokeObjectURL(url);
    } catch (error) {
      console.error('Download failed:', error);
      toast.error(downloadErrorMessage(error, 'Failed to download file. Please try again.'));
    } finally {
      inFlight.current = false;
      setDownloadingId(null);
    }
  }, []);

  return { download, downloadingId };
}
