import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { AddVisualDialog } from '@/components/calendar/AddVisualDialog';
import { distributionApi, type ScheduledPost } from '@/api/distribution';
import { renderWithProviders } from '@/test-utils';

jest.mock('@/api/distribution', () => ({
  distributionApi: { attachMedia: jest.fn() },
}));
const composer = jest.fn();
jest.mock('@/components/media/VisualComposer', () => ({
  VisualComposer: (props: { onChosen?: (p: string, a: string) => void }) => {
    composer(props);
    return <button onClick={() => props.onChosen?.('p1', 'a9')}>pick a9</button>;
  },
}));

const attach = distributionApi.attachMedia as jest.Mock;

const SP: ScheduledPost = {
  id: 'sp1',
  platform: 'linkedin',
  content: 'Lighthouses.',
  status: 'pending',
  scheduled_for: '2026-12-20T12:00:00Z',
  retry_count: 0,
  is_active: true,
  will_disclose: false,
  post_id: 'p1',
  has_media: false,
};

function renderDialog() {
  const { wrapper, client } = renderWithProviders();
  const invalidate = jest.spyOn(client, 'invalidateQueries');
  const onClose = jest.fn();
  render(<AddVisualDialog scheduledPost={SP} open onClose={onClose} />, { wrapper });
  return { invalidate, onClose };
}

describe('AddVisualDialog', () => {
  beforeEach(() => jest.clearAllMocks());

  it('composes for the linked post, requiring an image', () => {
    renderDialog();
    const props = composer.mock.calls[0][0] as {
      posts: { id: string; content: string; targetPlatform: string }[];
      requiredIds: string[];
    };
    expect(props.posts).toEqual([{ id: 'p1', content: 'Lighthouses.', targetPlatform: 'linkedin' }]);
    expect(props.requiredIds).toEqual(['p1']);
  });

  it('attaches chosen image and shows confirmation', async () => {
    attach.mockResolvedValue({ ...SP, has_media: true });
    const { invalidate } = renderDialog();
    fireEvent.click(screen.getByRole('button', { name: /pick a9/i }));
    expect(await screen.findByText('Image attached. It will publish with the post.')).toBeInTheDocument();
    expect(attach).toHaveBeenCalledWith('sp1', 'a9');
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['distribution', 'queue'] });
    // stays open until Done
    expect(screen.getByRole('button', { name: /pick a9/i })).toBeInTheDocument();
  });

  it('shows server error from attach', async () => {
    attach.mockRejectedValue({
      response: { status: 409, data: { detail: 'Too close to publish time to change the image' } },
    });
    renderDialog();
    fireEvent.click(screen.getByRole('button', { name: /pick a9/i }));
    expect(await screen.findByText('Too close to publish time to change the image')).toBeInTheDocument();
    expect(screen.queryByText(/image attached/i)).not.toBeInTheDocument();
  });

  it('closes via Done', async () => {
    const { onClose } = renderDialog();
    fireEvent.click(screen.getByRole('button', { name: /^done$/i }));
    await waitFor(() => expect(onClose).toHaveBeenCalled());
  });
});
