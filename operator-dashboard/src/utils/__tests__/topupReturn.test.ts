import { describe, it, expect, beforeEach } from '@jest/globals';
import { clearTopupReturn, readTopupReturn, rememberTopupCheckout, TOPUP_CONFIRM_FOR_MS, TOPUP_KEEP_FOR_MS } from '../topupReturn';

/** BUGS #371: what the browser remembers between paying and the credits arriving. */
describe('topupReturn', () => {
  beforeEach(() => {
    window.sessionStorage.clear();
    window.history.pushState({}, '', '/dashboard/settings?tab=credits');
  });

  it('is nothing until the buyer comes back paid', () => {
    rememberTopupCheckout(5);
    expect(readTopupReturn()).toBeNull();
  });

  it('survives a redirect away from the success URL, and a refresh while still processing', () => {
    rememberTopupCheckout(0);
    window.history.pushState({}, '', '/dashboard/settings?tab=credits&checkout=success');
    const expected = { baseline: 0, until: 1_000 + TOPUP_CONFIRM_FOR_MS };
    expect(readTopupReturn(1_000)).toEqual(expected);
    window.history.pushState({}, '', '/subscribe');
    expect(readTopupReturn(2_000)).toEqual(expected);
    expect(readTopupReturn(expected.until + 1)).toEqual(expected); // late, not forgotten
    expect(readTopupReturn(expected.until + TOPUP_KEEP_FOR_MS)).toBeNull();
    expect(window.sessionStorage.length).toBe(0);
  });

  it('is dropped on a cancelled checkout, on request, or when unreadable', () => {
    rememberTopupCheckout(undefined);
    window.history.pushState({}, '', '/dashboard/settings?checkout=cancelled');
    expect(readTopupReturn()).toBeNull();
    expect(window.sessionStorage.length).toBe(0);

    rememberTopupCheckout(1);
    clearTopupReturn();
    expect(window.sessionStorage.length).toBe(0);

    window.sessionStorage.setItem('cj.topup.return', '{nope');
    expect(readTopupReturn()).toBeNull();
  });
});
