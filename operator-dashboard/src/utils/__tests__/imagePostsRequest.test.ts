import {
  clearImagePostsRequest,
  freshImagePostsRequest,
  imagePostsRequest,
  pendingImagePostsRequests,
} from '@/utils/imagePostsRequest';

const PREFIX = 'wizard_image_posts_v2:p1:';
const input = { projectId: 'p1', count: 2, captions: true, topics: ['a'] };
const other = { ...input, count: 4 };
const records = () => Object.keys(localStorage).filter((k) => k.startsWith(PREFIX));
/** What another tab (or an earlier page load) leaves behind. */
const storeElsewhere = (suffix: string, value: unknown) =>
  localStorage.setItem(PREFIX + suffix, typeof value === 'string' ? value : JSON.stringify(value));

beforeEach(() => {
  // Resolve anything earlier tests left in this tab's memory, then start clean.
  for (const r of pendingImagePostsRequests('p1')) clearImagePostsRequest(r.input);
  localStorage.clear();
});

describe('imagePostsRequest: one record per request (Codex reviews of cbf2fe8 … 184b60e)', () => {
  it('stores the request before it is sent and reuses its key on retry', () => {
    const first = imagePostsRequest(input);
    expect(pendingImagePostsRequests('p1')).toEqual([{ input, key: first.key }]);
    expect(imagePostsRequest(input).key).toBe(first.key);
    expect(records()).toHaveLength(1);
  });

  it('keeps two requests in two records, each with its own key', () => {
    const a = imagePostsRequest(input);
    const b = imagePostsRequest(other);
    expect(a.key).not.toBe(b.key);
    expect(records()).toHaveLength(2);
    expect(imagePostsRequest(input).key).toBe(a.key);
  });

  it('clears only the resolved request', () => {
    const a = imagePostsRequest(input);
    imagePostsRequest(other);
    clearImagePostsRequest(other);
    expect(pendingImagePostsRequests('p1')).toEqual([{ input, key: a.key }]);
    clearImagePostsRequest(input);
    expect(pendingImagePostsRequests('p1')).toEqual([]);
    expect(records()).toEqual([]);
  });

  it('is per project', () => {
    imagePostsRequest(input);
    expect(pendingImagePostsRequests('other')).toEqual([]);
  });

  it('adopts the key a reload or another tab stored for the same request', () => {
    storeElsewhere('earlier', { input, key: 'stored-key-0001' });
    expect(imagePostsRequest(input).key).toBe('stored-key-0001');
  });

  it("never lets another tab's record replace the key this tab sent", () => {
    const mine = imagePostsRequest(input);
    storeElsewhere('tab-b', { input, key: 'other-tab-key-1' });
    expect(imagePostsRequest(input).key).toBe(mine.key);
  });

  it("another tab's requests and clears never touch our record", () => {
    const mine = imagePostsRequest(input);
    storeElsewhere('tab-b', { input: other, key: 'tab-b-key-0001' });
    expect(pendingImagePostsRequests('p1').map((r) => r.key).sort()).toEqual(
      [mine.key, 'tab-b-key-0001'].sort(),
    );
    clearImagePostsRequest(other);
    expect(pendingImagePostsRequests('p1').map((r) => r.key)).toContain(mine.key);
  });

  it('ignores corrupt records', () => {
    storeElsewhere('a', '{not json');
    storeElsewhere('b', ['a list']);
    storeElsewhere('c', { key: 5 });
    expect(pendingImagePostsRequests('p1')).toEqual([]);
    expect(imagePostsRequest(input).key).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
  });

  it("keeps this tab's key when storage refuses writes", () => {
    const spy = jest.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('quota');
    });
    const first = imagePostsRequest(input);
    expect(imagePostsRequest(input).key).toBe(first.key);
    expect(pendingImagePostsRequests('p1')).toEqual([{ input, key: first.key }]);
    clearImagePostsRequest(input);
    expect(pendingImagePostsRequests('p1')).toEqual([]);
    spy.mockRestore();
  });

  it('a failed clear does not bring the request back on this page', () => {
    imagePostsRequest(input);
    const spy = jest.spyOn(Storage.prototype, 'removeItem').mockImplementation(() => {
      throw new Error('denied');
    });
    clearImagePostsRequest(input);
    expect(pendingImagePostsRequests('p1')).toEqual([]);
    spy.mockRestore();
    // Sending the same request again after that is a new request with a new key.
    const again = imagePostsRequest(input);
    expect(pendingImagePostsRequests('p1')).toEqual([{ input, key: again.key }]);
  });
});

describe('imagePostsRequest names records by key (Codex review of 176bd56)', () => {
  beforeEach(() => {
    for (const r of pendingImagePostsRequests('p1')) clearImagePostsRequest(r.input, r.key);
    localStorage.clear();
  });

  it("two tabs sending the same input with different keys don't overwrite each other", () => {
    const mine = imagePostsRequest(input);
    // Tab B, which saw nothing stored yet, wrote its own key for the same input.
    storeElsewhere('tab-b-key-0002', { input, key: 'tab-b-key-0002' });
    imagePostsRequest(input); // our retry rewrites only our own record
    const keys = records().map((k) => JSON.parse(localStorage.getItem(k) ?? '{}').key);
    expect(keys.sort()).toEqual([mine.key, 'tab-b-key-0002'].sort());
    expect(records()).toContain(PREFIX + mine.key);
  });
});

describe('imagePostsRequest lists every unresolved key (Codex review of 2123627)', () => {
  beforeEach(() => {
    for (const r of pendingImagePostsRequests('p1')) clearImagePostsRequest(r.input, r.key);
    localStorage.clear();
  });

  it('lists same-input requests with different keys separately, and clears them separately', () => {
    const mine = imagePostsRequest(input);
    storeElsewhere('tab-b-key-0003', { input, key: 'tab-b-key-0003' });
    expect(pendingImagePostsRequests('p1').map((r) => r.key).sort()).toEqual([mine.key, 'tab-b-key-0003'].sort());
    clearImagePostsRequest(input, 'tab-b-key-0003');
    expect(pendingImagePostsRequests('p1').map((r) => r.key)).toEqual([mine.key]);
  });
});

describe('clearing another key keeps ours (Codex review of 299c5d3)', () => {
  beforeEach(() => {
    for (const r of pendingImagePostsRequests('p1')) clearImagePostsRequest(r.input, r.key);
    localStorage.clear();
  });

  it("resolving tab B's same-input request leaves this tab's key, even if storage lost ours", () => {
    const spy = jest.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('quota');
    });
    const mine = imagePostsRequest(input); // only in memory
    spy.mockRestore();
    storeElsewhere('tab-b-key-0004', { input, key: 'tab-b-key-0004' });
    clearImagePostsRequest(input, 'tab-b-key-0004');
    expect(pendingImagePostsRequests('p1').map((r) => r.key)).toEqual([mine.key]);
    expect(imagePostsRequest(input).key).toBe(mine.key);
  });
});

describe('imagePostsRequest: create-again choice persists with its request (fix round 1)', () => {
  it('stores allowDuplicate in the request record and keeps it on reuse', () => {
    const again = imagePostsRequest(input, true);
    expect(again.allowDuplicate).toBe(true);
    const stored = records().map((k) => JSON.parse(localStorage.getItem(k) ?? '{}'));
    expect(stored).toEqual([{ input, key: again.key, allowDuplicate: true }]);
    expect(imagePostsRequest(input).allowDuplicate).toBe(true);
    expect(pendingImagePostsRequests('p1')[0].allowDuplicate).toBe(true);
  });

  it('a fresh request after a resolved create-again carries no flag', () => {
    const again = imagePostsRequest(input, true);
    clearImagePostsRequest(input, again.key);
    const later = imagePostsRequest(other);
    expect(later.allowDuplicate).toBeUndefined();
    const sameInput = imagePostsRequest(input);
    expect(sameInput.allowDuplicate).toBeUndefined();
    expect(sameInput.key).not.toBe(again.key);
  });

  it('an old stored record without the field is not a create-again', () => {
    storeElsewhere('oldkey12345', { input, key: 'oldkey12345' });
    const [r] = pendingImagePostsRequests('p1');
    expect(r.allowDuplicate).not.toBe(true);
  });
});

describe('freshImagePostsRequest (BUGS #294)', () => {
  it("mints a new key even when another tab stored one for the same input", () => {
    storeElsewhere('tab-b', { input, key: 'other-tab-key-1' });
    const fresh = freshImagePostsRequest(input);
    expect(fresh.key).not.toBe('other-tab-key-1');
    expect(fresh.allowDuplicate).toBe(true);
    // This tab's later sends of the same input reuse the fresh key.
    expect(imagePostsRequest(input).key).toBe(fresh.key);
    // The other tab's record is untouched.
    expect(localStorage.getItem(PREFIX + 'tab-b')).not.toBeNull();
  });

  it('mints a new key even over this tab\'s own earlier request', () => {
    const first = imagePostsRequest(input);
    expect(freshImagePostsRequest(input).key).not.toBe(first.key);
  });
});
