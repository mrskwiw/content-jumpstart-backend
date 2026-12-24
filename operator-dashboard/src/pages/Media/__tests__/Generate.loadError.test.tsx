/** Bug #341: a failed pipelines load is an error + Retry; "Coming soon" only when the API says so. */
import { render, screen, fireEvent } from '@testing-library/react';
import MediaGenerate from '@/pages/Media/Generate';
import { mediaApi } from '@/api/media';
import { renderWithProviders } from '@/test-utils';
import { serverError, rateLimited } from '@/__tests__/setup/httpErrors';

jest.mock('@/api/media', () => ({ mediaApi: { pipelines: jest.fn(), generate: jest.fn() } }));
const pipelines = mediaApi.pipelines as jest.Mock;

const NAMES = ['gen_image', 'talking_head', 'cinematic', 'audio_only', 'audio_clean', 'audio_master', 'dub'];
const okInfo = {
  pipelines: {}, image_credits: 10, dry_run: false,
  availability: Object.fromEntries(NAMES.map((n) => [n, { available: n === 'audio_only', reason: n === 'audio_only' ? null : 'Not set up' }])),
};

function renderPage() {
  const { wrapper } = renderWithProviders();
  render(<MediaGenerate />, { wrapper });
}

describe('MediaGenerate pipelines load failure (#341)', () => {
  beforeEach(() => jest.clearAllMocks());

  it('500: error + Retry, no "Coming soon" anywhere; Retry loads the real availability', async () => {
    pipelines.mockRejectedValueOnce(serverError()).mockResolvedValue(okInfo);
    renderPage();
    expect(await screen.findByText(/couldn't load media generation options/i)).toBeInTheDocument();
    expect(screen.queryByText(/coming soon/i)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /retry/i }));
    expect(await screen.findByRole('button', { name: /estimate cost/i })).toBeEnabled();
  });

  it('429 with Retry-After: 30 says when to retry', async () => {
    pipelines.mockRejectedValue(rateLimited(30));
    renderPage();
    expect(await screen.findByText(/try again in 30 seconds/i)).toBeInTheDocument();
    expect(screen.queryByText(/coming soon/i)).not.toBeInTheDocument();
  });

  it('keeps "Coming soon" when the API itself says nothing is available', async () => {
    pipelines.mockResolvedValue({ ...okInfo, availability: Object.fromEntries(NAMES.map((n) => [n, { available: false, reason: 'Not set up' }])) });
    renderPage();
    expect((await screen.findAllByText(/coming soon/i)).length).toBeGreaterThan(0);
  });
});
