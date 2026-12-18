import {
  clearImagePostsRequest,
  imagePostsRequest,
  pendingImagePostsRequests,
} from '@/utils/imagePostsRequest';

const STORE = 'wizard_image_posts_v2:p1';
const input = { projectId: 'p1', count: 2, captions: true, topics: ['a'] };
const other = { ...input, count: 4 };

beforeEach(() => {
  localStorage.clear();
  // Resolve anything earlier tests left in this tab's memory.
  for (const r of pendingImagePostsRequests('p1')) clearImagePostsRequest(r.input);
  localStorage.clear();
});

describe('imagePostsRequest: one entry per request (Codex reviews of cbf2fe8 … 2facc78)', () => {
  it('stores the request before it is sent and reuses its key on retry', () => {
    const first = imagePostsRequest(input);
    expect(pendingImagePostsRequests('p1')).toEqual([{ input, key: first.key }]);
    expect(imagePostsRequest(input).key).toBe(first.key);
    expect(JSON.parse(localStorage.getItem(STORE) ?? '{}')).not.toEqual({});
  });

  it('keeps two different requests side by side, each with its own key', () => {
    const a = imagePostsRequest(input);
    const b = imagePostsRequest(other);
    expect(a.key).not.toBe(b.key);
    expect(pendingImagePostsRequests('p1').map((r) => r.key).sort()).toEqual([a.key, b.key].sort());
    // Retrying the first after the second still sends the first's key.
    expect(imagePostsRequest(input).key).toBe(a.key);
  });

  it('clears only the resolved request', () => {
    const a = imagePostsRequest(input);
    imagePostsRequest(other);
    clearImagePostsRequest(other);
    expect(pendingImagePostsRequests('p1')).toEqual([{ input, key: a.key }]);
    clearImagePostsRequest(input);
    expect(pendingImagePostsRequests('p1')).toEqual([]);
    expect(localStorage.getItem(STORE)).toBeNull();
  });

  it('is per project', () => {
    imagePostsRequest(input);
    expect(pendingImagePostsRequests('other')).toEqual([]);
  });

  it('adopts a key another tab (or an earlier page load) stored for the same request', () => {
    localStorage.setItem(
      STORE,
      JSON.stringify({ [JSON.stringify({ ...input })]: { input, key: 'stored-key-0001' } }),
    );
    expect(imagePostsRequest(input).key).toBe('stored-key-0001');
  });

  it("never lets another tab's entry replace the key this tab sent", () => {
    const mine = imagePostsRequest(input);
    // Another tab rewrites storage with a different key for the same request.
    const sig = Object.keys(JSON.parse(localStorage.getItem(STORE) ?? '{}'))[0];
    localStorage.setItem(STORE, JSON.stringify({ [sig]: { input, key: 'other-tab-key-1' } }));
    expect(imagePostsRequest(input).key).toBe(mine.key);
  });

  it("another tab's new request for the project doesn't touch ours", () => {
    const mine = imagePostsRequest(input);
    const stored = JSON.parse(localStorage.getItem(STORE) ?? '{}');
    stored['tab-b'] = { input: other, key: 'tab-b-key-0001' };
    localStorage.setItem(STORE, JSON.stringify(stored));
    expect(imagePostsRequest(input).key).toBe(mine.key);
    expect(pendingImagePostsRequests('p1').map((r) => r.key).sort()).toEqual(
      [mine.key, 'tab-b-key-0001'].sort(),
    );
  });

  it('ignores corrupt storage', () => {
    localStorage.setItem(STORE, '{not json');
    expect(pendingImagePostsRequests('p1')).toEqual([]);
    localStorage.setItem(STORE, JSON.stringify(['a list']));
    expect(pendingImagePostsRequests('p1')).toEqual([]);
    localStorage.setItem(STORE, JSON.stringify({ x: { key: 5 } }));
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
});
