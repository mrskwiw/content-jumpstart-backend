/**
 * Listen for changes to a MediaQueryList, falling back to the legacy
 * `addListener` API on browsers without `addEventListener` on it (Safari < 14,
 * old WebViews), where calling the modern method throws.
 *
 * @param query - The MediaQueryList to watch
 * @param onChange - Called on every change
 * @returns A function that removes the listener
 */
export function onMediaQueryChange(query: MediaQueryList, onChange: () => void): () => void {
  if (typeof query.addEventListener === 'function') {
    query.addEventListener('change', onChange);
    return () => query.removeEventListener('change', onChange);
  }
  const legacy = query as unknown as {
    addListener?: (cb: () => void) => void;
    removeListener?: (cb: () => void) => void;
  };
  if (typeof legacy.addListener !== 'function') return () => undefined;
  legacy.addListener(onChange);
  return () => legacy.removeListener?.(onChange);
}
