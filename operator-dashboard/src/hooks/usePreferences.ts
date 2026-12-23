import { useMemo, useSyncExternalStore } from 'react';
import { SETTINGS_CHANGED_EVENT, readStoredSettings } from './usePersistedSettings';
import { PREFERENCES_SECTION, getPreferences, type Preferences } from '@/utils/preferences';

function subscribe(onChange: () => void): () => void {
  window.addEventListener(SETTINGS_CHANGED_EVENT, onChange);
  window.addEventListener('storage', onChange);
  return () => {
    window.removeEventListener(SETTINGS_CHANGED_EVENT, onChange);
    window.removeEventListener('storage', onChange);
  };
}

/** The stored preferences blob; null when localStorage is unavailable (e.g. disabled). */
const getSnapshot = (): string | null => {
  try {
    return readStoredSettings(PREFERENCES_SECTION);
  } catch {
    return null;
  }
};

/**
 * Live view of the saved UI preferences; re-renders when Preferences are
 * saved (same tab) or changed in another tab.
 */
export function usePreferences(): Preferences {
  const raw = useSyncExternalStore(subscribe, getSnapshot, () => null);
  // eslint-disable-next-line react-hooks/exhaustive-deps -- `raw` is the invalidation key for the localStorage read
  return useMemo(() => getPreferences(), [raw]);
}

/**
 * React Query `refetchInterval` for passive polling: `ms` while the saved
 * Auto-refresh preference is on, `false` when off. Being a hook value (not a
 * callback), a preference change re-renders the consumer and updates the
 * query options, so polling restarts when re-enabled.
 */
export function useAutoRefreshInterval(ms: number): number | false {
  return usePreferences().autoRefresh ? ms : false;
}
