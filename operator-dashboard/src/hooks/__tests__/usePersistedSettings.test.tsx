import { describe, it, expect, beforeEach, afterEach, jest } from '@jest/globals';
import { renderHook } from '@testing-library/react';
import { loadSettings, settingsStorageKey } from '../usePersistedSettings';
import { usePreferences } from '../usePreferences';

jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

const DEFAULTS = { survey_enabled: true, survey_days_delay: 14 };
const login = (id: string) => localStorage.setItem('user', JSON.stringify({ id, email: `${id}@x.io` }));

describe('settings are scoped per user (final review F6)', () => {
  beforeEach(() => localStorage.clear());

  it('keys a section by the signed-in user', () => {
    expect(settingsStorageKey('workflows')).toBe('cj:settings:workflows');
    login('u1');
    expect(settingsStorageKey('workflows')).toBe('cj:settings:u1:workflows');
  });

  it("one user's saved settings are not another user's", () => {
    login('u1');
    localStorage.setItem(settingsStorageKey('workflows'), JSON.stringify({ survey_enabled: false, survey_days_delay: 3 }));
    expect(loadSettings('workflows', DEFAULTS)).toEqual({ survey_enabled: false, survey_days_delay: 3 });
    login('u2');
    expect(loadSettings('workflows', DEFAULTS)).toEqual(DEFAULTS);
  });

  it('falls back to the pre-scoping shared key until the user saves (no migration)', () => {
    localStorage.setItem('cj:settings:workflows', JSON.stringify({ survey_enabled: false, survey_days_delay: 7 }));
    login('u1');
    expect(loadSettings('workflows', DEFAULTS)).toEqual({ survey_enabled: false, survey_days_delay: 7 });
    localStorage.setItem('cj:settings:u1:workflows', JSON.stringify({ survey_enabled: true, survey_days_delay: 1 }));
    expect(loadSettings('workflows', DEFAULTS)).toEqual({ survey_enabled: true, survey_days_delay: 1 });
  });

  it('ignores a corrupt stored user', () => {
    localStorage.setItem('user', 'not json');
    expect(settingsStorageKey('workflows')).toBe('cj:settings:workflows');
  });
});

describe('usePreferences survives a throwing localStorage (final review F5)', () => {
  let spy: ReturnType<typeof jest.spyOn>;
  beforeEach(() => {
    spy = jest.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('SecurityError: storage disabled');
    });
  });
  afterEach(() => spy.mockRestore());

  it('returns the defaults instead of crashing the tree', () => {
    const { result } = renderHook(() => usePreferences());
    expect(result.current).toEqual({ timezone: '', compactView: false, autoRefresh: true });
  });
});
