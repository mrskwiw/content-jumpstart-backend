import { lastProjectActivity } from '../clientActivity';

describe('lastProjectActivity (BUGS #283)', () => {
  it('is the latest project creation or update', () => {
    expect(
      lastProjectActivity([
        { createdAt: '2026-11-01T00:00:00Z', updatedAt: null },
        { createdAt: '2026-11-05T00:00:00Z', updatedAt: '2026-12-01T00:00:00Z' },
      ])?.toISOString()
    ).toBe('2026-12-01T00:00:00.000Z');
  });

  it('is undefined for a client with no projects', () => {
    expect(lastProjectActivity([])).toBeUndefined();
  });
});
