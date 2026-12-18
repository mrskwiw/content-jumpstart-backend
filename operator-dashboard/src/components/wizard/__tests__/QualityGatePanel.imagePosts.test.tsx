import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { QualityGatePanel } from '../QualityGatePanel';
import type { PostDraft } from '@/types/domain';

jest.mock('@/api/posts', () => ({
  postsApi: { list: jest.fn(), update: jest.fn() },
}));

const post = (over: Partial<PostDraft>) =>
  ({ id: 'x', projectId: 'p1', runId: 'r1', content: 'text', status: 'approved', createdAt: new Date().toISOString(), ...over }) as PostDraft;

describe('QualityGatePanel image posts (MEDIA-WIZARD-02)', () => {
  it('badges image posts and names a missing caption', () => {
    const qc = new QueryClient();
    render(
      <QueryClientProvider client={qc}>
        <QualityGatePanel
          projectId="p1"
          onRegenerated={jest.fn()}
          posts={[
            post({ id: 't1', content: 'A normal text post' }),
            post({ id: 'i1', content: '', postFormat: 'image' }),
          ]}
        />
      </QueryClientProvider>,
    );
    expect(screen.getAllByText('Image post')).toHaveLength(1);
    expect(screen.getByText('No caption yet')).toBeInTheDocument();
    expect(screen.getByText('A normal text post')).toBeInTheDocument();
  });
});
