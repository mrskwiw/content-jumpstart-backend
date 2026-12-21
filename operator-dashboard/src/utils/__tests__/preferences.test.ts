import { describe, it, expect, beforeEach } from '@jest/globals';
import {
  formatDate,
  formatDateTime,
  formatTime,
  fromZonedInput,
  getPreferences,
  toZonedInput,
} from '../preferences';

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

  describe('invalid dates (final review F5)', () => {
    it('renders an em dash instead of throwing RangeError', () => {
      expect(formatDateTime('not a date')).toBe('—');
      expect(formatDate('')).toBe('—');
      expect(formatTime(Number.NaN)).toBe('—');
      save({ timezone: 'Asia/Tokyo', compactView: false, autoRefresh: true });
      expect(formatDateTime('garbage')).toBe('—');
    });
  });

  describe('wall-clock input in the preferred zone (final review F4)', () => {
    it('shows a stored instant as wall-clock time in the given zone', () => {
      expect(toZonedInput('2026-12-20T00:00:00Z', 'Asia/Tokyo')).toBe('2026-12-20T09:00');
      expect(toZonedInput('2026-12-20T03:30:00Z', 'America/Chicago')).toBe('2026-12-19T21:30');
      expect(toZonedInput('garbage', 'Asia/Tokyo')).toBe('');
    });

    it('converts wall-clock time in the given zone back to the same UTC instant', () => {
      expect(fromZonedInput('2026-12-20T09:00', 'Asia/Tokyo')).toBe('2026-12-20T00:00:00.000Z');
      expect(fromZonedInput('2026-12-19T21:30', 'America/Chicago')).toBe('2026-12-20T03:30:00.000Z');
      // Across a DST boundary (CDT is UTC-5 in July).
      expect(fromZonedInput('2026-07-04T09:00', 'America/Chicago')).toBe('2026-07-04T14:00:00.000Z');
      expect(fromZonedInput('', 'Asia/Tokyo')).toBeNull();
      expect(fromZonedInput('nonsense', 'Asia/Tokyo')).toBeNull();
    });

    it('defaults to the saved preferred zone', () => {
      save({ timezone: 'Asia/Tokyo', compactView: false, autoRefresh: true });
      expect(toZonedInput('2026-12-20T00:00:00Z')).toBe('2026-12-20T09:00');
      expect(fromZonedInput('2026-12-20T09:00')).toBe('2026-12-20T00:00:00.000Z');
    });

    it('falls back to the browser zone for an invalid saved zone', () => {
      const local = new Date(2026, 11, 20, 9, 5);
      save({ timezone: 'Not/AZone', compactView: false, autoRefresh: true });
      expect(toZonedInput(local.toISOString())).toBe('2026-12-20T09:05');
      expect(fromZonedInput('2026-12-20T09:05')).toBe(local.toISOString());
    });
  });
});
