import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { PostVisualButton } from '@/components/media/PostVisualButton';
import { mediaApi } from '@/api/media';
import { renderWithProviders } from '@/test-utils';

jest.mock('@/api/media', () => ({
  mediaApi: { assetUrl: jest.fn() },
}));
const composer = jest.fn();
jest.mock('@/components/media/VisualComposer', () => ({
  VisualComposer: (props: { onChosen?: (p: string, a: string) => void }) => {
    composer(props);
    return <button onClick={() => props.onChosen?.('p1', 'a9')}>pick a9</button>;
  },
}));

const assetUrl = mediaApi.assetUrl as jest.Mock;

function renderButton(mediaAssetId: string | null) {
  const { wrapper } = renderWithProviders();
  render(
    <PostVisualButton post={{ id: 'p1', content: 'Lighthouses.', targetPlatform: 'linkedin', mediaAssetId }} />,
    { wrapper },
  );
}

describe('PostVisualButton (MEDIA-WIZARD-01 step 8)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    assetUrl.mockResolvedValue('https://img/a1.png');
  });

  it('offers "Add visual" and shows no thumbnail when the post has none', () => {
    renderButton(null);
    expect(screen.getByRole('button', { name: /add visual/i })).toBeInTheDocument();
    expect(screen.queryByRole('img')).not.toBeInTheDocument();
    expect(assetUrl).not.toHaveBeenCalled();
  });

  it('shows the thumbnail and offers "Change visual" when the post has one', async () => {
    renderButton('a1');
    expect(await screen.findByRole('img', { name: /post visual/i })).toHaveAttribute('src', 'https://img/a1.png');
    expect(screen.getByRole('button', { name: /change visual/i })).toBeInTheDocument();
    expect(assetUrl).toHaveBeenCalledWith('a1');
  });

  it('opens the composer for this one post and stays open after a choice until Done', async () => {
    renderButton(null);
    fireEvent.click(screen.getByRole('button', { name: /add visual/i }));
    const props = composer.mock.calls[0][0] as { posts: { id: string }[] };
    expect(props.posts.map((p) => p.id)).toEqual(['p1']);
    fireEvent.click(screen.getByRole('button', { name: /pick a9/i }));
    expect(screen.getByRole('button', { name: /pick a9/i })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /^done$/i }));
    await waitFor(() => expect(screen.queryByRole('button', { name: /pick a9/i })).not.toBeInTheDocument());
  });
});
