import { describe, it, expect, jest, beforeEach, afterEach } from '@jest/globals';
import { screen, fireEvent, waitFor, within } from '@testing-library/react';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import Queue from '../Queue';
import { distributionApi } from '@/api/distribution';
import { clientsApi } from '@/api/clients';

jest.mock('@/api/distribution', () => ({
  distributionApi: {
    listCredentials: jest.fn(),
    queue: jest.fn(),
    schedule: jest.fn(),
    publishNow: jest.fn(),
    platformInfo: jest.fn(),
    updateScheduled: jest.fn(),
    cancelScheduled: jest.fn(),
  },
}));
jest.mock('@/api/clients', () => ({ clientsApi: { list: jest.fn() } }));
jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn(), info: jest.fn() } }));

const dist = distributionApi as jest.Mocked<typeof distributionApi>;
const clients = clientsApi as jest.Mocked<typeof clientsApi>;

beforeEach(() => {
  dist.platformInfo.mockResolvedValue({
    platforms: ['stub', 'twitter', 'linkedin'],
    limits: { stub: 5000, twitter: 280, linkedin: 3000 },
  });
});

describe('Distribution Queue — per-client attribution', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    dist.listCredentials.mockResolvedValue([]);
    dist.queue.mockResolvedValue([]);
    dist.schedule.mockResolvedValue({
      id: 'sp1',
      platform: 'stub',
      content: 'hi',
      status: 'pending',
      scheduled_for: '2026-02-10T00:00:00Z',
      retry_count: 0,
      is_active: true,
      will_disclose: true,
    });
    clients.list.mockResolvedValue([
      { id: 'c1', name: 'Acme', businessDescription: '', createdAt: '2026-01-01T00:00:00Z' },
    ] as never);
  });

  it('offers a client selector and schedules with the chosen client_id', async () => {
    renderWithProviders(<Queue />);

    // The client option loads from clientsApi.
    await waitFor(() => expect(screen.getByRole('option', { name: 'Acme' })).toBeInTheDocument());

    fireEvent.change(screen.getByPlaceholderText(/what do you want to post/i), {
      target: { value: 'Launch post' },
    });
    // Select the client (the combobox whose current value is the empty "No client" option).
    const clientSelect = screen.getByDisplayValue(/no client/i);
    fireEvent.change(clientSelect, { target: { value: 'c1' } });

    fireEvent.click(screen.getByRole('button', { name: /add to queue/i }));

    await waitFor(() =>
      expect(dist.schedule).toHaveBeenCalledWith(
        expect.objectContaining({ content: 'Launch post', client_id: 'c1' })
      )
    );
  });

  it('resets the client selection after a successful enqueue (no sticky carryover)', async () => {
    renderWithProviders(<Queue />);
    await waitFor(() => expect(screen.getByRole('option', { name: 'Acme' })).toBeInTheDocument());

    // First post attributed to a client.
    fireEvent.change(screen.getByPlaceholderText(/what do you want to post/i), {
      target: { value: 'First' },
    });
    fireEvent.change(screen.getByDisplayValue(/no client/i), { target: { value: 'c1' } });
    fireEvent.click(screen.getByRole('button', { name: /add to queue/i }));
    await waitFor(() =>
      expect(dist.schedule).toHaveBeenCalledWith(expect.objectContaining({ client_id: 'c1' }))
    );

    // The selector snaps back to "No client" — the next post is account-level by default.
    await waitFor(() => expect(screen.getByDisplayValue(/no client/i)).toBeInTheDocument());
    fireEvent.change(screen.getByPlaceholderText(/what do you want to post/i), {
      target: { value: 'Second' },
    });
    fireEvent.click(screen.getByRole('button', { name: /add to queue/i }));
    await waitFor(() =>
      expect(dist.schedule).toHaveBeenLastCalledWith(
        expect.objectContaining({ content: 'Second', client_id: undefined })
      )
    );
  });

  it('omits client_id when no client is chosen (account-level)', async () => {
    renderWithProviders(<Queue />);

    fireEvent.change(screen.getByPlaceholderText(/what do you want to post/i), {
      target: { value: 'Account post' },
    });
    fireEvent.click(screen.getByRole('button', { name: /add to queue/i }));

    await waitFor(() => expect(dist.schedule).toHaveBeenCalled());
    expect(dist.schedule).toHaveBeenCalledWith(
      expect.objectContaining({ content: 'Account post', client_id: undefined })
    );
  });

  it('labels the "stub" platform option as a demo target, not the raw internal value (Bug fix 2026-09-19)', async () => {
    renderWithProviders(<Queue />);

    // The <option value="stub"> must render a human label, not the literal "stub".
    await waitFor(() =>
      expect(screen.getByRole('option', { name: /demo \(test only/i })).toBeInTheDocument()
    );
    expect(screen.queryByRole('option', { name: /^stub$/ })).not.toBeInTheDocument();

    // The underlying value scheduled is still the real "stub" platform id.
    fireEvent.change(screen.getByPlaceholderText(/what do you want to post/i), {
      target: { value: 'Demo post' },
    });
    fireEvent.click(screen.getByRole('button', { name: /add to queue/i }));
    await waitFor(() =>
      expect(dist.schedule).toHaveBeenCalledWith(expect.objectContaining({ platform: 'stub' }))
    );
  });
});

describe('Distribution Queue — AI disclosure (COMPLIANCE-01)', () => {
  const queued = (over: Partial<Parameters<typeof dist.queue.mockResolvedValue>[0][number]>) => ({
    id: 'q1',
    platform: 'linkedin',
    content: 'Queued post',
    status: 'pending',
    scheduled_for: '2026-02-10T00:00:00Z',
    retry_count: 0,
    is_active: true,
    will_disclose: false,
    ...over,
  });

  beforeEach(() => {
    jest.clearAllMocks();
    dist.listCredentials.mockResolvedValue([]);
    dist.queue.mockResolvedValue([]);
    dist.schedule.mockResolvedValue(queued({ id: 'sp1', will_disclose: true }));
    clients.list.mockResolvedValue([] as never);
  });

  it('pre-ticks "AI-generated" and sends it with the post', async () => {
    renderWithProviders(<Queue />);
    const box = await screen.findByRole('checkbox', { name: /ai-generated/i });
    expect(box).toBeChecked();

    fireEvent.change(screen.getByPlaceholderText(/what do you want to post/i), {
      target: { value: 'Drafted post' },
    });
    fireEvent.click(screen.getByRole('button', { name: /add to queue/i }));

    await waitFor(() =>
      expect(dist.schedule).toHaveBeenCalledWith(expect.objectContaining({ ai_generated: true }))
    );
  });

  it('sends ai_generated=false when the scheduler unticks it', async () => {
    renderWithProviders(<Queue />);
    const box = await screen.findByRole('checkbox', { name: /ai-generated/i });
    fireEvent.click(box);
    expect(box).not.toBeChecked();

    fireEvent.change(screen.getByPlaceholderText(/what do you want to post/i), {
      target: { value: 'My own words' },
    });
    fireEvent.click(screen.getByRole('button', { name: /add to queue/i }));

    await waitFor(() =>
      expect(dist.schedule).toHaveBeenCalledWith(expect.objectContaining({ ai_generated: false }))
    );
  });

  it('marks queued posts that will be published with an AI disclosure', async () => {
    dist.queue.mockResolvedValue([
      queued({ id: 'a', content: 'Labelled one', will_disclose: true }),
      queued({ id: 'b', content: 'Plain one', will_disclose: false }),
    ]);
    renderWithProviders(<Queue />);

    await screen.findByText('Labelled one');
    expect(screen.getAllByText(/ai-labelled/i)).toHaveLength(1);
  });
});

describe('Distribution Queue: schedule warnings (BUGS #291)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    dist.listCredentials.mockResolvedValue([]);
    dist.queue.mockResolvedValue([]);
    clients.list.mockResolvedValue([] as never);
  });

  const scheduled = (warnings?: string[]) => ({
    id: 'sp1',
    platform: 'stub',
    content: 'hi',
    status: 'pending',
    scheduled_for: '2026-02-10T00:00:00Z',
    retry_count: 0,
    is_active: true,
    will_disclose: true,
    warnings,
  });

  const submit = async () => {
    renderWithProviders(<Queue />);
    fireEvent.change(screen.getByPlaceholderText(/what do you want to post/i), {
      target: { value: 'Launch post' },
    });
    fireEvent.click(screen.getByRole('button', { name: /add to queue/i }));
    await waitFor(() => expect(dist.schedule).toHaveBeenCalled());
  };

  it('shows the warning the server returns, so a text-only publish is not a surprise', async () => {
    dist.schedule.mockResolvedValue(scheduled(["This post's visual belongs to a teammate."]));
    await submit();
    expect(await screen.findByText(/visual belongs to a teammate/i)).toBeInTheDocument();
  });

  it('shows no warning block when the server returns none', async () => {
    dist.schedule.mockResolvedValue(scheduled([]));
    await submit();
    await waitFor(() => expect(screen.queryByText(/belongs to a teammate/i)).not.toBeInTheDocument());
    expect(screen.queryByTestId('schedule-warnings')).not.toBeInTheDocument();
  });

  it('shows the server message when scheduling is rejected (e.g. over the LinkedIn limit)', async () => {
    dist.schedule.mockRejectedValue({
      response: { status: 400, data: { detail: 'LinkedIn posts are limited to 3000 characters.' } },
    });
    await submit();
    expect(await screen.findByText(/limited to 3000 characters/i)).toBeInTheDocument();
  });
});

describe('Distribution Queue — publish now conflicts', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    dist.listCredentials.mockResolvedValue([]);
    clients.list.mockResolvedValue([] as never);
    dist.queue.mockResolvedValue([
      {
        id: 'sp9',
        platform: 'linkedin',
        content: 'queued text',
        status: 'pending',
        scheduled_for: '2026-02-10T00:00:00Z',
        retry_count: 0,
        is_active: true,
        will_disclose: true,
      },
    ]);
  });

  it('surfaces the 409 PublishConflict detail on the row', async () => {
    dist.publishNow.mockRejectedValue({
      response: {
        status: 409,
        data: { detail: 'Outcome unknown - check linkedin before retrying.' },
      },
    });
    renderWithProviders(<Queue />);
    fireEvent.click(await screen.findByRole('button', { name: /publish now/i }));
    expect(await screen.findByText(/outcome unknown - check linkedin/i)).toBeInTheDocument();
  });
});

const pendingPost = (over: Record<string, unknown> = {}) => ({
  id: 'sp1',
  platform: 'stub',
  content: 'queued text',
  status: 'pending',
  scheduled_for: '2099-02-10T10:00:00Z',
  retry_count: 0,
  is_active: true,
  will_disclose: false,
  ...over,
});

const typeContent = (text: string) =>
  fireEvent.change(screen.getByPlaceholderText(/what do you want to post/i), {
    target: { value: text },
  });

describe('Distribution Queue: duplicate submits (BUGS #308)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    dist.platformInfo.mockResolvedValue({ platforms: ['stub'], limits: { stub: 5000 } });
    dist.listCredentials.mockResolvedValue([]);
    dist.queue.mockResolvedValue([]);
    dist.schedule.mockResolvedValue(pendingPost());
    clients.list.mockResolvedValue([] as never);
  });

  it('sends one request, with an idempotency key, when Add to queue is double-clicked', async () => {
    renderWithProviders(<Queue />);
    typeContent('Launch post');
    const add = screen.getByRole('button', { name: /add to queue/i });
    fireEvent.click(add);
    fireEvent.click(add);
    await waitFor(() => expect(dist.schedule).toHaveBeenCalledTimes(1));
    expect(dist.schedule).toHaveBeenCalledWith(
      expect.objectContaining({ idempotency_key: expect.stringMatching(/^[A-Za-z0-9_-]{8,64}$/) }),
    );
  });

  it('reuses the key when the same post is retried after a failure', async () => {
    dist.schedule.mockRejectedValueOnce({ response: { status: 502, data: { detail: 'down' } } });
    renderWithProviders(<Queue />);
    typeContent('Retry me');
    fireEvent.click(screen.getByRole('button', { name: /add to queue/i }));
    await screen.findByText(/down/i);
    fireEvent.click(screen.getByRole('button', { name: /add to queue/i }));
    await waitFor(() => expect(dist.schedule).toHaveBeenCalledTimes(2));
    const [first, second] = dist.schedule.mock.calls.map(([b]) => b.idempotency_key);
    expect(first).toBe(second);
  });

  it('reuses the same scheduled_for when the same post is retried (replay hashes it)', async () => {
    jest.useFakeTimers({ doNotFake: ['setTimeout', 'setInterval', 'queueMicrotask', 'nextTick'] });
    jest.setSystemTime(new Date('2026-12-20T10:00:00Z'));
    dist.schedule.mockRejectedValueOnce({ response: { status: 502, data: { detail: 'down' } } });
    renderWithProviders(<Queue />);
    typeContent('ASAP retry');
    fireEvent.click(screen.getByRole('button', { name: /add to queue/i }));
    await screen.findByText(/down/i);
    jest.setSystemTime(new Date('2026-12-20T10:05:00Z'));
    fireEvent.click(screen.getByRole('button', { name: /add to queue/i }));
    await waitFor(() => expect(dist.schedule).toHaveBeenCalledTimes(2));
    const [first, second] = dist.schedule.mock.calls.map(([b]) => b.scheduled_for);
    expect(first).toBe(second);
    jest.useRealTimers();
  });

  it('uses a new key for the next post', async () => {
    renderWithProviders(<Queue />);
    typeContent('One');
    fireEvent.click(screen.getByRole('button', { name: /add to queue/i }));
    await waitFor(() => expect(dist.schedule).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.getByPlaceholderText(/what do you want to post/i)).toHaveValue(''));
    typeContent('Two');
    fireEvent.click(screen.getByRole('button', { name: /add to queue/i }));
    await waitFor(() => expect(dist.schedule).toHaveBeenCalledTimes(2));
    const [first, second] = dist.schedule.mock.calls.map(([b]) => b.idempotency_key);
    expect(first).not.toBe(second);
  });

  it('sends one publish-now request on a double click', async () => {
    dist.queue.mockResolvedValue([pendingPost()] as never);
    dist.publishNow.mockResolvedValue(pendingPost({ status: 'posted' }) as never);
    renderWithProviders(<Queue />);
    const publish = await screen.findByRole('button', { name: /publish now/i });
    fireEvent.click(publish);
    fireEvent.click(publish);
    await waitFor(() => expect(dist.publishNow).toHaveBeenCalledTimes(1));
  });

  it('offers Try again on a failed post, which publishes it now (BUGS #351)', async () => {
    const failed = pendingPost({ status: 'failed', platform: 'bluesky', retry_count: 3 });
    dist.queue.mockResolvedValue([failed] as never);
    dist.publishNow.mockResolvedValue(pendingPost({ status: 'posted' }) as never);
    renderWithProviders(<Queue />);
    const retry = await screen.findByRole('button', { name: /^try again$/i });
    expect(screen.queryByRole('button', { name: /publish now/i })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /cancel post/i })).toBeInTheDocument();
    fireEvent.click(retry);
    await waitFor(() => expect(dist.publishNow).toHaveBeenCalledWith(failed.id, { expectedRetryCount: 3 }));
  });

  it('asks before retrying a failed post that may already be live (Codex review of 76ee1fd9)', async () => {
    const unknown = pendingPost({ status: 'failed', platform: 'linkedin', outcome_unknown: true, retry_count: 4 });
    dist.queue.mockResolvedValue([unknown] as never);
    dist.publishNow.mockResolvedValue(pendingPost({ status: 'posted' }) as never);
    renderWithProviders(<Queue />);
    expect(await screen.findByText(/may have been published on LinkedIn/i)).toBeInTheDocument();
    expect(screen.queryByText(/Check the connection in Settings/i)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /^try again$/i }));
    expect(dist.publishNow).not.toHaveBeenCalled();
    const keep = await screen.findByRole('button', { name: /don.t publish/i });
    await waitFor(() => expect(keep).toHaveFocus());
    fireEvent.click(keep);
    expect(screen.queryByRole('button', { name: /publish again/i })).not.toBeInTheDocument();
    expect(dist.publishNow).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: /^try again$/i }));
    fireEvent.click(await screen.findByRole('button', { name: /publish again/i }));
    await waitFor(() =>
      expect(dist.publishNow).toHaveBeenCalledWith(unknown.id, { acknowledgeUnknown: true, expectedRetryCount: 4 }),
    );
  });

  it('offers no publish action on a posted post', async () => {
    dist.queue.mockResolvedValue([pendingPost({ status: 'posted' })] as never);
    renderWithProviders(<Queue />);
    await screen.findByText(/posted/i);
    expect(screen.queryByRole('button', { name: /publish now|try again/i })).not.toBeInTheDocument();
  });

  describe('Publish now reports the real outcome (200 with a non-posted status)', () => {
    const publishWith = async (post: Record<string, unknown>) => {
      dist.queue.mockResolvedValue([pendingPost()] as never);
      dist.publishNow.mockResolvedValue(pendingPost(post) as never);
      renderWithProviders(<Queue />);
      fireEvent.click(await screen.findByRole('button', { name: /publish now/i }));
      await waitFor(() => expect(dist.publishNow).toHaveBeenCalledTimes(1));
      const { toast } = jest.requireMock('sonner') as { toast: Record<string, jest.Mock> };
      return toast;
    };

    beforeEach(() => {
      const { toast } = jest.requireMock('sonner') as { toast: Record<string, jest.Mock> };
      toast.success.mockClear();
      toast.error.mockClear();
      toast.info.mockClear();
    });

    it('posted: success toast, queue refreshed', async () => {
      const toast = await publishWith({ status: 'posted' });
      await waitFor(() => expect(toast.success).toHaveBeenCalledWith(expect.stringMatching(/^Published/)));
      expect(toast.error).not.toHaveBeenCalled();
      await waitFor(() => expect(dist.queue.mock.calls.length).toBeGreaterThan(1));
    });

    it('failed: fixed platform-named toast, never the server text, queue refreshed', async () => {
      const toast = await publishWith({ status: 'failed', platform: 'twitter', error_message: 'Twitter rejected the post: duplicate content' });
      await waitFor(() => expect(toast.error).toHaveBeenCalledWith(
        'Publishing failed on Twitter / X. Check the connection in Settings \u2192 Connections and try again.',
      ));
      expect(toast.success).not.toHaveBeenCalled();
      await waitFor(() => expect(dist.queue.mock.calls.length).toBeGreaterThan(1));
    });

    it.each([
      'HTTPError 401 Client Error: Unauthorized for url: https://x.example/v2?access_token=SECRET',
      "KeyError: 'x'",
      'Traceback (most recent call last): boom',
    ])('failed: raw error_message %# never reaches a toast or the page', async raw => {
      const toast = await publishWith({ status: 'failed', platform: 'linkedin', error_message: raw });
      await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
      expect(JSON.stringify(toast.error.mock.calls)).not.toMatch(/SECRET|access_token|KeyError|Traceback/);
      expect(document.body.textContent).not.toMatch(/SECRET|access_token|KeyError|Traceback/);
    });

    it.each(['pending', 'posting'])('%s: neutral message, not a success or failure', async status => {
      const toast = await publishWith({ status });
      await waitFor(() => expect(toast.info).toHaveBeenCalledWith(expect.stringMatching(/has not finished/i)));
      expect(toast.success).not.toHaveBeenCalled();
      expect(toast.error).not.toHaveBeenCalled();
      await waitFor(() => expect(dist.queue.mock.calls.length).toBeGreaterThan(1));
    });
  });

  it('disables Publish now while its request is in flight', async () => {
    dist.queue.mockResolvedValue([pendingPost()] as never);
    dist.publishNow.mockReturnValue(new Promise(() => undefined) as never);
    renderWithProviders(<Queue />);
    const publish = await screen.findByRole('button', { name: /publish now/i });
    fireEvent.click(publish);
    await waitFor(() => expect(publish).toBeDisabled());
  });

  it('shows a success toast after adding to the queue', async () => {
    const { toast } = jest.requireMock('sonner') as { toast: { success: jest.Mock } };
    renderWithProviders(<Queue />);
    typeContent('Toast me');
    fireEvent.click(screen.getByRole('button', { name: /add to queue/i }));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith(expect.stringMatching(/queue/i)));
  });
});

describe('Distribution Queue: input validation (BUGS #309)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    dist.platformInfo.mockResolvedValue({
      platforms: ['stub', 'twitter'],
      limits: { stub: 5000, twitter: 280 },
    });
    dist.listCredentials.mockResolvedValue([{ id: 'c', platform: 'twitter', is_active: true }]);
    dist.queue.mockResolvedValue([]);
    dist.schedule.mockResolvedValue(pendingPost());
    clients.list.mockResolvedValue([] as never);
  });

  it('shows a live character counter against the platform limit and blocks an over-limit post', async () => {
    renderWithProviders(<Queue />);
    await screen.findByRole('option', { name: 'twitter' });
    fireEvent.change(screen.getByDisplayValue(/demo \(test only/i), { target: { value: 'twitter' } });
    typeContent('x'.repeat(281));
    expect(await screen.findByText('281 / 280 characters')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /add to queue/i })).toBeDisabled();
    typeContent('x'.repeat(280));
    await waitFor(() => expect(screen.getByRole('button', { name: /add to queue/i })).toBeEnabled());
  });

  it('refuses a media URL that is not http(s)', async () => {
    renderWithProviders(<Queue />);
    typeContent('Has media');
    fireEvent.change(screen.getByPlaceholderText('https://…'), {
      target: { value: 'not a url javascript:alert(1)' },
    });
    expect(await screen.findByText(/starts with http/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /add to queue/i })).toBeDisabled();
    fireEvent.change(screen.getByPlaceholderText('https://…'), {
      target: { value: 'https://example.com/pic.png' },
    });
    await waitFor(() => expect(screen.getByRole('button', { name: /add to queue/i })).toBeEnabled());
  });

  it('asks before publishing a time in the past, and sends allow_past only once confirmed', async () => {
    renderWithProviders(<Queue />);
    typeContent('Late post');
    fireEvent.change(document.querySelector('input[type="datetime-local"]') as HTMLElement, {
      target: { value: '2020-01-01T10:00' },
    });
    fireEvent.click(screen.getByRole('button', { name: /add to queue/i }));
    expect(await screen.findByText(/that time has passed/i)).toBeInTheDocument();
    expect(dist.schedule).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: /publish it now/i }));
    await waitFor(() =>
      expect(dist.schedule).toHaveBeenCalledWith(expect.objectContaining({ allow_past: true })),
    );
  });

  it('lets the user back out of a past time without sending anything', async () => {
    renderWithProviders(<Queue />);
    typeContent('Late post');
    fireEvent.change(document.querySelector('input[type="datetime-local"]') as HTMLElement, {
      target: { value: '2020-01-01T10:00' },
    });
    fireEvent.click(screen.getByRole('button', { name: /add to queue/i }));
    fireEvent.click(await screen.findByRole('button', { name: /change time/i }));
    expect(screen.queryByText(/that time has passed/i)).not.toBeInTheDocument();
    expect(dist.schedule).not.toHaveBeenCalled();
  });
});

describe('Distribution Queue: cancel, edit and drafts (BUGS #309)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    dist.platformInfo.mockResolvedValue({
      platforms: ['stub', 'twitter'],
      limits: { stub: 5000, twitter: 280 },
    });
    dist.listCredentials.mockResolvedValue([]);
    clients.list.mockResolvedValue([] as never);
  });

  it('cancels a pending post after confirmation', async () => {
    dist.queue.mockResolvedValue([pendingPost()] as never);
    dist.cancelScheduled.mockResolvedValue(pendingPost({ status: 'canceled' }) as never);
    renderWithProviders(<Queue />);
    fireEvent.click(await screen.findByRole('button', { name: /cancel post/i }));
    expect(dist.cancelScheduled).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: /yes, cancel it/i }));
    await waitFor(() => expect(dist.cancelScheduled).toHaveBeenCalledWith('sp1'));
  });

  it('keeps the post when the user backs out of cancelling', async () => {
    dist.queue.mockResolvedValue([pendingPost()] as never);
    renderWithProviders(<Queue />);
    fireEvent.click(await screen.findByRole('button', { name: /cancel post/i }));
    fireEvent.click(screen.getByRole('button', { name: /keep it/i }));
    expect(dist.cancelScheduled).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: /cancel post/i })).toBeInTheDocument();
  });

  it('shows no actions on a posted or cancelled post', async () => {
    dist.queue.mockResolvedValue([
      pendingPost({ id: 'a', status: 'posted' }),
      pendingPost({ id: 'b', status: 'canceled' }),
    ] as never);
    renderWithProviders(<Queue />);
    await screen.findByText('posted');
    expect(screen.queryByRole('button', { name: /cancel post|edit|publish now/i })).not.toBeInTheDocument();
  });

  it('shows the server message when cancelling loses the race to a publish', async () => {
    dist.queue.mockResolvedValue([pendingPost()] as never);
    dist.cancelScheduled.mockRejectedValue({ response: { status: 409, data: { detail: 'Already posted' } } });
    renderWithProviders(<Queue />);
    fireEvent.click(await screen.findByRole('button', { name: /cancel post/i }));
    fireEvent.click(screen.getByRole('button', { name: /yes, cancel it/i }));
    expect(await screen.findByText(/already posted/i)).toBeInTheDocument();
  });

  it('edits the content and time of a pending post', async () => {
    dist.queue.mockResolvedValue([pendingPost()] as never);
    dist.updateScheduled.mockResolvedValue(pendingPost({ content: 'new text' }) as never);
    renderWithProviders(<Queue />);
    fireEvent.click(await screen.findByRole('button', { name: /^edit$/i }));
    const form = screen.getByRole('form', { name: /edit post sp1/i });
    const text = form.querySelector('textarea') as HTMLElement;
    fireEvent.change(text, { target: { value: 'new text' } });
    fireEvent.change(form.querySelector('input[type="datetime-local"]') as HTMLElement, {
      target: { value: '2099-03-01T09:00' },
    });
    fireEvent.click(screen.getByRole('button', { name: /save changes/i }));
    await waitFor(() =>
      expect(dist.updateScheduled).toHaveBeenCalledWith(
        'sp1',
        expect.objectContaining({ content: 'new text', scheduled_for: expect.any(String) }),
      ),
    );
  });

  it('counts characters in the edit form against the platform limit', async () => {
    dist.queue.mockResolvedValue([pendingPost({ platform: 'twitter' })] as never);
    renderWithProviders(<Queue />);
    await waitFor(() => expect(dist.platformInfo).toHaveBeenCalled());
    fireEvent.click(await screen.findByRole('button', { name: /^edit$/i }));
    const form = screen.getByRole('form', { name: /edit post sp1/i });
    fireEvent.change(form.querySelector('textarea') as HTMLElement, { target: { value: 'x'.repeat(300) } });
    expect(await screen.findByText('300 / 280 characters')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /save changes/i })).toBeDisabled();
  });

  it('labels a draft as not scheduled, offers no Publish now, and queues it with a platform', async () => {
    dist.queue.mockResolvedValue([pendingPost({ status: 'draft' })] as never);
    dist.updateScheduled.mockResolvedValue(pendingPost() as never);
    dist.listCredentials.mockResolvedValue([
      { id: 'c', platform: 'twitter', is_active: true },
    ] as never);
    renderWithProviders(<Queue />);
    await screen.findByText('draft');
    await screen.findByRole('option', { name: 'twitter' });
    expect(screen.getByText(/not scheduled/i)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /publish now/i })).not.toBeInTheDocument();
    fireEvent.click(within(screen.getByRole('list')).getByRole('button', { name: /^add to queue$/i }));
    const form = screen.getByRole('form', { name: /edit post sp1/i });
    fireEvent.change(form.querySelector('select') as HTMLElement, { target: { value: 'twitter' } });
    fireEvent.change(form.querySelector('input[type="datetime-local"]') as HTMLElement, {
      target: { value: '2099-03-01T09:00' },
    });
    fireEvent.click(within(form).getByRole('button', { name: /^add to queue$/i }));
    await waitFor(() =>
      expect(dist.updateScheduled).toHaveBeenCalledWith(
        'sp1',
        expect.objectContaining({ queue: true, platform: 'twitter' }),
      ),
    );
  });

  it('asks before queueing a draft at a time that has passed', async () => {
    dist.queue.mockResolvedValue([
      pendingPost({ status: 'draft', scheduled_for: '2020-01-01T00:00:00Z' }),
    ] as never);
    renderWithProviders(<Queue />);
    await screen.findByText('draft');
    fireEvent.click(within(screen.getByRole('list')).getByRole('button', { name: /^add to queue$/i }));
    const form = screen.getByRole('form', { name: /edit post sp1/i });
    fireEvent.submit(form);
    expect(await screen.findByText(/that time has passed/i)).toBeInTheDocument();
    expect(dist.updateScheduled).not.toHaveBeenCalled();
  });
});

describe('Distribution Queue: dry-run links (Bug #311)', () => {
  const posted = (url: string | null) => ({
    id: 'sp9',
    platform: 'stub',
    content: 'Published in dry run',
    status: 'posted',
    scheduled_for: '2026-02-10T00:00:00Z',
    posted_at: '2026-02-10T00:00:05Z',
    platform_url: url,
    error_message: null,
    retry_count: 0,
    is_active: false,
    will_disclose: false,
  });

  beforeEach(() => {
    jest.clearAllMocks();
    dist.listCredentials.mockResolvedValue([]);
    clients.list.mockResolvedValue([]);
    dist.platformInfo.mockResolvedValue({ platforms: ['stub'], limits: { stub: 5000 } });
  });

  it('never links to the stub.local host; says it was a dry run instead', async () => {
    dist.queue.mockResolvedValue([posted('https://stub.local/post/abc')] as never);
    renderWithProviders(<Queue />);
    await screen.findByText('Published in dry run');
    expect(screen.queryByRole('link', { name: /view published post/i })).not.toBeInTheDocument();
    expect(screen.getByText(/dry run: nothing was published/i)).toBeInTheDocument();
  });

  it('still links real published posts', async () => {
    dist.queue.mockResolvedValue([{ ...posted('https://x.com/a/1'), platform: 'twitter' }] as never);
    renderWithProviders(<Queue />);
    const link = await screen.findByRole('link', { name: /view published post/i });
    expect(link).toHaveAttribute('href', 'https://x.com/a/1');
  });
});

describe('Distribution Queue: failed load (final review F1)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    dist.listCredentials.mockResolvedValue([]);
    clients.list.mockResolvedValue([] as never);
  });

  it('shows the error with a retry instead of "Nothing queued yet."', async () => {
    dist.queue.mockRejectedValue({
      response: { status: 429, data: { error: { message: 'Slow down', retry_after: 30 } } },
    });
    renderWithProviders(<Queue />);
    const alerts = await screen.findAllByText(/couldn't load the queue/i);
    expect(alerts.length).toBeGreaterThanOrEqual(1);
    expect(screen.queryByText(/nothing queued yet/i)).not.toBeInTheDocument();

    dist.queue.mockResolvedValue([]);
    fireEvent.click(screen.getAllByRole('button', { name: /retry/i })[0]);
    expect(await screen.findByText(/nothing queued yet/i)).toBeInTheDocument();
  });
});

describe('Distribution Queue: times use the preferred timezone (final review F4)', () => {
  const savePrefs = (timezone: string) =>
    localStorage.setItem(
      'cj:settings:preferences',
      JSON.stringify({ timezone, compactView: false, autoRefresh: true }),
    );

  beforeEach(() => {
    jest.clearAllMocks();
    localStorage.clear();
    dist.platformInfo.mockResolvedValue({ platforms: ['stub'], limits: { stub: 5000 } });
    dist.listCredentials.mockResolvedValue([]);
    clients.list.mockResolvedValue([] as never);
    // Kiritimati (UTC+14) differs from any zone a CI runner or dev machine uses.
    savePrefs('Pacific/Kiritimati');
  });

  afterEach(() => localStorage.clear());

  it('edits a pending post in the same zone the row displays, so an untouched time is not moved', async () => {
    dist.queue.mockResolvedValue([pendingPost({ scheduled_for: '2099-02-10T10:00:00Z' })] as never);
    dist.updateScheduled.mockResolvedValue(pendingPost() as never);
    renderWithProviders(<Queue />);
    fireEvent.click(await screen.findByRole('button', { name: /^edit$/i }));
    const form = screen.getByRole('form', { name: /edit post sp1/i });
    const when = form.querySelector('input[type="datetime-local"]') as HTMLInputElement;
    // 10:00 UTC is 00:00 the next day in UTC+14.
    expect(when.value).toBe('2099-02-11T00:00');
    expect(within(form).getByText(/Pacific\/Kiritimati/)).toBeInTheDocument();

    fireEvent.change(when, { target: { value: '2099-02-11T01:30' } });
    fireEvent.click(screen.getByRole('button', { name: /save changes/i }));
    await waitFor(() =>
      expect(dist.updateScheduled).toHaveBeenCalledWith(
        'sp1',
        expect.objectContaining({ scheduled_for: '2099-02-10T11:30:00.000Z' }),
      ),
    );
  });

  it('schedules a new post at the wall-clock time in the preferred zone', async () => {
    dist.queue.mockResolvedValue([]);
    dist.schedule.mockResolvedValue(pendingPost() as never);
    renderWithProviders(<Queue />);
    expect(await screen.findByText(/Pacific\/Kiritimati/)).toBeInTheDocument();
    fireEvent.change(screen.getByPlaceholderText(/what do you want to post/i), {
      target: { value: 'Zoned post' },
    });
    fireEvent.change(document.querySelector('input[type="datetime-local"]') as HTMLElement, {
      target: { value: '2099-03-01T09:00' },
    });
    fireEvent.click(screen.getByRole('button', { name: /add to queue/i }));
    await waitFor(() =>
      expect(dist.schedule).toHaveBeenCalledWith(
        expect.objectContaining({ scheduled_for: '2099-02-28T19:00:00.000Z' }),
      ),
    );
  });
});

describe('Distribution Queue: honest wording and wrapping (QA-1223 issue-015, issue-042)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    dist.listCredentials.mockResolvedValue([]);
    clients.list.mockResolvedValue([] as never);
  });

  it('wraps a 300-char unbroken token instead of widening the page (issue-015)', async () => {
    const token = 'x'.repeat(300);
    dist.queue.mockResolvedValue([pendingPost({ content: token })] as never);
    renderWithProviders(<Queue />);
    const body = await screen.findByText(token);
    expect(body).toHaveClass('break-words');
    expect(body.className).toMatch(/overflow-wrap:anywhere/);
    expect(body).not.toHaveClass('truncate');
    // The flex column holding the text must be allowed to shrink below its content width.
    expect(body.parentElement).toHaveClass('min-w-0');
  });

  it('toasts "Post updated" when an existing pending post is edited (issue-042)', async () => {
    const { toast } = jest.requireMock('sonner') as { toast: { success: jest.Mock } };
    dist.queue.mockResolvedValue([pendingPost()] as never);
    dist.updateScheduled.mockResolvedValue(pendingPost({ content: 'new text' }) as never);
    renderWithProviders(<Queue />);
    fireEvent.click(await screen.findByRole('button', { name: /^edit$/i }));
    const form = screen.getByRole('form', { name: /edit post sp1/i });
    fireEvent.change(form.querySelector('textarea') as HTMLElement, { target: { value: 'new text' } });
    fireEvent.click(screen.getByRole('button', { name: /save changes/i }));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Post updated'));
    expect(toast.success).not.toHaveBeenCalledWith('Post queued');
  });
});

describe('Distribution Queue: failures and feedback (#341)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    dist.listCredentials.mockResolvedValue([]);
    clients.list.mockResolvedValue([] as never);
    dist.queue.mockResolvedValue([pendingPost()] as never);
  });

  it('a very long media URL is refused up front with a message, not an endless spinner', async () => {
    renderWithProviders(<Queue />);
    await screen.findByText('queued text');
    typeContent('Hello');
    fireEvent.change(screen.getByPlaceholderText('https://…'), {
      target: { value: `https://cdn.example.com/${'a'.repeat(2000)}` },
    });
    expect(await screen.findByText(/too long/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /add to queue/i })).toBeDisabled();
    expect(dist.schedule).not.toHaveBeenCalled();
  });

  it('a failed Add to queue toasts and the button is usable again', async () => {
    const { toast } = jest.requireMock('sonner') as { toast: { error: jest.Mock; success: jest.Mock } };
    dist.schedule.mockRejectedValue({ response: { status: 500, data: {} } });
    renderWithProviders(<Queue />);
    await screen.findByText('queued text');
    typeContent('Hello');
    fireEvent.click(screen.getByRole('button', { name: /add to queue/i }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.getByRole('button', { name: /add to queue/i })).toBeEnabled());
  });

  it('Publish now toasts success and the row shows when it was posted, not the old future date', async () => {
    const { toast } = jest.requireMock('sonner') as { toast: { error: jest.Mock; success: jest.Mock } };
    dist.publishNow.mockResolvedValue(pendingPost({ status: 'posted' }) as never);
    dist.queue
      .mockResolvedValueOnce([pendingPost()] as never)
      .mockResolvedValue([
        pendingPost({ status: 'posted', posted_at: '2026-12-24T15:00:00Z', scheduled_for: '2099-02-10T10:00:00Z' }),
      ] as never);
    renderWithProviders(<Queue />);
    fireEvent.click(await screen.findByRole('button', { name: /publish now/i }));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith(expect.stringMatching(/published/i)));
    expect(await screen.findByText(/posted dec 24, 2026/i)).toBeInTheDocument();
    expect(screen.queryByText(/2099/)).not.toBeInTheDocument();
  });

  it('a failed Publish now toasts', async () => {
    const { toast } = jest.requireMock('sonner') as { toast: { error: jest.Mock; success: jest.Mock } };
    dist.publishNow.mockRejectedValue({ response: { status: 500, data: {} } });
    renderWithProviders(<Queue />);
    fireEvent.click(await screen.findByRole('button', { name: /publish now/i }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
  });
});

describe('Distribution Queue: failed rows never show raw server errors (#341)', () => {
  it('a failed post whose error_message carries a token URL renders a fixed message', async () => {
    dist.listCredentials.mockResolvedValue([] as never);
    clients.list.mockResolvedValue([] as never);
    dist.queue.mockResolvedValue([
      {
        id: 'p9', platform: 'linkedin', content: 'hello', status: 'failed',
        scheduled_for: '2030-01-01T10:00:00Z', will_disclose: false,
        error_message: 'HTTPError 401 Client Error: Unauthorized for url: https://x?access_token=SECRET',
      },
    ] as never);
    renderWithProviders(<Queue />);
    expect(await screen.findByText(/Publishing failed on LinkedIn/)).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/SECRET|access_token|Unauthorized/);
  });

  it('a pending or posted post with a stale error_message shows no failure line', async () => {
    dist.listCredentials.mockResolvedValue([] as never);
    clients.list.mockResolvedValue([] as never);
    dist.queue.mockResolvedValue([
      {
        id: 'p10', platform: 'linkedin', content: 'retry me', status: 'pending',
        scheduled_for: '2030-01-01T10:00:00Z', will_disclose: false,
        error_message: 'previous attempt timed out',
      },
      {
        id: 'p11', platform: 'linkedin', content: 'went out', status: 'posted',
        scheduled_for: '2030-01-01T10:00:00Z', posted_at: '2030-01-01T10:00:05Z',
        will_disclose: false, error_message: 'outcome unknown, later confirmed',
      },
    ] as never);
    renderWithProviders(<Queue />);
    expect(await screen.findByText('retry me')).toBeInTheDocument();
    expect(screen.queryByText(/Publishing failed on/)).not.toBeInTheDocument();
  });
});

describe('Distribution Queue: cancel confirmation focus (QA-1223)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    dist.platformInfo.mockResolvedValue({
      platforms: ['stub', 'twitter'],
      limits: { stub: 5000, twitter: 280 },
    });
    dist.listCredentials.mockResolvedValue([]);
    clients.list.mockResolvedValue([] as never);
    dist.queue.mockResolvedValue([pendingPost()] as never);
  });

  it('moves focus into the confirmation and returns it to the trigger on Keep it', async () => {
    renderWithProviders(<Queue />);
    fireEvent.click(await screen.findByRole('button', { name: /cancel post/i }));
    await waitFor(() => expect(screen.getByRole('button', { name: /keep it/i })).toHaveFocus());
    fireEvent.click(screen.getByRole('button', { name: /keep it/i }));
    await waitFor(() => expect(screen.getByRole('button', { name: /cancel post/i })).toHaveFocus());
  });

  it('Escape in the confirmation backs out and returns focus to the trigger', async () => {
    renderWithProviders(<Queue />);
    fireEvent.click(await screen.findByRole('button', { name: /cancel post/i }));
    const keep = await screen.findByRole('button', { name: /keep it/i });
    fireEvent.keyDown(keep, { key: 'Escape' });
    await waitFor(() => expect(screen.getByRole('button', { name: /cancel post/i })).toHaveFocus());
    expect(dist.cancelScheduled).not.toHaveBeenCalled();
  });
});
