import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import MediaGenerate from '@/pages/Media/Generate';
import { mediaApi, PipelinesInfo } from '@/api/media';
import { renderWithProviders } from '@/test-utils';

jest.mock('@/api/media', () => ({
  mediaApi: {
    pipelines: jest.fn(),
    generate: jest.fn(),
  },
}));

const mockedPipelines = mediaApi.pipelines as jest.Mock;
const mockedGenerate = mediaApi.generate as jest.Mock;

const NAMES = ['gen_image', 'talking_head', 'cinematic', 'audio_only', 'audio_clean', 'audio_master', 'dub'];

/** Availability fixture: the named types are available, the rest are not. */
function info(available: string[], reason = 'Not set up on this workspace'): PipelinesInfo {
  return {
    pipelines: {},
    image_credits: 10,
    availability: Object.fromEntries(
      NAMES.map((n) => [
        n,
        available.includes(n) ? { available: true, reason: null } : { available: false, reason },
      ]),
    ),
  };
}

function renderPage() {
  const { wrapper } = renderWithProviders();
  render(<MediaGenerate />, { wrapper });
}

describe('MediaGenerate — availability comes from the server (MEDIA-WIZARD-01 step 9)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockedGenerate.mockResolvedValue({
      estimate: { pipeline: 'gen_image', stages: [], total_cost_cents: 5 },
      confirmed: false,
    });
  });

  it('with nothing available, says media generation is coming soon and disables the form', async () => {
    mockedPipelines.mockResolvedValue(info([]));
    renderPage();
    expect(await screen.findByText(/media generation is coming soon/i)).toBeInTheDocument();
    const submit = screen.getByRole('button', { name: /coming soon/i });
    expect(submit).toBeDisabled();
    fireEvent.click(submit);
    expect(mockedGenerate).not.toHaveBeenCalled();
  });

  it('lists every type and labels the unavailable ones "Coming soon" (disabled)', async () => {
    mockedPipelines.mockResolvedValue(info(['talking_head']));
    renderPage();
    const video = await screen.findByRole('option', { name: /talking-head video \(heygen\)$/i });
    expect(video).not.toBeDisabled();
    for (const label of [/cinematic/i, /voiceover/i, /clean/i, /master/i, /dub/i]) {
      const opt = screen.getByRole('option', { name: label });
      expect(opt).toBeDisabled();
      expect(opt.textContent).toMatch(/coming soon/i);
    }
  });

  it('defaults to an available type and lets it be estimated', async () => {
    mockedPipelines.mockResolvedValue(info(['talking_head']));
    renderPage();
    const script = await screen.findByPlaceholderText(/what should it say/i);
    await waitFor(() => expect(script).not.toBeDisabled());
    fireEvent.change(script, { target: { value: 'Welcome to the team.' } });
    fireEvent.click(screen.getByRole('button', { name: /estimate cost/i }));
    await waitFor(() =>
      expect(mockedGenerate).toHaveBeenCalledWith(
        expect.objectContaining({ pipeline: 'talking_head', confirm: false }),
      ),
    );
  });

  it('sends images to the post flow, where they are charged, instead of making them here', async () => {
    mockedPipelines.mockResolvedValue(info(['gen_image']));
    renderPage();
    const image = await screen.findByRole('option', { name: /image \(flux\) — from a post/i });
    expect(image).toBeDisabled();
    expect(await screen.findByText(/add visual/i)).toBeInTheDocument();
    // Codex review of cd781ac: an image-only workspace is not "coming soon".
    expect(screen.queryByText(/media generation is coming soon/i)).not.toBeInTheDocument();
  });

  it('shows the server reason for unavailable types (administrators get the missing key)', async () => {
    mockedPipelines.mockResolvedValue(info(['audio_only'], 'Not set up on this workspace: needs HEYGEN_API_KEY'));
    renderPage();
    expect((await screen.findAllByText(/needs HEYGEN_API_KEY/)).length).toBeGreaterThan(0);
  });

  it('treats a failed availability check as nothing available', async () => {
    mockedPipelines.mockRejectedValue(new Error('boom'));
    renderPage();
    expect(await screen.findByText(/media generation is coming soon/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /coming soon/i })).toBeDisabled();
  });
});
