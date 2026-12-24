import { describe, it, expect } from '@jest/globals';
import { publishFailureText } from '../platformLabels';

describe('publishFailureText', () => {
  it('uses the display name and a fixed next step', () => {
    expect(publishFailureText('twitter')).toBe(
      'Publishing failed on Twitter / X. Check the connection in Settings \u2192 Connections and try again.',
    );
  });
  it('falls back to the raw platform key', () => {
    expect(publishFailureText('stub')).toMatch(/^Publishing failed on stub\./);
  });
});
