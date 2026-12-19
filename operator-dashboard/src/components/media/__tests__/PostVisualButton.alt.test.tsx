import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { PostVisualButton } from '@/components/media/PostVisualButton';
import { mediaApi } from '@/api/media';
import { creditsApi } from '@/api/credits';
import { postsApi } from '@/api/posts';
import { renderWithProviders } from '@/test-utils';

jest.mock('@/api/media', () => ({
  TERMINAL_JOB_STATUSES: ['done', 'failed', 'canceled'],
  mediaApi: {
    pipelines: jest.fn(),
    visualPrompts: jest.fn(),
    createVisuals: jest.fn(),
    visualStatus: jest.fn(),
    setPostVisual: jest.fn(),
    assetUrl: jest.fn(),
  },
}));
jest.mock('@/api/credits', () => ({ creditsApi: { getBalance: jest.fn() } }));
jest.mock('@/api/posts', () => ({ postsApi: { updateAltText: jest.fn() } }));

const m = mediaApi as jest.Mocked<typeof mediaApi>;
const update = postsApi.updateAltText as jest.Mock;
const ALT_LABEL = /alt text \(describes the image for screen readers\)/i;
const job = { id: 'j1', status: 'done', asset_id: 'a1', thumbnail_url: 'https://img/1.png', error: null };

beforeEach(() => {
  jest.clearAllMocks();
  m.pipelines.mockResolvedValue({
    pipelines: {},
    image_credits: 10,
    availability: { gen_image: { available: true, reason: null } },
  });
  (creditsApi.getBalance as jest.Mock).mockResolvedValue({ balance: 100 });
  m.assetUrl.mockResolvedValue('https://img/a1.png');
  m.visualStatus.mockResolvedValue([{ post_id: 'p1', media_asset_id: null, visual_url: null, jobs: [job] }]);
  m.setPostVisual.mockResolvedValue({ imageAltText: 'A lighthouse' });
});

async function openAndChoose() {
  const { wrapper } = renderWithProviders();
  render(<PostVisualButton post={{ id: 'p1', content: 'Lighthouses.', targetPlatform: 'linkedin' }} />, { wrapper });
  fireEvent.click(screen.getByRole('button', { name: /add visual/i }));
  fireEvent.click(await screen.findByRole('button', { name: /use this image/i }));
  return screen.findByLabelText(ALT_LABEL);
}

describe('PostVisualButton alt text (review round 1)', () => {
  it('leaves the alt text field visible after choosing an image', async () => {
    expect(await openAndChoose()).toHaveValue('A lighthouse');
  });

  it('saves an edited, unsaved alt text when the dialog is closed', async () => {
    update.mockResolvedValue({ imageAltText: 'Edited' });
    const box = await openAndChoose();
    fireEvent.change(box, { target: { value: 'Edited' } });
    fireEvent.click(screen.getByRole('button', { name: /^done$/i }));
    await waitFor(() => expect(update).toHaveBeenCalledWith('p1', 'Edited'));
    expect(screen.queryByLabelText(ALT_LABEL)).not.toBeInTheDocument();
  });
});
