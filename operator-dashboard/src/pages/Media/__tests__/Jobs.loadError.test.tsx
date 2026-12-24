/** Bug #341: a failed jobs load shows an error with Retry, never "No media jobs yet". */
import { render, screen, fireEvent } from '@testing-library/react';
import MediaJobs from '@/pages/Media/Jobs';
import { mediaApi } from '@/api/media';
import { renderWithProviders } from '@/test-utils';
import { serverError, rateLimited } from '@/__tests__/setup/httpErrors';

jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock('@/api/media', () => ({
  mediaApi: { jobs: jest.fn(), cancelRun: jest.fn(), retryRun: jest.fn(), assetUrl: jest.fn(), pipelines: jest.fn() },
}));
jest.mock('@/api/distribution', () => ({ distributionApi: { schedule: jest.fn() } }));

function renderPage() {
  const { wrapper } = renderWithProviders();
  render(<MediaJobs />, { wrapper });
}

describe('MediaJobs load failure (#341)', () => {
  beforeEach(() => {
    (mediaApi.pipelines as jest.Mock).mockResolvedValue({ pipelines: {}, availability: {}, image_credits: 0, dry_run: false });
  });

  it('500: shows the error and Retry, not the empty state; Retry reloads', async () => {
    (mediaApi.jobs as jest.Mock).mockRejectedValueOnce(serverError()).mockResolvedValue([]);
    renderPage();
    expect(await screen.findByRole('alert')).toHaveTextContent(/couldn't load your media jobs/i);
    expect(screen.queryByText(/No media jobs yet/i)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /retry/i }));
    expect(await screen.findByText(/No media jobs yet/i)).toBeInTheDocument();
  });

  it('429 with Retry-After: 30 says when to retry', async () => {
    (mediaApi.jobs as jest.Mock).mockRejectedValue(rateLimited(30));
    renderPage();
    expect(await screen.findByText(/try again in 30 seconds/i)).toBeInTheDocument();
    expect(screen.queryByText(/No media jobs yet/i)).not.toBeInTheDocument();
  });
});
