/**
 * MEDIA-WIZARD-02: GenerationPanel makes image posts after the text run (or alone).
 */
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { GenerationPanel } from '../GenerationPanel';
import { generatorApi } from '@/api/generator';
import { runsApi } from '@/api/runs';
import { creditsApi } from '@/api/credits';
import { mediaApi } from '@/api/media';
import { renderWithProviders } from '@/test-utils';

jest.mock('@/api/generator', () => ({ generatorApi: { generateAll: jest.fn() } }));
jest.mock('@/api/runs', () => ({ runsApi: { get: jest.fn() } }));
jest.mock('@/api/credits', () => ({ creditsApi: { getBalance: jest.fn() } }));
jest.mock('@/api/media', () => ({ mediaApi: { createImagePosts: jest.fn() } }));
jest.mock('@/components/costs', () => ({ TokenUsageDisplay: () => null }));

const generateAll = generatorApi.generateAll as jest.Mock;
const getRun = runsApi.get as jest.Mock;
const balance = creditsApi.getBalance as jest.Mock;
const createImagePosts = mediaApi.createImagePosts as jest.Mock;

const created = {
  run: { id: 'img-run', project_id: 'proj-1', status: 'succeeded' },
  post_ids: ['i1', 'i2'],
  captions_written: 2,
  credits_charged: 10,
  replayed: false,
};

function renderPanel(props: Partial<React.ComponentProps<typeof GenerationPanel>> = {}) {
  const onStarted = jest.fn();
  const { wrapper } = renderWithProviders();
  render(
    <GenerationPanel
      projectId="proj-1"
      clientId="cl-1"
      targetPlatform="instagram"
      imagePosts={{ count: 2, captions: true }}
      onStarted={onStarted}
      {...props}
    />,
    { wrapper },
  );
  return onStarted;
}

beforeEach(() => {
  jest.clearAllMocks();
  balance.mockResolvedValue({ balance: 500 });
  generateAll.mockResolvedValue({ id: 'text-run', status: 'pending' });
  getRun.mockImplementation(async (id: string) =>
    id === 'img-run' ? { id, status: 'succeeded' } : { id, status: 'succeeded' },
  );
  createImagePosts.mockResolvedValue(created);
});

const generateButton = () => screen.getByRole('button', { name: /generate all/i });

describe('GenerationPanel image posts (MEDIA-WIZARD-02)', () => {
  it('prices text posts plus AI captions, and says images come later', async () => {
    renderPanel({ templateQuantities: { 1: 4 } });
    expect(await screen.findByText(/30 credits/)).toBeInTheDocument();
    expect(screen.getByText(/2 image posts · captions 2 × 5/i)).toBeInTheDocument();
    expect(screen.getByText(/images are charged in the visuals step/i)).toBeInTheDocument();
  });

  it('blocks generation when the balance cannot cover text plus captions', async () => {
    balance.mockResolvedValue({ balance: 25 });
    renderPanel({ templateQuantities: { 1: 4 } });
    await waitFor(() => expect(generateButton()).toBeDisabled());
  });

  it('with image posts only, creates them straight away and reports their run', async () => {
    const onStarted = renderPanel({ templateQuantities: {} });
    await waitFor(() => expect(generateButton()).toBeEnabled());
    fireEvent.click(generateButton());
    await waitFor(() =>
      expect(onStarted).toHaveBeenCalledWith(expect.objectContaining({ id: 'img-run', projectId: 'proj-1', status: 'succeeded' })),
    );
    expect(generateAll).not.toHaveBeenCalled();
    // The run comes from the create response: nothing can fail after the posts exist.
    expect(getRun).not.toHaveBeenCalledWith('img-run');
    const [input, key] = createImagePosts.mock.calls[0];
    expect(input).toEqual({ projectId: 'proj-1', count: 2, captions: true, topics: [] });
    expect(typeof key).toBe('string');
  });

  it('creates image posts only after the text run succeeds', async () => {
    const onStarted = renderPanel({ templateQuantities: { 1: 3 }, customTopics: ['harbours'] });
    await waitFor(() => expect(generateButton()).toBeEnabled());
    fireEvent.click(generateButton());
    await waitFor(() => expect(onStarted).toHaveBeenCalledWith({ id: 'text-run', status: 'succeeded' }));
    expect(generateAll).toHaveBeenCalled();
    expect(createImagePosts).toHaveBeenCalledTimes(1);
    expect(createImagePosts.mock.calls[0][0]).toEqual({
      projectId: 'proj-1',
      count: 2,
      captions: true,
      topics: ['harbours'],
    });
    // The text run's result reached the parent only after the image posts existed.
    expect(createImagePosts.mock.invocationCallOrder[0]).toBeLessThan(onStarted.mock.invocationCallOrder[0]);
  });

  it('makes no image posts when the text run fails', async () => {
    getRun.mockResolvedValue({ id: 'text-run', status: 'failed' });
    const onStarted = renderPanel({ templateQuantities: { 1: 3 } });
    await waitFor(() => expect(generateButton()).toBeEnabled());
    fireEvent.click(generateButton());
    await waitFor(() => expect(onStarted).toHaveBeenCalledWith({ id: 'text-run', status: 'failed' }));
    expect(createImagePosts).not.toHaveBeenCalled();
  });

  it('on failure shows the error and retries with the same key', async () => {
    createImagePosts
      .mockRejectedValueOnce({ response: { status: 502, data: { detail: 'Writer unreadable' } } })
      .mockResolvedValueOnce(created);
    const onStarted = renderPanel({ templateQuantities: {} });
    await waitFor(() => expect(generateButton()).toBeEnabled());
    fireEvent.click(generateButton());
    expect(await screen.findByText(/writer unreadable/i)).toBeInTheDocument();
    expect(onStarted).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: /retry image posts/i }));
    await waitFor(() => expect(onStarted).toHaveBeenCalled());
    expect(createImagePosts.mock.calls[1][1]).toBe(createImagePosts.mock.calls[0][1]);
  });

  it('says what a 402 means', async () => {
    createImagePosts.mockRejectedValueOnce({ response: { status: 402, data: { detail: 'Insufficient credits' } } });
    renderPanel({ templateQuantities: {} });
    await waitFor(() => expect(generateButton()).toBeEnabled());
    fireEvent.click(generateButton());
    expect(await screen.findByText(/not enough credits/i)).toBeInTheDocument();
  });
});

const storedRecords = () => Object.keys(localStorage).filter((k) => k.startsWith('wizard_image_posts_v2:proj-1:'));

describe('GenerationPanel image-post key survives a reload (Codex review of cbf2fe8)', () => {
  beforeEach(() => localStorage.clear());

  it('persists the request before sending, reuses its key after a remount, clears it on success', async () => {
    createImagePosts.mockRejectedValueOnce({ message: 'Network Error' });
    renderPanel({ templateQuantities: {} });
    await waitFor(() => expect(generateButton()).toBeEnabled());
    fireEvent.click(generateButton());
    await screen.findByText(/network error/i);
    const firstKey = createImagePosts.mock.calls[0][1];
    expect(storedRecords().map((k) => localStorage.getItem(k)).join()).toContain(firstKey);

    // "Reload": a fresh panel for the same request sends the same key.
    document.body.innerHTML = '';
    const onStarted = renderPanel({ templateQuantities: {} });
    await waitFor(() => expect(generateButton()).toBeEnabled());
    fireEvent.click(generateButton());
    await waitFor(() => expect(onStarted).toHaveBeenCalled());
    expect(createImagePosts.mock.calls[1][1]).toBe(firstKey);
    expect(storedRecords()).toEqual([]);
  });
});
