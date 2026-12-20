import { describe, it, expect, beforeEach } from '@jest/globals';
import { autoRefreshInterval, formatDate, formatDateTime, getPreferences } from '../preferences';

const save = (prefs: Record<string, unknown>) =>
  localStorage.setItem('cj:settings:preferences', JSON.stringify(prefs));

describe('preferences consumers (#299)', () => {
  beforeEach(() => localStorage.clear());

  it('defaults: auto-refresh on, compact off, browser timezone', () => {
    expect(getPreferences()).toEqual({ timezone: '', compactView: false, autoRefresh: true });
  });

  describe('autoRefreshInterval', () => {
    it('keeps the interval while auto-refresh is on', () => {
      expect(autoRefreshInterval(30000)()).toBe(30000);
    });
    it('disables polling when saved auto-refresh is off, without remounting', () => {
      const interval = autoRefreshInterval(30000);
      save({ timezone: '', compactView: false, autoRefresh: false });
      expect(interval()).toBe(false);
    });
  });

  describe('date formatting', () => {
    const instant = '2026-12-19T03:30:00Z';
    it('formats in the saved timezone', () => {
      save({ timezone: 'America/Chicago', compactView: false, autoRefresh: true });
      expect(formatDate(instant)).toBe('Dec 18, 2026');
      expect(formatDateTime(instant)).toContain('9:30 PM');
      save({ timezone: 'Asia/Tokyo', compactView: false, autoRefresh: true });
      expect(formatDate(instant)).toBe('Dec 19, 2026');
      expect(formatDateTime(instant)).toContain('12:30 PM');
    });
    it('falls back to the browser zone when unset or invalid', () => {
      const browser = formatDate(instant);
      save({ timezone: 'Not/AZone', compactView: false, autoRefresh: true });
      expect(formatDate(instant)).toBe(browser);
    });
  });
});
