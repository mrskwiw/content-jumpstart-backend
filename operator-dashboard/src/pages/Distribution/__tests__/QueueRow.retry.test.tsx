/**
 * The "Did you check …?" confirmation for a post that may already be live (BUGS #354):
 * it sends the attempt the user saw when it opened, and closes if the row moves on.
 */
import { describe, it, expect, jest } from '@jest/globals';
import { render, screen, fireEvent } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { QueueRow } from '../QueueRow';
import type { ScheduledPost } from '@/api/distribution';

jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn(), info: jest.fn() } }));

const maybeLive = (over: Partial<ScheduledPost> = {}): ScheduledPost =>
  ({
    id: 'sp-ml',
    platform: 'linkedin',
    content: 'text',
    status: 'failed',
    scheduled_for: '2026-12-26T10:00:00Z',
    retry_count: 4,
    is_active: false,
    outcome_unknown: true,
    will_disclose: false,
    ...over,
  }) as ScheduledPost;

function setup(onPublish: (opts?: { acknowledgeUnknown: boolean; expectedRetryCount: number }) => void) {
  const client = new QueryClient();
  const wrap = (ui: ReactNode) => <QueryClientProvider client={client}>{ui}</QueryClientProvider>;
  const row = (post: ScheduledPost) =>
    wrap(
      <QueueRow
        post={post}
        limits={{}}
        platformOptions={[]}
        platformLabel={(p) => (p === 'linkedin' ? 'LinkedIn' : p)}
        onPublish={onPublish}
        publishing={false}
        publishError={null}
      />,
    );
  const view = render(row(maybeLive()));
  return { rerender: (post: ScheduledPost) => view.rerender(row(post)) };
}

describe('QueueRow maybe-live retry confirmation', () => {
  it('sends the attempt the user saw when the prompt opened', () => {
    const onPublish = jest.fn();
    setup(onPublish);
    fireEvent.click(screen.getByRole('button', { name: /^try again$/i }));
    fireEvent.click(screen.getByRole('button', { name: /publish again/i }));
    expect(onPublish).toHaveBeenCalledWith({ acknowledgeUnknown: true, expectedRetryCount: 4 });
  });

  it('closes the prompt if another attempt ran while it was open (Codex review of 6ec563d9)', () => {
    const onPublish = jest.fn();
    const { rerender } = setup(onPublish);
    fireEvent.click(screen.getByRole('button', { name: /^try again$/i }));
    expect(screen.getByRole('button', { name: /publish again/i })).toBeInTheDocument();
    rerender(maybeLive({ retry_count: 5 }));
    expect(screen.queryByRole('button', { name: /publish again/i })).not.toBeInTheDocument();
    expect(onPublish).not.toHaveBeenCalled();
  });

  it.each(['posting', 'posted'])(
    'closes the prompt if the post became %s at the same attempt (Codex review of d9f73b8c)',
    (status) => {
      const onPublish = jest.fn();
      const { rerender } = setup(onPublish);
      fireEvent.click(screen.getByRole('button', { name: /^try again$/i }));
      rerender(maybeLive({ status, outcome_unknown: false }));
      expect(screen.queryByRole('button', { name: /publish again/i })).not.toBeInTheDocument();
      expect(onPublish).not.toHaveBeenCalled();
    },
  );
});
