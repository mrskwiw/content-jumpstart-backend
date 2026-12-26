/**
 * readCsrfToken parses the readable `cj_csrf` cookie (AUTH-COOKIES spec §8.1).
 */
import { describe, it, expect, afterEach } from '@jest/globals';
import { readCsrfToken } from '../csrf';

/** Expire a cookie on the jsdom origin. */
function expire(name: string): void {
  document.cookie = `${name}=; path=/; expires=Thu, 01 Jan 1970 00:00:00 GMT`;
}

describe('readCsrfToken', () => {
  afterEach(() => {
    for (const name of ['cj_csrf', 'other', 'xcj_csrf']) expire(name);
  });

  it('returns null when the cookie is absent', () => {
    expect(readCsrfToken()).toBeNull();
  });

  it('reads cj_csrf among other cookies, without matching a longer name', () => {
    document.cookie = 'xcj_csrf=wrong; path=/';
    document.cookie = 'other=1; path=/';
    document.cookie = 'cj_csrf=tok-123_ABC; path=/';

    expect(readCsrfToken()).toBe('tok-123_ABC');
  });

  it('returns null for an empty value', () => {
    document.cookie = 'cj_csrf=; path=/';

    expect(readCsrfToken()).toBeNull();
  });
});
