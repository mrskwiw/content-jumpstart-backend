/**
 * Smoke + data tests for Calendar page.
 */
import { toast } from 'sonner';
import { describe, it, expect, jest, beforeEach, afterEach } from '@jest/globals';
import { screen, fireEvent, waitFor, within } from '@testing-library/react';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import { format } from 'date-fns';
import Calendar from '../Calendar';
import { distributionApi } from '@/api/distribution';
import { downloadIcs } from '@/utils/ics';

jest.mock('sonner', () => ({ toast: { success: jest.fn(), info: jest.fn(), error: jest.fn() } }));
jest.mock('@/api/distribution', () => ({
  ...jest.requireActual('@/api/distribution'),
  distributionApi: { queue: jest.fn(), attachMedia: jest.fn() },
}));
jest.mock('@/utils/ics', () => ({
  ...jest.requireActual('@/utils/ics'),
  downloadIcs: jest.fn(),
}));
jest.mock('@/api/deliverables', () => ({ deliverablesApi: { list: jest.fn().mockResolvedValue([]) } }));
jest.mock('@/api/clients', () => ({ clientsApi: { list: jest.fn().mockResolvedValue([]) } }));
jest.mock('@/api/projects', () => ({ projectsApi: { list: jest.fn().mockResolvedValue({ items: [], total: 0, page: 1, pageSize: 100, totalPages: 0 }) } }));
jest.mock('@/components/media/VisualComposer', () => ({
  VisualComposer: () => <div>composer</div>,
}));

const mockedQueue = distributionApi.queue as jest.MockedFunction<typeof distributionApi.queue>;

describe('Calendar Page', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    window.history.replaceState(null, '', '/');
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
    // Actionable rows are dated now (inside the current week) so the This Week stat sees them.
    const nowIso = new Date().toISOString();
    mockedQueue.mockResolvedValue([
      {
        id: 'sp1',
        platform: 'linkedin',
        content: 'Launch announcement for the new feature',
        status: 'pending',
        scheduled_for: nowIso,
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
        scheduled_for: nowIso,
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
        scheduled_for: nowIso,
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
    await waitFor(() =>
      expect(screen.getByText('Launch announcement for the new feature')).toBeInTheDocument()
    );
    // …a still-retryable failed post is flagged "retrying"…
    expect(screen.getByText('Post that hit an outage')).toBeInTheDocument();
    expect(screen.getByText(/failed — retrying/i)).toBeInTheDocument();
    // …an exhausted failed post is flagged "gave up" (distinct from retrying) — the label
    // appears both as the row badge and the sidebar bucket, so allow more than one…
    expect(screen.getByText('Post that exhausted its retries')).toBeInTheDocument();
    expect(screen.getAllByText(/failed — gave up/i).length).toBeGreaterThanOrEqual(1);
    // …but the already-posted row is NOT shown as an upcoming schedule entry.
    expect(screen.queryByText('Twitter post')).not.toBeInTheDocument();
    expect(screen.queryByText(/already published/i)).not.toBeInTheDocument();
    expect(mockedQueue).toHaveBeenCalled();

    // The "Scheduled Posts" stat counts only ACTIONABLE posts in the current week (pending +
    // retrying), not the exhausted "gave up" failure. Actionable = sp1 (pending) + sp3 (retrying) = 2;
    // counting sp4 too would make it 3, so this fails if gave-up posts leak into the stat.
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
        await within(cell).findByText('Lighthouse post');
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
        await within(cell).findByText('Lighthouse post');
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
      await screen.findAllByText('Lighthouse post');
      expect(screen.queryByRole('button', { name: /add visual/i })).not.toBeInTheDocument();
    });
  });

  describe('actions and views (#310)', () => {
    const inDays = (d: number): string => new Date(Date.now() + d * 86_400_000).toISOString();
    const post = (id: string, content: string, scheduled_for: string, extra = {}) => ({
      id,
      platform: 'stub',
      content,
      status: 'pending',
      scheduled_for,
      posted_at: null,
      platform_url: null,
      error_message: null,
      retry_count: 0,
      is_active: true,
      ...extra,
    });

    it('disables Add Event with an honest Coming soon label', () => {
      renderWithProviders(<Calendar />);
      const btn = screen.getByRole('button', { name: /add event/i });
      expect(btn).toBeDisabled();
      expect(btn).toHaveTextContent(/coming soon/i);
    });

    it('Export ICS downloads the visible scheduled posts', async () => {
      mockedQueue.mockResolvedValue([
        post('a', 'First, post', inDays(2)),
        post('b', 'Canceled', inDays(3), { status: 'canceled' }),
      ]);
      renderWithProviders(<Calendar />);
      await screen.findAllByText('First, post');
      fireEvent.click(screen.getByRole('button', { name: /export ics/i }));
      expect(downloadIcs).toHaveBeenCalledTimes(1);
      const items = (downloadIcs as jest.MockedFunction<typeof downloadIcs>).mock.calls[0][0];
      expect(items).toHaveLength(1);
      expect(items[0]).toMatchObject({ uid: 'a', description: 'First, post' });
      expect(toast.success).toHaveBeenCalledWith(expect.stringMatching(/exported 1 post.*content-calendar\.ics/i));
    });

    it('Export ICS says so when there is nothing to export (no empty file)', async () => {
      mockedQueue.mockResolvedValue([]);
      renderWithProviders(<Calendar />);
      fireEvent.click(await screen.findByRole('button', { name: /export ics/i }));
      expect(downloadIcs).not.toHaveBeenCalled();
      expect(toast.info).toHaveBeenCalledWith(expect.stringMatching(/no scheduled posts/i));
    });

    it('shows post content, not a "Stub post" placeholder title', async () => {
      mockedQueue.mockResolvedValue([post('a', 'Real content here', inDays(1))]);
      renderWithProviders(<Calendar />);
      fireEvent.click(screen.getByText('List View'));
      expect((await screen.findAllByText('Real content here')).length).toBeGreaterThan(0);
      expect(screen.queryByText('Stub post')).not.toBeInTheDocument();
    });

    it('Week View renders the real week with its posts (no placeholder)', async () => {
      mockedQueue.mockResolvedValue([post('a', 'Midweek announcement', new Date().toISOString())]);
      renderWithProviders(<Calendar />);
      fireEvent.click(screen.getByText('Week View'));
      const grid = await screen.findByTestId('week-grid');
      expect(within(grid).getAllByTestId(/^week-day-/)).toHaveLength(7);
      expect(await within(grid).findByText('Midweek announcement')).toBeInTheDocument();
      expect(screen.queryByText(/drag-and-drop scheduling/i)).not.toBeInTheDocument();
    });

    it('Upcoming Events uses the same data as List View (beyond 7 days too)', async () => {
      mockedQueue.mockResolvedValue([post('a', 'Next month launch', inDays(20))]);
      renderWithProviders(<Calendar />);
      const side = screen.getByText('Upcoming Events').closest('div') as HTMLElement;
      expect(await within(side).findByText('Next month launch')).toBeInTheDocument();
      expect(within(side).queryByText('No upcoming events')).not.toBeInTheDocument();
    });

    it('This Week count is the same in every view', async () => {
      mockedQueue.mockResolvedValue([
        post('a', 'Today post', new Date().toISOString()),
        post('b', 'Far future', inDays(40)),
      ]);
      renderWithProviders(<Calendar />);
      await screen.findAllByText('Today post');
      const count = () =>
        within(screen.getByText('Scheduled Posts').closest('div.justify-between') as HTMLElement)
          .getAllByText(/^\d+$/)[0].textContent;
      const month = count();
      fireEvent.click(screen.getByText('Week View'));
      const week = count();
      fireEvent.click(screen.getByText('List View'));
      expect(new Set([month, week, count()]).size).toBe(1);
      expect(month).toBe('1');
    });

    it('filter buttons expose aria-pressed', () => {
      renderWithProviders(<Calendar />);
      const posts = screen.getByRole('button', { name: /^posts/i });
      expect(posts).toHaveAttribute('aria-pressed', 'true');
      fireEvent.click(posts);
      expect(posts).toHaveAttribute('aria-pressed', 'false');
    });
  });

  it('gives the icon-only month navigation buttons accessible names (#305)', () => {
    renderWithProviders(<Calendar />);
    expect(screen.getByRole('button', { name: 'Previous month' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Next month' })).toBeInTheDocument();
  });
});
