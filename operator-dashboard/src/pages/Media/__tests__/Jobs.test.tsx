import { render, screen } from '@testing-library/react';
import MediaJobs from '@/pages/Media/Jobs';
import { mediaApi, MediaJob } from '@/api/media';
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
