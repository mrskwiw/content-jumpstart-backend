/**
 * Smoke + data tests for Calendar page.
 */
import { describe, it, expect, jest, beforeEach, afterEach } from '@jest/globals';
import { screen, fireEvent, waitFor, within } from '@testing-library/react';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import { format } from 'date-fns';
import Calendar from '../Calendar';
import { distributionApi } from '@/api/distribution';

jest.mock('@/api/distribution', () => ({
  ...jest.requireActual('@/api/distribution'),
  distributionApi: { queue: jest.fn(), attachMedia: jest.fn() },
}));
jest.mock('@/components/media/VisualComposer', () => ({
  VisualComposer: () => <div>composer</div>,
}));

const mockedQueue = distributionApi.queue as jest.MockedFunction<typeof distributionApi.queue>;

describe('Calendar Page', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockedQueue.mockResolvedValue([]);
  });

  it('should render without crashing', () => {
    const { container } = renderWithProviders(<Calendar />);
    expect(container).toBeInTheDocument();
  });

  it('should render calendar header', () => {
    const { container } = renderWithProviders(<Calendar />);
    expect(container).toHaveTextContent('Calendar');
  });

  it('should render calendar grid or view', () => {
    const { container } = renderWithProviders(<Calendar />);
    const elements = container.querySelectorAll('[class*="grid"], [class*="flex"]');
    expect(elements.length).toBeGreaterThan(0);
  });

  it('should render navigation controls', () => {
    const { container } = renderWithProviders(<Calendar />);
    const buttons = container.querySelectorAll('button');
    expect(buttons.length).toBeGreaterThan(0);
  });

  it('shows pending + failed posts (retrying vs gave up) but hides terminal posted rows', async () => {
    mockedQueue.mockResolvedValue([
      {
        id: 'sp1',
        platform: 'linkedin',
        content: 'Launch announcement for the new feature',
        status: 'pending',
        scheduled_for: '2026-02-10T14:30:00Z',
        posted_at: null,
        platform_url: null,
        error_message: null,
        retry_count: 0,
        is_active: true,
      },
      {
        id: 'sp2',
        platform: 'twitter',
        content: 'Already published thread',
        status: 'posted',
        scheduled_for: '2026-02-11T09:00:00Z',
        posted_at: '2026-02-11T09:00:05Z',
        platform_url: 'https://x.com/x/1',
        error_message: null,
        retry_count: 0,
        is_active: false,
      },
      {
        id: 'sp3',
        platform: 'facebook',
        content: 'Post that hit an outage',
        status: 'failed',
        scheduled_for: '2026-02-12T12:00:00Z',
        posted_at: null,
        platform_url: null,
        error_message: 'rate limited',
        retry_count: 1,
        is_active: true, // still under the retry cap/window → retrying
      },
      {
        id: 'sp4',
        platform: 'instagram',
        content: 'Post that exhausted its retries',
        status: 'failed',
        scheduled_for: '2026-02-13T12:00:00Z',
        posted_at: null,
        platform_url: null,
        error_message: 'still failing',
        retry_count: 3,
        is_active: false, // retries exhausted → gave up
      },
    ]);

    renderWithProviders(<Calendar />);

    // List view shows every (non-terminal) event regardless of the visible month.
    fireEvent.click(screen.getByText('List View'));

    // The pending post appears…
    await waitFor(() => expect(screen.getByText('Linkedin post')).toBeInTheDocument());
    expect(screen.getByText(/launch announcement/i)).toBeInTheDocument();
    // …a still-retryable failed post is flagged "retrying"…
    expect(screen.getByText('Facebook post')).toBeInTheDocument();
    expect(screen.getByText(/failed — retrying/i)).toBeInTheDocument();
    // …an exhausted failed post is flagged "gave up" (distinct from retrying) — the label
    // appears both as the row badge and the sidebar bucket, so allow more than one…
    expect(screen.getByText('Instagram post')).toBeInTheDocument();
    expect(screen.getAllByText(/failed — gave up/i).length).toBeGreaterThanOrEqual(1);
    // …but the already-posted row is NOT shown as an upcoming schedule entry.
    expect(screen.queryByText('Twitter post')).not.toBeInTheDocument();
    expect(screen.queryByText(/already published/i)).not.toBeInTheDocument();
    expect(mockedQueue).toHaveBeenCalled();

    // The "Scheduled Posts" stat counts only ACTIONABLE posts (pending + retrying), not the
    // exhausted "gave up" failure — so operators aren't told there's live work the worker
    // has abandoned. Actionable here = sp1 (pending) + sp3 (retrying) = 2.
    const statRow = screen.getByText('Scheduled Posts').closest('div.justify-between') as HTMLElement;
    expect(within(statRow).getByText('2')).toBeInTheDocument();

    // …but the exhausted failure is NOT hidden — it surfaces as its own "gave up" bucket so
    // the abandoned publish state stays visible for cleanup (count = 1, the instagram row).
    expect(screen.getByTitle(/exhausted their retries/i)).toHaveTextContent('1');
  });

  it('hides cancelled and draft posts: neither is scheduled to publish (BUGS #309)', async () => {
    const row = (id: string, status: string, content: string) => ({
      id,
      platform: 'linkedin',
      content,
      status,
      scheduled_for: '2026-02-10T14:30:00Z',
      posted_at: null,
      platform_url: null,
      error_message: null,
      retry_count: 0,
      is_active: false,
    });
    mockedQueue.mockResolvedValue([
      row('a', 'pending', 'Real upcoming post'),
      row('b', 'canceled', 'Cancelled one'),
      row('c', 'draft', 'Unscheduled draft'),
    ]);
    renderWithProviders(<Calendar />);
    fireEvent.click(screen.getByText('List View'));
    await waitFor(() => expect(screen.getByText(/real upcoming post/i)).toBeInTheDocument());
    expect(screen.queryByText(/cancelled one/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/unscheduled draft/i)).not.toBeInTheDocument();
  });

  it('keeps the gave-up cleanup bucket visible even when the Posts filter is toggled off', async () => {
    mockedQueue.mockResolvedValue([
      {
        id: 'sp1',
        platform: 'instagram',
        content: 'Post that exhausted its retries',
        status: 'failed',
        scheduled_for: '2026-02-13T12:00:00Z',
        posted_at: null,
        platform_url: null,
        error_message: 'still failing',
        retry_count: 3,
        is_active: false,
      },
    ]);

    renderWithProviders(<Calendar />);
    await waitFor(() =>
      expect(screen.getByTitle(/exhausted their retries/i)).toHaveTextContent('1')
    );

    // Toggle the 'post' event-type filter OFF — the cleanup signal is a persistent alert, not
    // a filtered view, so it must NOT vanish (it's computed from the unfiltered event set).
    fireEvent.click(screen.getByText('Posts'));
    expect(screen.getByTitle(/exhausted their retries/i)).toHaveTextContent('1');
  });

  describe('Add visual', () => {
    const inMinutes = (m: number): string => new Date(Date.now() + m * 60_000).toISOString();
    const base = {
      platform: 'linkedin',
      content: 'Lighthouse post',
      status: 'pending',
      posted_at: null,
      platform_url: null,
      error_message: null,
      retry_count: 0,
      is_active: true,
      will_disclose: false,
      post_id: 'p1',
      has_media: false,
    };

    it('renders Add visual for eligible event', async () => {
      mockedQueue.mockResolvedValue([{ ...base, id: 'sp1', scheduled_for: inMinutes(180) }]);
      renderWithProviders(<Calendar />);
      fireEvent.click(screen.getByText('List View'));
      const btn = await screen.findByRole('button', { name: /add visual/i });
      expect(btn).toBeEnabled();
      fireEvent.click(btn);
      expect(await screen.findByText('composer')).toBeInTheDocument();
    });

    it('disabled button has reason tooltip', async () => {
      mockedQueue.mockResolvedValue([{ ...base, id: 'sp1', scheduled_for: inMinutes(10) }]);
      renderWithProviders(<Calendar />);
      fireEvent.click(screen.getByText('List View'));
      const btn = await screen.findByRole('button', { name: /add visual/i });
      expect(btn).toBeDisabled();
      expect(btn).toHaveAttribute('title', 'Too close to publish time (30 minutes)');
    });

    it('image badge when has_media', async () => {
      mockedQueue.mockResolvedValue([
        { ...base, id: 'sp1', has_media: true, scheduled_for: inMinutes(180) },
      ]);
      renderWithProviders(<Calendar />);
      fireEvent.click(screen.getByText('List View'));
      expect(await screen.findByLabelText('Has image')).toBeInTheDocument();
      expect(screen.getByRole('button', { name: /add visual/i })).toHaveAttribute(
        'title',
        'Already has an image',
      );
    });

    // Pin only Date (timers stay real so React Query / waitFor keep working). The second
    // case is the last day of a month ending on a Saturday (grid edge); posts are scheduled
    // relative to the pinned clock, and the day cell is selected by test id.
    describe.each([
      ['mid-month', '2026-12-15T12:00:00'],
      ['month-end Saturday', '2026-10-31T08:00:00'],
    ])('month view (%s)', (_label, pinned) => {
      const pinnedNow = new Date(pinned);
      const realTimers = [
        'setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'setImmediate',
        'clearImmediate', 'queueMicrotask', 'nextTick', 'requestAnimationFrame',
        'cancelAnimationFrame', 'requestIdleCallback', 'cancelIdleCallback', 'hrtime', 'performance',
      ] as const;
      const dayTestId = (m: number): string =>
        `day-${format(new Date(pinnedNow.getTime() + m * 60_000), 'yyyy-MM-dd')}`;

      beforeEach(() => {
        jest.useFakeTimers({ now: pinnedNow, doNotFake: [...realTimers] });
      });
      afterEach(() => {
        jest.useRealTimers();
      });

      it('selecting a day lists its posts with an enabled Add visual that opens the dialog', async () => {
        mockedQueue.mockResolvedValue([{ ...base, id: 'sp1', scheduled_for: inMinutes(180) }]);
        renderWithProviders(<Calendar />);
        // Month view is the default; no day selected yet, so no button.
        const cell = await screen.findByTestId(dayTestId(180));
        await within(cell).findByText('Linkedin post');
        expect(screen.queryByRole('button', { name: /add visual/i })).not.toBeInTheDocument();
        fireEvent.click(cell);
        const panel = await screen.findByTestId('selected-day-events');
        const btn = within(panel).getByRole('button', { name: /add visual/i });
        expect(btn).toBeEnabled();
        fireEvent.click(btn);
        expect(await screen.findByText('composer')).toBeInTheDocument();
      });

      it('a disabled post in the selected day shows its reason', async () => {
        mockedQueue.mockResolvedValue([{ ...base, id: 'sp1', scheduled_for: inMinutes(10) }]);
        renderWithProviders(<Calendar />);
        const cell = await screen.findByTestId(dayTestId(10));
        await within(cell).findByText('Linkedin post');
        fireEvent.click(cell);
        const panel = await screen.findByTestId('selected-day-events');
        const btn = within(panel).getByRole('button', { name: /add visual/i });
        expect(btn).toBeDisabled();
        expect(btn).toHaveAttribute('title', 'Too close to publish time (30 minutes)');
      });
    });

    it('shows no Add visual for an unlinked post', async () => {
      mockedQueue.mockResolvedValue([
        { ...base, id: 'sp1', post_id: null, scheduled_for: inMinutes(180) },
      ]);
      renderWithProviders(<Calendar />);
      fireEvent.click(screen.getByText('List View'));
      await screen.findAllByText('Linkedin post');
      expect(screen.queryByRole('button', { name: /add visual/i })).not.toBeInTheDocument();
    });
  });

  it('gives the icon-only month navigation buttons accessible names (#305)', () => {
    renderWithProviders(<Calendar />);
    expect(screen.getByRole('button', { name: 'Previous month' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Next month' })).toBeInTheDocument();
  });
});
