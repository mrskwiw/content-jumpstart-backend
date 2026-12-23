import { useCallback, useState } from 'react';
import { toast } from 'sonner';

/** Primitive value types a settings section may hold. */
export type SettingValue = boolean | string | number;

/** A flat record of setting key -> primitive value. */
export type SettingsRecord = Record<string, SettingValue>;

/** Prefix for every persisted settings section in localStorage. */
export const SETTINGS_STORAGE_PREFIX = 'cj:settings:';

/** Window event fired after any section is saved; `detail` is the section name. */
export const SETTINGS_CHANGED_EVENT = 'cj:settings-changed';

/** The signed-in user's id from the stored session (`localStorage.user`), if any. */
function currentUserId(): string | null {
  try {
    const raw = localStorage.getItem('user');
    if (!raw) return null;
    const user: unknown = JSON.parse(raw);
    if (typeof user !== 'object' || user === null) return null;
    const id = (user as { id?: unknown }).id;
    return typeof id === 'string' || typeof id === 'number' ? String(id) : null;
  } catch {
    return null;
  }
}

/** The pre-scoping key `cj:settings:<section>`, shared by everyone on this browser. */
function sharedSettingsKey(section: string): string {
  return `${SETTINGS_STORAGE_PREFIX}${section}`;
}

/**
 * Returns the localStorage key for a settings section: `cj:settings:<userId>:<section>`
 * for the signed-in user (so two people on one browser don't share settings), else the
 * shared `cj:settings:<section>`.
 */
export function settingsStorageKey(section: string): string {
  const userId = currentUserId();
  return userId ? `${SETTINGS_STORAGE_PREFIX}${userId}:${section}` : sharedSettingsKey(section);
}

/**
 * The stored JSON for a section: this user's own key, else the pre-scoping shared key
 * (a migration-free fallback until the user saves). Throws if localStorage does.
 */
export function readStoredSettings(section: string): string | null {
  return localStorage.getItem(settingsStorageKey(section)) ?? localStorage.getItem(sharedSettingsKey(section));
}

/**
 * Reads a saved section from localStorage, merged over `defaults`.
 * Unknown keys, wrongly-typed values and corrupt JSON are ignored so a bad
 * stored blob can never break the page.
 */
export function loadSettings<T extends SettingsRecord>(section: string, defaults: T): T {
  try {
    const raw = readStoredSettings(section);
    if (!raw) return { ...defaults };
    const parsed: unknown = JSON.parse(raw);
    if (typeof parsed !== 'object' || parsed === null) return { ...defaults };
    const stored = parsed as Record<string, unknown>;
    const merged: SettingsRecord = { ...defaults };
    for (const key of Object.keys(defaults)) {
      if (typeof stored[key] === typeof defaults[key]) {
        merged[key] = stored[key] as SettingValue;
      }
    }
    return merged as T;
  } catch {
    return { ...defaults };
  }
}

/** Result of {@link usePersistedSettings}. */
export interface PersistedSettings<T extends SettingsRecord> {
  /** Current (possibly unsaved) values. */
  values: T;
  /** Updates one value in the draft; does not persist until `save`. */
  setValue: <K extends keyof T>(key: K, value: T[K]) => void;
  /** True when the draft differs from what is persisted. */
  isDirty: boolean;
  /** Persists the draft and shows a success toast (error toast on failure). */
  save: () => void;
  /** Restores the draft to `defaults` (call `save` to persist). */
  reset: () => void;
}

/**
 * Draft-and-save state for one Settings section, persisted to localStorage under
 * {@link settingsStorageKey} (per user; no backend preferences endpoint exists).
 *
 * @param section  Stable section name, e.g. "preferences".
 * @param defaults Default values; also defines each key's expected type.
 */
export function usePersistedSettings<T extends SettingsRecord>(
  section: string,
  defaults: T,
): PersistedSettings<T> {
  const [saved, setSaved] = useState<T>(() => loadSettings(section, defaults));
  const [values, setValues] = useState<T>(saved);

  const setValue = useCallback(<K extends keyof T>(key: K, value: T[K]) => {
    setValues(prev => ({ ...prev, [key]: value }));
  }, []);

  const save = useCallback(() => {
    try {
      localStorage.setItem(settingsStorageKey(section), JSON.stringify(values));
      setSaved(values);
      window.dispatchEvent(new CustomEvent(SETTINGS_CHANGED_EVENT, { detail: section }));
      toast.success('Settings saved');
    } catch {
      toast.error('Could not save settings');
    }
  }, [section, values]);

  // Memoize on the section so inline `defaults` literals don't churn the callback.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const reset = useCallback(() => setValues({ ...defaults }), [section]);

  const isDirty = Object.keys(values).some(k => values[k] !== saved[k]);

  return { values, setValue, isDirty, save, reset };
}
