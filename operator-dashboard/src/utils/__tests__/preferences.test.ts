import { describe, it, expect, beforeEach } from '@jest/globals';
import { formatDate, formatDateTime, formatTime, getPreferences } from '../preferences';

const save = (prefs: Record<string, unknown>) =>
  localStorage.setItem('cj:settings:preferences', JSON.stringify(prefs));

describe('preferences consumers (#299)', () => {
  beforeEach(() => localStorage.clear());

  it('defaults: auto-refresh on, compact off, browser timezone', () => {
    expect(getPreferences()).toEqual({ timezone: '', compactView: false, autoRefresh: true });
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
    it('formatTime shows only the time of day in the saved timezone', () => {
      save({ timezone: 'America/Chicago', compactView: false, autoRefresh: true });
      expect(formatTime(instant)).toBe('9:30 PM');
      save({ timezone: 'Asia/Tokyo', compactView: false, autoRefresh: true });
      expect(formatTime(instant)).toBe('12:30 PM');
    });
    it('formatTime falls back to the browser zone when unset or invalid', () => {
      const browser = formatTime(instant);
      expect(browser).not.toMatch(/,/);
      save({ timezone: 'Not/AZone', compactView: false, autoRefresh: true });
      expect(formatTime(instant)).toBe(browser);
    });
    it('falls back to the browser zone when unset or invalid', () => {
      const browser = formatDate(instant);
      save({ timezone: 'Not/AZone', compactView: false, autoRefresh: true });
      expect(formatDate(instant)).toBe(browser);
    });
  });
});
