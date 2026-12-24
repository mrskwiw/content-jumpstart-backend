import { useCallback, useRef } from 'react';

/**
 * Wraps an async action so a second call made while the first is still running is ignored.
 *
 * A mutation's `isPending` (and so a `disabled` button) flips a tick after the click, long
 * enough for a fast double click to send two requests. The guard here is a ref set
 * synchronously, so the second click is dropped before it reaches the network.
 *
 * Rejections are swallowed: callers surface failures through the mutation's own `onError`
 * (toast), and an unhandled rejection from a click handler helps nobody.
 *
 * @param action - The async work, usually `() => mutation.mutateAsync(vars)`.
 * @returns A function to call from the click/submit handler.
 */
export function useSingleFlight<Args extends unknown[]>(
  action: (...args: Args) => Promise<unknown>,
): (...args: Args) => void {
  const inFlight = useRef(false);
  return useCallback(
    (...args: Args) => {
      if (inFlight.current) return;
      inFlight.current = true;
      void action(...args)
        .catch(() => undefined)
        .finally(() => {
          inFlight.current = false;
        });
    },
    [action],
  );
}
