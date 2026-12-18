import {
  clearImagePostsRequest,
  imagePostsRequest,
  pendingImagePostsRequest,
} from '@/utils/imagePostsRequest';

const input = { projectId: 'p1', count: 2, captions: true, topics: ['a'] };

beforeEach(() => localStorage.clear());

describe('imagePostsRequest (Codex review of cbf2fe8)', () => {
  it('stores the request before it is sent and reuses its key after a reload', () => {
    const first = imagePostsRequest(input);
    expect(pendingImagePostsRequest('p1')).toEqual({ input, key: first.key });
    // A new page load reads the same entry: the retry replays instead of charging again.
    expect(imagePostsRequest(input).key).toBe(first.key);
  });

  it('gives a changed request a new key', () => {
    const first = imagePostsRequest(input);
    expect(imagePostsRequest({ ...input, count: 3 }).key).not.toBe(first.key);
  });

  it('is per project and cleared once resolved', () => {
    imagePostsRequest(input);
    expect(pendingImagePostsRequest('other')).toBeNull();
    clearImagePostsRequest('p1');
    expect(pendingImagePostsRequest('p1')).toBeNull();
  });

  it('ignores a corrupt entry', () => {
    localStorage.setItem('wizard_image_posts_v1:p1', '{not json');
    expect(pendingImagePostsRequest('p1')).toBeNull();
    localStorage.setItem('wizard_image_posts_v1:p1', JSON.stringify({ key: 5 }));
    expect(pendingImagePostsRequest('p1')).toBeNull();
    expect(imagePostsRequest(input).key).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
  });

  it('keeps the key in memory for retries when storage is unavailable (Codex review of 49ce613)', () => {
    const spy = jest.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('quota');
    });
    const first = imagePostsRequest(input);
    expect(first.key).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(imagePostsRequest(input).key).toBe(first.key);
    expect(pendingImagePostsRequest('p1')).toEqual({ input, key: first.key });
    clearImagePostsRequest('p1');
    expect(pendingImagePostsRequest('p1')).toBeNull();
    spy.mockRestore();
  });
});

describe('imagePostsRequest memory wins over stale storage (Codex review of 8d98ffd)', () => {
  beforeEach(() => {
    localStorage.clear();
    clearImagePostsRequest('p1');
  });

  it('retries a new request with its own key when overwriting an older stored one failed', () => {
    localStorage.setItem(
      'wizard_image_posts_v1:p1',
      JSON.stringify({ input: { ...input, count: 9 }, key: 'old-key-0001' }),
    );
    const spy = jest.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('quota');
    });
    const first = imagePostsRequest(input);
    expect(first.key).not.toBe('old-key-0001');
    expect(imagePostsRequest(input).key).toBe(first.key);
    expect(pendingImagePostsRequest('p1')?.key).toBe(first.key);
    spy.mockRestore();
  });

  it('stays cleared when removing the stored entry failed', () => {
    imagePostsRequest(input);
    const spy = jest.spyOn(Storage.prototype, 'removeItem').mockImplementation(() => {
      throw new Error('denied');
    });
    clearImagePostsRequest('p1');
    expect(pendingImagePostsRequest('p1')).toBeNull();
    spy.mockRestore();
  });
});

describe('imagePostsRequest sees other tabs when storage works (Codex review of fc69a45)', () => {
  beforeEach(() => {
    localStorage.clear();
    clearImagePostsRequest('p1');
  });

  it('a clear here does not hide a request another tab stores later', () => {
    imagePostsRequest(input);
    clearImagePostsRequest('p1');
    const other = { input: { ...input, count: 4 }, key: 'other-tab-key-1' };
    localStorage.setItem('wizard_image_posts_v1:p1', JSON.stringify(other)); // tab B
    expect(pendingImagePostsRequest('p1')).toEqual(other);
    expect(imagePostsRequest(other.input).key).toBe('other-tab-key-1');
  });

  it('reads a newer request another tab stored over ours', () => {
    imagePostsRequest(input);
    const other = { input, key: 'other-tab-key-2' };
    localStorage.setItem('wizard_image_posts_v1:p1', JSON.stringify(other));
    expect(imagePostsRequest(input).key).toBe('other-tab-key-2');
  });
});
