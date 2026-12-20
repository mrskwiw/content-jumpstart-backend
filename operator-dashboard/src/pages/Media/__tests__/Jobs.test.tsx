import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import MediaJobs from '@/pages/Media/Jobs';
import { mediaApi, MediaJob } from '@/api/media';
import { distributionApi } from '@/api/distribution';
import { renderWithProviders } from '@/test-utils';

jest.mock('@/api/media', () => ({
  mediaApi: { jobs: jest.fn(), cancelRun: jest.fn(), assetUrl: jest.fn() },
}));
jest.mock('@/api/distribution', () => ({ distributionApi: { schedule: jest.fn() } }));

const job = (over: Partial<MediaJob>): MediaJob => ({
  id: 'j1',
  pipeline: 'talking_head',
  pipeline_run_id: 'run1',
  stage_index: 0,
  kind: 'talking_head',
  provider: 'heygen',
  status: 'failed',
  cost_cents: 0,
  retry_count: 0,
  created_at: '2026-12-19T15:30:00Z',
  error_message: 'HEYGEN_API_KEY is not set',
  ...over,
});

function renderPage() {
  const { wrapper } = renderWithProviders();
  render(<MediaJobs />, { wrapper });
}

describe('MediaJobs display (Bug #307)', () => {
  beforeEach(() => {
    (mediaApi.jobs as jest.Mock).mockResolvedValue([job({})]);
  });

  it('humanises the kind and pipeline instead of showing raw enums', async () => {
    renderPage();
    expect((await screen.findAllByText('Talking Head')).length).toBeGreaterThan(0);
    expect(screen.queryByText('talking_head')).not.toBeInTheDocument();
  });

  it('shows the created time', async () => {
    renderPage();
    expect(await screen.findByText(/created/i)).toBeInTheDocument();
    expect(screen.getByText(/2026/)).toBeInTheDocument();
  });

  it('replaces raw env-var errors with a friendly provider-missing message', async () => {
    renderPage();
    await screen.findAllByText('Talking Head');
    expect(screen.queryByText(/HEYGEN_API_KEY/)).not.toBeInTheDocument();
    expect(screen.getByText(/isn't set up on this workspace/i)).toBeInTheDocument();
  });

  it('keeps other error messages as-is', async () => {
    (mediaApi.jobs as jest.Mock).mockResolvedValue([job({ error_message: 'Render timed out' })]);
    renderPage();
    expect(await screen.findByText('Render timed out')).toBeInTheDocument();
  });
});

describe('MediaJobs: Send to queue saves a real draft (BUGS #308/#309)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    (mediaApi.jobs as jest.Mock).mockResolvedValue([
      job({ status: 'done', output_asset_id: 'asset-1', error_message: undefined }),
    ]);
    (distributionApi.schedule as jest.Mock).mockResolvedValue({ id: 'sp1', status: 'draft' });
  });

  it('schedules a draft with an idempotency key, once, on a double click', async () => {
    renderPage();
    const button = await screen.findByRole('button', { name: /send to queue/i });
    fireEvent.click(button);
    fireEvent.click(button);
    await waitFor(() => expect(distributionApi.schedule).toHaveBeenCalledTimes(1));
    expect(distributionApi.schedule).toHaveBeenCalledWith(
      expect.objectContaining({
        draft: true,
        media_url: 'media-asset://asset-1',
        idempotency_key: expect.stringMatching(/^[A-Za-z0-9_-]{8,64}$/),
      }),
    );
  });

  it('reuses the same scheduled_for when the same asset is retried', async () => {
    jest.useFakeTimers({ doNotFake: ['setTimeout', 'setInterval', 'queueMicrotask', 'nextTick'] });
    jest.setSystemTime(new Date('2026-12-20T10:00:00Z'));
    (distributionApi.schedule as jest.Mock).mockRejectedValueOnce(new Error('down'));
    renderPage();
    const button = await screen.findByRole('button', { name: /send to queue/i });
    fireEvent.click(button);
    await waitFor(() => expect(distributionApi.schedule).toHaveBeenCalledTimes(1));
    jest.setSystemTime(new Date('2026-12-20T10:05:00Z'));
    await waitFor(() => expect(screen.getByRole('button', { name: /send to queue/i })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: /send to queue/i }));
    await waitFor(() => expect(distributionApi.schedule).toHaveBeenCalledTimes(2));
    const [first, second] = (distributionApi.schedule as jest.Mock).mock.calls.map(
      ([b]) => b.scheduled_for,
    );
    expect(first).toBe(second);
    jest.useRealTimers();
  });
});
