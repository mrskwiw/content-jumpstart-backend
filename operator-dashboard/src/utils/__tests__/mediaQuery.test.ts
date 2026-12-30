import { describe, it, expect, jest } from '@jest/globals';
import { onMediaQueryChange } from '../mediaQuery';

/** Codex review of 0af785ed: legacy MediaQueryList (Safari < 14, old WebViews). */
describe('onMediaQueryChange', () => {
  it('uses addEventListener when the browser has it', () => {
    const add = jest.fn();
    const remove = jest.fn();
    const cb = () => undefined;
    const stop = onMediaQueryChange({ addEventListener: add, removeEventListener: remove } as unknown as MediaQueryList, cb);
    expect(add).toHaveBeenCalledWith('change', cb);
    stop();
    expect(remove).toHaveBeenCalledWith('change', cb);
  });

  it('falls back to addListener/removeListener on a legacy MediaQueryList', () => {
    const addListener = jest.fn();
    const removeListener = jest.fn();
    const cb = () => undefined;
    const stop = onMediaQueryChange({ addListener, removeListener } as unknown as MediaQueryList, cb);
    expect(addListener).toHaveBeenCalledWith(cb);
    stop();
    expect(removeListener).toHaveBeenCalledWith(cb);
  });

  it('does nothing (and does not throw) when neither API exists', () => {
    const stop = onMediaQueryChange({} as MediaQueryList, () => undefined);
    expect(() => stop()).not.toThrow();
  });
});
