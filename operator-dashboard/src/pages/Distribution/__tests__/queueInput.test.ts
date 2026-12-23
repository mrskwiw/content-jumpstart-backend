import { describe, it, expect } from '@jest/globals';
import {
  charCount,
  isPastLocalTime,
  isValidMediaUrl,
  PAST_GRACE_MS,
  toLocalInput,
} from '../queueInput';

describe('queueInput', () => {
  it('counts an emoji as one character, like the server', () => {
    expect(charCount('a😀b')).toBe(3);
  });

  it('accepts empty, http(s) and media-asset references', () => {
    for (const ok of ['', '  ', 'https://example.com/a.png', 'http://x.io/p', 'media-asset://abc']) {
      expect(isValidMediaUrl(ok)).toBe(true);
    }
  });

  it('refuses javascript:, bare phrases, spaces and other schemes', () => {
    for (const bad of [
      'not a url javascript:alert(1)',
      'javascript:alert(1)',
      'ftp://x/y.png',
      '//x/y',
      'https://',
      'media-asset://',
      'https://a b.com',
    ]) {
      expect(isValidMediaUrl(bad)).toBe(false);
    }
  });

  it('treats a time as past only beyond the clock-skew allowance', () => {
    const now = new Date('2026-12-20T12:00:00').getTime();
    expect(isPastLocalTime('', now)).toBe(false);
    expect(isPastLocalTime('2026-12-20T12:00', now)).toBe(false);
    expect(isPastLocalTime('2026-12-20T10:00', now)).toBe(true);
    expect(isPastLocalTime('2026-12-21T10:00', now)).toBe(false);
    expect(PAST_GRACE_MS).toBe(60_000);
  });

  it('round-trips an ISO time into a datetime-local value', () => {
    const iso = new Date(2026, 11, 20, 9, 5).toISOString();
    expect(toLocalInput(iso)).toBe('2026-12-20T09:05');
    expect(toLocalInput('garbage')).toBe('');
  });
});
