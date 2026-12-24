/** Bug #341: Add visual with a failing pipeline check is an error + Retry, never "coming soon" / endless "Checking". */
import { render, screen, fireEvent } from '@testing-library/react';
import { VisualComposer, type ComposerPost } from '@/components/media/VisualComposer';
import { mediaApi } from '@/api/media';
import { creditsApi } from '@/api/credits';
import { renderWithProviders } from '@/test-utils';
import { serverError, rateLimited } from '@/__tests__/setup/httpErrors';

jest.mock('@/api/media', () => ({
  TERMINAL_JOB_STATUSES: ['done', 'failed', 'canceled'],
  mediaApi: { pipelines: jest.fn(), visualPrompts: jest.fn(), createVisuals: jest.fn(), visualStatus: jest.fn(), setPostVisual: jest.fn() },
}));
jest.mock('@/api/credits', () => ({ creditsApi: { getBalance: jest.fn() } }));
jest.mock('@/api/posts', () => ({ postsApi: { updateAltText: jest.fn() } }));

const m = mediaApi as jest.Mocked<typeof mediaApi>;
const POSTS: ComposerPost[] = [{ id: 'p1', content: 'Lighthouses keep ships safe.', targetPlatform: 'linkedin' }];

function renderComposer() {
  const { wrapper } = renderWithProviders();
  return render(<VisualComposer posts={POSTS} />, { wrapper });
}

describe('VisualComposer pipeline check failure (#341)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    (creditsApi.getBalance as jest.Mock).mockResolvedValue({ balance: 100 });
    m.visualStatus.mockResolvedValue([]);
  });

  it('500: error + Retry, not "coming soon" or "Checking"; Retry shows the composer', async () => {
    m.pipelines.mockRejectedValueOnce(serverError()).mockResolvedValue({
      pipelines: {}, image_credits: 10, availability: { gen_image: { available: true, reason: null } },
    });
    renderComposer();
    expect(await screen.findByText(/couldn't check image generation/i)).toBeInTheDocument();
    expect(screen.queryByText(/coming soon/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/checking image generation/i)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /retry/i }));
    expect(await screen.findByRole('button', { name: /write image prompts/i })).toBeInTheDocument();
  });

  it('429 with Retry-After: 30 says when to retry, not "coming soon"', async () => {
    m.pipelines.mockRejectedValue(rateLimited(30));
    renderComposer();
    expect(await screen.findByText(/try again in 30 seconds/i)).toBeInTheDocument();
    expect(screen.queryByText(/coming soon/i)).not.toBeInTheDocument();
  });

  it('still says "coming soon" when the API reports images unavailable', async () => {
    m.pipelines.mockResolvedValue({ pipelines: {}, image_credits: 10, availability: { gen_image: { available: false, reason: 'Not set up on this workspace' } } });
    renderComposer();
    expect(await screen.findByText(/images: coming soon/i)).toBeInTheDocument();
  });
});
