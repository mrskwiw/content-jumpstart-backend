import { useMemo, useSyncExternalStore } from 'react';
import { SETTINGS_CHANGED_EVENT, settingsStorageKey } from './usePersistedSettings';
import { PREFERENCES_SECTION, getPreferences, type Preferences } from '@/utils/preferences';

function subscribe(onChange: () => void): () => void {
  window.addEventListener(SETTINGS_CHANGED_EVENT, onChange);
  window.addEventListener('storage', onChange);
  return () => {
    window.removeEventListener(SETTINGS_CHANGED_EVENT, onChange);
    window.removeEventListener('storage', onChange);
  };
}

const getSnapshot = (): string | null => localStorage.getItem(settingsStorageKey(PREFERENCES_SECTION));

/**
 * Live view of the saved UI preferences; re-renders when Preferences are
 * saved (same tab) or changed in another tab.
 */
export function usePreferences(): Preferences {
  const raw = useSyncExternalStore(subscribe, getSnapshot, () => null);
  // eslint-disable-next-line react-hooks/exhaustive-deps -- `raw` is the invalidation key for the localStorage read
  return useMemo(() => getPreferences(), [raw]);
}
