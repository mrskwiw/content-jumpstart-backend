import { act, render, screen, fireEvent, waitFor } from '@testing-library/react';
import MediaJobs from '@/pages/Media/Jobs';
import { mediaApi, MediaJob } from '@/api/media';
import { distributionApi } from '@/api/distribution';
import { renderWithProviders } from '@/test-utils';
import { toast } from 'sonner';

jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

jest.mock('@/api/media', () => ({
  mediaApi: {
    jobs: jest.fn(),
    cancelRun: jest.fn(),
    retryRun: jest.fn(),
    assetUrl: jest.fn(),
    pipelines: jest.fn(),
  },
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
    (mediaApi.pipelines as jest.Mock).mockResolvedValue({ pipelines: {}, availability: {}, image_credits: 0, dry_run: false });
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
    // Shown on the stage and, since the run has settled, in the run's Failed summary (issue-006).
    expect(screen.getAllByText(/isn't set up on this workspace/i).length).toBeGreaterThan(0);
  });

  it('maps a timeout to plain language instead of echoing the provider text', async () => {
    (mediaApi.jobs as jest.Mock).mockResolvedValue([job({ error_message: 'Render timed out' })]);
    renderPage();
    expect((await screen.findAllByText(/took too long/i)).length).toBeGreaterThan(0);
    expect(screen.queryByText('Render timed out')).not.toBeInTheDocument();
  });

  it('shows a fixed message for an unknown error, never the raw provider text (QA-1223 #342)', async () => {
    (mediaApi.jobs as jest.Mock).mockResolvedValue([
      job({ error_message: 'HeyGen 500: {"trace":"/srv/app/provider.py","request_id":"abc-123"}' }),
    ]);
    renderPage();
    expect(
      (await screen.findAllByText('This job failed. Try again, or contact support if it keeps failing.')).length,
    ).toBeGreaterThan(0);
    expect(screen.queryByText(/provider\.py|abc-123|HeyGen 500/)).not.toBeInTheDocument();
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

  it('says when to retry a rate-limited Send to queue (final review F3)', async () => {
    (distributionApi.schedule as jest.Mock).mockRejectedValue({ response: { status: 429, data: { error: { message: 'Rate limit exceeded', retry_after: 30 } } } });
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: /send to queue/i }));
    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(expect.stringMatching(/try again in 30 seconds/i)),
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

describe('MediaJobs: Retry and dry-run downloads (Bug #311)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    (mediaApi.retryRun as jest.Mock).mockResolvedValue({ run_id: 'run1', retried: 1 });
  });

  it.each(['failed', 'canceled'])('offers Retry on a %s run, once', async (status) => {
    (mediaApi.jobs as jest.Mock).mockResolvedValue([job({ status })]);
    renderPage();
    const retry = await screen.findByRole('button', { name: /retry/i });
    fireEvent.click(retry);
    fireEvent.click(retry);
    await waitFor(() => expect(mediaApi.retryRun).toHaveBeenCalledTimes(1));
    expect(mediaApi.retryRun).toHaveBeenCalledWith('run1');
  });

  it('shows no Retry while a stage is still running or when everything is done', async () => {
    (mediaApi.jobs as jest.Mock).mockResolvedValue([
      job({ id: 'a', status: 'failed' }),
      job({ id: 'b', stage_index: 1, status: 'processing' }),
    ]);
    renderPage();
    await screen.findAllByText('Talking Head');
    expect(screen.queryByRole('button', { name: /retry/i })).not.toBeInTheDocument();
  });

  it('shows the dry-run explanation (not a generic error) when Download has no file', async () => {
    (mediaApi.jobs as jest.Mock).mockResolvedValue([
      job({ status: 'done', output_asset_id: 'asset-1', error_message: undefined }),
    ]);
    (mediaApi.assetUrl as jest.Mock).mockRejectedValue({
      response: { status: 409, data: { detail: 'Dry run: no file was produced.' } },
    });
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: /download/i }));
    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(expect.stringMatching(/dry run: no file was produced/i)),
    );
  });
});

describe('MediaJobs: a finished run with a failed stage reads Failed (issue-006)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it('shows an aggregate Failed status with the first error, and no Cancel run', async () => {
    (mediaApi.jobs as jest.Mock).mockResolvedValue([
      job({ id: 'b', stage_index: 1, status: 'failed', error_message: 'Upstream stage a failed; pipeline cannot continue.' }),
      job({ id: 'a', stage_index: 0, status: 'failed', error_message: 'Render timed out' }),
    ]);
    renderPage();
    const summary = await screen.findByTestId('run-status-run1');
    expect(summary).toHaveTextContent(/failed/i);
    expect(summary).toHaveTextContent(/took too long/i);
    expect(screen.queryByRole('button', { name: /cancel run/i })).not.toBeInTheDocument();
  });

  it('does not say Failed while a stage is still active', async () => {
    (mediaApi.jobs as jest.Mock).mockResolvedValue([
      job({ id: 'a', status: 'failed', error_message: 'Render timed out' }),
      job({ id: 'b', stage_index: 1, status: 'awaiting_dependency', error_message: undefined }),
    ]);
    renderPage();
    await screen.findAllByText('Talking Head');
    expect(screen.queryByTestId('run-status-run1')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /cancel run/i })).toBeInTheDocument();
  });

  it('treats a submitting stage as active', async () => {
    (mediaApi.jobs as jest.Mock).mockResolvedValue([
      job({ id: 'a', status: 'failed', error_message: 'Render timed out' }),
      job({ id: 'b', stage_index: 1, status: 'submitting', error_message: undefined }),
    ]);
    renderPage();
    await screen.findAllByText('Talking Head');
    expect(screen.queryByTestId('run-status-run1')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /retry/i })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /cancel run/i })).toBeInTheDocument();
  });

  it('stops polling once every stage is terminal', async () => {
    (mediaApi.jobs as jest.Mock).mockResolvedValue([
      job({ id: 'a', status: 'failed', error_message: 'Render timed out' }),
      job({ id: 'b', stage_index: 1, status: 'failed', error_message: 'Upstream failed' }),
    ]);
    jest.useFakeTimers({ doNotFake: ['queueMicrotask', 'nextTick'] });
    try {
      renderPage();
      await screen.findByTestId('run-status-run1');
      const calls = (mediaApi.jobs as jest.Mock).mock.calls.length;
      await act(async () => {
        jest.advanceTimersByTime(20000);
      });
      expect((mediaApi.jobs as jest.Mock).mock.calls.length).toBe(calls);
    } finally {
      jest.useRealTimers();
    }
  });
});

describe('MediaJobs dry run and ordering (issue-040, issue-041)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it('hides Download on dry-run assets but keeps Send to queue', async () => {
    (mediaApi.pipelines as jest.Mock).mockResolvedValue({ pipelines: {}, availability: {}, image_credits: 0, dry_run: true });
    (mediaApi.jobs as jest.Mock).mockResolvedValue([
      job({ status: 'done', output_asset_id: 'asset-1', error_message: undefined }),
    ]);
    renderPage();
    expect(await screen.findByRole('button', { name: 'Send to queue' })).toBeInTheDocument();
    await waitFor(() => expect(mediaApi.pipelines).toHaveBeenCalled());
    expect(screen.queryByRole('button', { name: 'Download' })).not.toBeInTheDocument();
  });

  it('offers Download on real assets', async () => {
    (mediaApi.pipelines as jest.Mock).mockResolvedValue({ pipelines: {}, availability: {}, image_credits: 0, dry_run: false });
    (mediaApi.jobs as jest.Mock).mockResolvedValue([
      job({ status: 'done', output_asset_id: 'asset-1', error_message: undefined }),
    ]);
    renderPage();
    expect(await screen.findByRole('button', { name: 'Download' })).toBeInTheDocument();
  });

  it('humanizes statuses and stage kinds', async () => {
    (mediaApi.pipelines as jest.Mock).mockResolvedValue({ pipelines: {}, availability: {}, image_credits: 0, dry_run: false });
    (mediaApi.jobs as jest.Mock).mockResolvedValue([
      job({ id: 'a', kind: 'tts', status: 'processing', error_message: undefined }),
      job({ id: 'b', stage_index: 1, kind: 'gen_clip', status: 'awaiting_dependency', error_message: undefined }),
    ]);
    renderPage();
    expect(await screen.findByText('Awaiting dependency')).toBeInTheDocument();
    expect(screen.getByText('Processing')).toBeInTheDocument();
    expect(screen.getByText('Voiceover')).toBeInTheDocument();
    expect(screen.getByText('Video clip')).toBeInTheDocument();
    expect(screen.queryByText('awaiting_dependency')).not.toBeInTheDocument();
    expect(screen.queryByText('Tts')).not.toBeInTheDocument();
    expect(screen.queryByText('Gen Clip')).not.toBeInTheDocument();
  });

  it('lists the newest run first', async () => {
    (mediaApi.pipelines as jest.Mock).mockResolvedValue({ pipelines: {}, availability: {}, image_credits: 0, dry_run: false });
    (mediaApi.jobs as jest.Mock).mockResolvedValue([
      job({ id: 'old', pipeline_run_id: 'runOld', pipeline: 'voiceover', created_at: '2026-12-01T10:00:00Z', status: 'done', error_message: undefined }),
      job({ id: 'new', pipeline_run_id: 'runNew', pipeline: 'talking_head', created_at: '2026-12-20T10:00:00Z', status: 'done', error_message: undefined }),
    ]);
    renderPage();
    await screen.findAllByText('Talking Head');
    const titles = screen.getAllByRole('heading').map((h) => h.textContent ?? '');
    const iNew = titles.findIndex((t) => t.includes('Talking Head'));
    const iOld = titles.findIndex((t) => t.includes('Voiceover'));
    expect(iNew).toBeGreaterThanOrEqual(0);
    expect(iNew).toBeLessThan(iOld);
  });
});

describe('MediaJobs Cancel run (#341)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    (mediaApi.pipelines as jest.Mock).mockResolvedValue({ pipelines: {}, availability: {}, image_credits: 0, dry_run: false });
    (mediaApi.jobs as jest.Mock).mockResolvedValue([job({ status: 'submitting', error_message: undefined })]);
  });

  const confirmButton = async () => {
    const dialog = await screen.findByRole('dialog');
    return Array.from(dialog.querySelectorAll('button')).find((b) => /cancel (the )?run/i.test(b.textContent ?? '') && !/keep/i.test(b.textContent ?? ''))!;
  };

  it('asks before cancelling, cancels once on a double-click, and toasts', async () => {
    (mediaApi.cancelRun as jest.Mock).mockImplementation(() => new Promise((r) => setTimeout(() => r({}), 50)));
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: /cancel run/i }));
    expect(mediaApi.cancelRun).not.toHaveBeenCalled();
    const btn = await confirmButton();
    fireEvent.click(btn);
    fireEvent.click(btn);
    await waitFor(() => expect(mediaApi.cancelRun).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(toast.success).toHaveBeenCalled());
  });

  it('keeping the run sends nothing', async () => {
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: /cancel run/i }));
    await confirmButton();
    fireEvent.click(screen.getByRole('button', { name: /keep running/i }));
    expect(mediaApi.cancelRun).not.toHaveBeenCalled();
  });

  it('a 500 toasts a friendly error', async () => {
    (mediaApi.cancelRun as jest.Mock).mockRejectedValue({ response: { status: 500, data: {} } });
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: /cancel run/i }));
    fireEvent.click(await confirmButton());
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
  });
});
