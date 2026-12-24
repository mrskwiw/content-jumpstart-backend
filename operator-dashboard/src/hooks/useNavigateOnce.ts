import { useCallback, useEffect, useRef } from 'react';
import { useLocation, useNavigate, type NavigateOptions, type To } from 'react-router-dom';

/**
 * `useNavigate` that ignores repeat calls until the location actually changes.
 *
 * A button that calls `navigate()` twice on a fast double click pushes two history
 * entries, so the first Back press lands on the same page. The guard is a ref set
 * synchronously, so the second click is dropped before the router re-renders.
 *
 * @returns A navigate function with the same `(to, options)` signature as `useNavigate()`
 * (the numeric history-delta form is not supported; use `useNavigate` for that).
 */
export function useNavigateOnce(): (to: To, options?: NavigateOptions) => void {
  const navigate = useNavigate();
  const location = useLocation();
  const navigating = useRef(false);

  useEffect(() => {
    navigating.current = false;
  }, [location.key]);

  return useCallback(
    (to: To, options?: NavigateOptions) => {
      if (navigating.current) return;
      navigating.current = true;
      if (options === undefined) navigate(to);
      else navigate(to, options);
    },
    [navigate],
  );
}
