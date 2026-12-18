import { render, screen, fireEvent } from '@testing-library/react';
import { VisualsPanel } from '@/components/wizard/VisualsPanel';
import type { PostDraft } from '@/types/domain';

const composer = jest.fn();
jest.mock('@/components/media/VisualComposer', () => ({
  VisualComposer: (props: unknown) => {
    composer(props);
    return <div data-testid="composer" />;
  },
}));

const post = (id: string, status: PostDraft['status'], content = `post ${id}`) =>
  ({ id, projectId: 'p1', runId: 'r1', content, status, createdAt: new Date().toISOString() }) as PostDraft;

describe('VisualsPanel (MEDIA-WIZARD-01 step 7)', () => {
  beforeEach(() => composer.mockClear());

  it('mounts the composer with every post and the approved ones preselected', () => {
    render(
      <VisualsPanel
        posts={[post('a', 'approved'), post('b', 'flagged'), post('c', 'approved')]}
        onSkip={jest.fn()}
        onContinue={jest.fn()}
      />,
    );
    expect(screen.getByTestId('composer')).toBeInTheDocument();
    const props = composer.mock.calls[0][0] as { posts: { id: string }[]; preselectedIds: string[] };
    expect(props.posts.map((p) => p.id)).toEqual(['a', 'b', 'c']);
    expect(props.preselectedIds).toEqual(['a', 'c']);
  });

  it('leaves placeholder posts out', () => {
    const placeholder = { ...post('x', 'approved', '[ERROR: failed]'), isPlaceholder: true } as PostDraft;
    render(<VisualsPanel posts={[post('a', 'approved'), placeholder]} onSkip={jest.fn()} onContinue={jest.fn()} />);
    const props = composer.mock.calls[0][0] as { posts: { id: string }[] };
    expect(props.posts.map((p) => p.id)).toEqual(['a']);
  });

  it('can be skipped, and continuing never waits for renders', () => {
    const onSkip = jest.fn();
    const onContinue = jest.fn();
    render(<VisualsPanel posts={[post('a', 'approved')]} onSkip={onSkip} onContinue={onContinue} />);
    fireEvent.click(screen.getByRole('button', { name: /skip/i }));
    expect(onSkip).toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: /continue to export/i }));
    expect(onContinue).toHaveBeenCalled();
  });
});

describe('VisualsPanel image posts (MEDIA-WIZARD-02)', () => {
  beforeEach(() => composer.mockClear());

  const imagePost = (id: string, chosen = false, content = '') =>
    ({ ...post(id, 'approved', content), postFormat: 'image', mediaAssetId: chosen ? `asset-${id}` : null }) as PostDraft;

  it('requires every image post and preselects it', () => {
    render(
      <VisualsPanel
        posts={[post('t', 'flagged'), imagePost('i1'), imagePost('i2', true)]}
        onSkip={jest.fn()}
        onContinue={jest.fn()}
      />,
    );
    const props = composer.mock.calls[0][0] as { requiredIds: string[]; preselectedIds: string[] };
    expect(props.requiredIds).toEqual(['i1', 'i2']);
    expect(props.preselectedIds).toEqual(expect.arrayContaining(['i1', 'i2']));
  });

  it('hides Skip and blocks Continue until every image post has an image', () => {
    const onContinue = jest.fn();
    render(
      <VisualsPanel posts={[imagePost('i1', true), imagePost('i2')]} onSkip={jest.fn()} onContinue={onContinue} />,
    );
    expect(screen.queryByRole('button', { name: /skip/i })).not.toBeInTheDocument();
    expect(screen.getByText(/1 image post still needs an image/i)).toBeInTheDocument();
    const cont = screen.getByRole('button', { name: /continue to export/i });
    expect(cont).toBeDisabled();
    fireEvent.click(cont);
    expect(onContinue).not.toHaveBeenCalled();
  });

  it('lets you continue once every image post has its image', () => {
    const onContinue = jest.fn();
    render(
      <VisualsPanel posts={[post('t', 'approved'), imagePost('i1', true)]} onSkip={jest.fn()} onContinue={onContinue} />,
    );
    fireEvent.click(screen.getByRole('button', { name: /continue to export/i }));
    expect(onContinue).toHaveBeenCalled();
  });

  it('labels a caption-less image post for the composer', () => {
    render(<VisualsPanel posts={[imagePost('i1')]} onSkip={jest.fn()} onContinue={jest.fn()} />);
    const props = composer.mock.calls[0][0] as { posts: { id: string; content: string; isImagePost?: boolean }[] };
    expect(props.posts[0].isImagePost).toBe(true);
  });
});
