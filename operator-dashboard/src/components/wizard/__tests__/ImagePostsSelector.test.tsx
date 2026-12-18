import { render, screen, fireEvent } from '@testing-library/react';
import { ImagePostsSelector, type ImagePostsChoice } from '@/components/wizard/ImagePostsSelector';
import { mediaApi } from '@/api/media';
import { renderWithProviders } from '@/test-utils';

jest.mock('@/api/media', () => ({
  mediaApi: { pipelines: jest.fn() },
}));

const m = mediaApi as jest.Mocked<typeof mediaApi>;

function available(on: boolean, reason = 'Not set up on this workspace') {
  m.pipelines.mockResolvedValue({
    pipelines: {},
    image_credits: 12,
    availability: { gen_image: on ? { available: true, reason: null } : { available: false, reason } },
  });
}

function renderSelector(value: ImagePostsChoice, onChange = jest.fn()) {
  const { wrapper } = renderWithProviders();
  render(<ImagePostsSelector value={value} onChange={onChange} />, { wrapper });
  return onChange;
}

beforeEach(() => {
  jest.clearAllMocks();
  available(true);
});

describe('ImagePostsSelector (MEDIA-WIZARD-02)', () => {
  it('sets a count and reports it', async () => {
    const onChange = renderSelector({ count: 0, captions: true });
    const input = await screen.findByRole('spinbutton', { name: /image posts/i });
    fireEvent.change(input, { target: { value: '4' } });
    expect(onChange).toHaveBeenCalledWith({ count: 4, captions: true });
  });

  it('clamps the count to 0-30 and ignores junk', async () => {
    const onChange = renderSelector({ count: 2, captions: false });
    const input = await screen.findByRole('spinbutton', { name: /image posts/i });
    fireEvent.change(input, { target: { value: '99' } });
    expect(onChange).toHaveBeenLastCalledWith({ count: 30, captions: false });
    fireEvent.change(input, { target: { value: '-3' } });
    expect(onChange).toHaveBeenLastCalledWith({ count: 0, captions: false });
    fireEvent.change(input, { target: { value: '' } });
    expect(onChange).toHaveBeenLastCalledWith({ count: 0, captions: false });
  });

  it('toggles AI captions', async () => {
    const onChange = renderSelector({ count: 3, captions: true });
    fireEvent.click(await screen.findByRole('checkbox', { name: /write captions with ai/i }));
    expect(onChange).toHaveBeenCalledWith({ count: 3, captions: false });
  });

  it('prices captions now and images later, using the server image price', async () => {
    renderSelector({ count: 3, captions: true });
    expect(await screen.findByText(/captions: 3 × 5 = 15 credits now/i)).toBeInTheDocument();
    expect(await screen.findByText(/images: 3 × 12 = 36 credits, charged when you make them in visuals/i)).toBeInTheDocument();
  });

  it('says captions are free to skip when they are off', async () => {
    renderSelector({ count: 2, captions: false });
    expect(await screen.findByText(/no caption charge/i)).toBeInTheDocument();
  });

  it('shows coming soon, locks the count and resets it to 0 when images are unavailable', async () => {
    available(false, 'Not set up on this workspace');
    const onChange = renderSelector({ count: 5, captions: true });
    expect(await screen.findByText(/image posts: coming soon/i)).toBeInTheDocument();
    expect(screen.getByText(/not set up on this workspace/i)).toBeInTheDocument();
    expect(screen.queryByRole('spinbutton')).not.toBeInTheDocument();
    expect(onChange).toHaveBeenCalledWith({ count: 0, captions: true });
  });
});
