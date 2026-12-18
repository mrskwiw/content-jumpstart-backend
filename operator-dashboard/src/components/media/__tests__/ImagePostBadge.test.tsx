import { render, screen } from '@testing-library/react';
import { ImagePostBadge } from '@/components/media/ImagePostBadge';
import { displayContent, isImagePost } from '@/utils/postFormat';

describe('ImagePostBadge (MEDIA-WIZARD-02)', () => {
  it('shows only for image posts', () => {
    const { rerender } = render(<ImagePostBadge postFormat="image" />);
    expect(screen.getByText('Image post')).toBeInTheDocument();
    rerender(<ImagePostBadge postFormat={null} />);
    expect(screen.queryByText('Image post')).not.toBeInTheDocument();
    rerender(<ImagePostBadge postFormat="text" />);
    expect(screen.queryByText('Image post')).not.toBeInTheDocument();
  });

  it('names a missing caption only on image posts', () => {
    expect(displayContent({ content: '', postFormat: 'image' })).toBe('No caption yet');
    expect(displayContent({ content: '  ', postFormat: 'image' })).toBe('No caption yet');
    expect(displayContent({ content: 'Hi', postFormat: 'image' })).toBe('Hi');
    expect(displayContent({ content: '', postFormat: null })).toBe('');
    expect(displayContent({ postFormat: null })).toBe('');
    expect(isImagePost({ postFormat: 'image' })).toBe(true);
    expect(isImagePost({})).toBe(false);
  });
});
