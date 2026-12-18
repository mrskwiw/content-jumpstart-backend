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
