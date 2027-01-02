import { useEffect, useState } from 'react';
import { readTopupReturn, type TopupReturn } from '@/utils/topupReturn';

/** How often to re-check for the credits of a paid top-up. */
export const TOPUP_POLL_MS = 5_000;

/**
 * The paid top-up this page was opened after, and whether the wait for it is over.
 *
 * @returns `topupReturn` null when no top-up is pending; `waitOver` true once its time is up
 */
export function useTopupReturn(): { topupReturn: TopupReturn | null; waitOver: boolean } {
  const [topupReturn] = useState<TopupReturn | null>(() => readTopupReturn());
  const [waitOver, setWaitOver] = useState(false);
  useEffect(() => {
    if (!topupReturn) return;
    const id = window.setTimeout(() => setWaitOver(true), Math.max(0, topupReturn.until - Date.now()));
    return () => window.clearTimeout(id);
  }, [topupReturn]);
  return { topupReturn, waitOver };
}
