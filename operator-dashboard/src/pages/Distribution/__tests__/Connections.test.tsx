import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import Connections from '@/pages/Distribution/Connections';
import { distributionApi } from '@/api/distribution';
import { clientsApi } from '@/api/clients';
import { renderWithProviders } from '@/test-utils';

jest.mock('@/api/distribution', () => ({
  distributionApi: {
    oauthStatus: jest.fn(),
    listCredentials: jest.fn(),
    oauthStart: jest.fn(),
    deleteCredential: jest.fn(),
    patchCredential: jest.fn(),
    connect: jest.fn(),
  },
}));
jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock('@/api/clients', () => ({ clientsApi: { list: jest.fn() } }));

const dist = distributionApi as jest.Mocked<typeof distributionApi>;
const clients = clientsApi as jest.Mocked<typeof clientsApi>;

describe('Distribution Connections — per-client OAuth (MULTICLIENT-01)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    dist.oauthStatus.mockResolvedValue({ all: ['linkedin', 'twitter'], configured: ['linkedin'] });
    dist.listCredentials.mockResolvedValue([
      {
        id: 'cr1',
        platform: 'linkedin',
        client_id: 'c1',
        display_name: 'LinkedIn — Acme',
        is_active: true,
      },
    ]);
    dist.oauthStart.mockResolvedValue('https://oauth/authorize');
    clients.list.mockResolvedValue([
      { id: 'c1', name: 'Acme', businessDescription: '', createdAt: '2026-01-01T00:00:00Z' },
      { id: 'c2', name: 'Globex', businessDescription: '', createdAt: '2026-01-01T00:00:00Z' },
    ] as never);
  });

  it('starts OAuth scoped to the selected client', async () => {
    const { wrapper } = renderWithProviders();
    render(<Connections />, { wrapper });

    // Pick Globex — which has NO existing LinkedIn credential, so Connect is available.
    await waitFor(() => expect(screen.getByRole('option', { name: 'Globex' })).toBeInTheDocument());
    fireEvent.change(screen.getByLabelText(/connect a new account for/i), {
      target: { value: 'c2' },
    });

    // Click the (only enabled) Connect button — LinkedIn is configured.
    const connectBtns = screen.getAllByRole('button', { name: 'Connect' });
    const enabled = connectBtns.find((b) => !(b as HTMLButtonElement).disabled)!;
    fireEvent.click(enabled);

    await waitFor(() => expect(dist.oauthStart).toHaveBeenCalledWith('linkedin', 'c2'));
  });

  it('offers Reconnect (not a fresh Connect) for an already-connected scope', async () => {
    const { wrapper } = renderWithProviders();
    render(<Connections />, { wrapper });

    // Select Acme — which already has an active LinkedIn credential (cr1).
    await waitFor(() => expect(screen.getByRole('option', { name: 'Acme' })).toBeInTheDocument());
    fireEvent.change(screen.getByLabelText(/connect a new account for/i), {
      target: { value: 'c1' },
    });

    // The LinkedIn card relabels to "Reconnect" and stays enabled (save_credential upserts).
    const reconnect = await screen.findByRole('button', { name: 'Reconnect' });
    expect(reconnect).not.toBeDisabled();
    fireEvent.click(reconnect);
    await waitFor(() => expect(dist.oauthStart).toHaveBeenCalledWith('linkedin', 'c1'));
  });

  it('lets an INACTIVE credential be reconnected (recovery path)', async () => {
    dist.listCredentials.mockResolvedValue([
      { id: 'cr1', platform: 'linkedin', client_id: 'c1', display_name: 'LI', is_active: false },
    ]);
    const { wrapper } = renderWithProviders();
    render(<Connections />, { wrapper });

    await waitFor(() => expect(screen.getByRole('option', { name: 'Acme' })).toBeInTheDocument());
    fireEvent.change(screen.getByLabelText(/connect a new account for/i), {
      target: { value: 'c1' },
    });

    // Inactive → still reconnectable from this page (no delete-first required).
    const reconnect = await screen.findByRole('button', { name: 'Reconnect' });
    expect(reconnect).not.toBeDisabled();
    fireEvent.click(reconnect);
    await waitFor(() => expect(dist.oauthStart).toHaveBeenCalledWith('linkedin', 'c1'));
  });

  it('connects Bluesky via app password, scoped to the selected client', async () => {
    dist.connect.mockResolvedValue({
      id: 'bs1',
      platform: 'bluesky',
      client_id: 'c2',
      account_ref: 'me.bsky.social',
      is_active: true,
    });
    const { wrapper } = renderWithProviders();
    render(<Connections />, { wrapper });

    // Scope the new connection to Globex.
    await waitFor(() => expect(screen.getByRole('option', { name: 'Globex' })).toBeInTheDocument());
    fireEvent.change(screen.getByLabelText(/connect a new account for/i), {
      target: { value: 'c2' },
    });

    // Fill the Bluesky app-password form and submit.
    fireEvent.change(screen.getByLabelText(/handle/i), {
      target: { value: 'me.bsky.social' },
    });
    fireEvent.change(screen.getByLabelText(/app password/i), {
      target: { value: 'abcd-efgh-ijkl-mnop' },
    });
    // Target the Bluesky card's own Connect button (scoped to its input grid) so we don't
    // accidentally click an OAuth-grid Connect that's also enabled at this scope.
    const grid = screen.getByLabelText(/app password/i).closest('div.grid') as HTMLElement;
    fireEvent.click(within(grid).getByRole('button', { name: 'Connect' }));

    await waitFor(() =>
      expect(dist.connect).toHaveBeenCalledWith({
        platform: 'bluesky',
        access_token: 'abcd-efgh-ijkl-mnop',
        account_ref: 'me.bsky.social',
        display_name: 'me.bsky.social',
        client_id: 'c2',
      }),
    );
  });

  it('disables the Bluesky Connect until handle + app password are provided', async () => {
    const { wrapper } = renderWithProviders();
    render(<Connections />, { wrapper });

    // Scope to the Bluesky card's grid (contains both inputs + its Connect button) so the
    // assertion is about the Bluesky button specifically, not the OAuth-grid Connects.
    await waitFor(() => expect(screen.getByLabelText(/app password/i)).toBeInTheDocument());
    const grid = screen.getByLabelText(/app password/i).closest('div.grid') as HTMLElement;
    const bskyConnect = within(grid).getByRole('button', { name: 'Connect' });

    expect(bskyConnect).toBeDisabled(); // both fields empty
    fireEvent.change(screen.getByLabelText(/handle/i), { target: { value: 'me.bsky.social' } });
    expect(bskyConnect).toBeDisabled(); // handle only — still incomplete
    fireEvent.change(screen.getByLabelText(/app password/i), { target: { value: 'pw' } });
    expect(bskyConnect).not.toBeDisabled(); // both provided
  });

  it('exposes an account_ref editor for Threads/Pinterest credentials', async () => {
    dist.listCredentials.mockResolvedValue([
      { id: 'th1', platform: 'threads', client_id: null, display_name: 'Threads', is_active: true },
      { id: 'pi1', platform: 'pinterest', client_id: null, display_name: 'Pins', is_active: true },
    ]);
    const { wrapper } = renderWithProviders();
    render(<Connections />, { wrapper });

    // Both new platforms need a per-account identifier the OAuth callback can't capture, so
    // the connection list must surface the editor (else they'd be connectable but unpublishable).
    await waitFor(() => expect(screen.getByText('Threads user id')).toBeInTheDocument());
    expect(screen.getByText('Board id')).toBeInTheDocument();
  });

  it('labels each existing credential with its client', async () => {
    const { wrapper } = renderWithProviders();
    render(<Connections />, { wrapper });

    // The connected LinkedIn credential is shown under its client "Acme".
    await waitFor(() => expect(screen.getByText('LinkedIn — Acme')).toBeInTheDocument());
    // "Acme" appears both as a client option and as the credential's client badge.
    expect(screen.getAllByText('Acme').length).toBeGreaterThan(1);
  });
});

describe('A connect click always has a visible effect (#356)', () => {
  const { toast } = jest.requireMock('sonner') as { toast: { error: jest.Mock } };
  beforeEach(() => {
    jest.clearAllMocks();
    dist.listCredentials.mockResolvedValue([]);
    clients.list.mockResolvedValue([]);
  });

  it('an unconfigured platform says it is not set up instead of showing a dead Connect', async () => {
    dist.oauthStatus.mockResolvedValue({ all: ['linkedin', 'twitter'], configured: ['linkedin'] });
    const { wrapper } = renderWithProviders();
    render(<Connections />, { wrapper });

    const notSetUp = await screen.findByRole('button', { name: 'Not set up' });
    expect(notSetUp).toBeDisabled();
    // Only the configured platform (LinkedIn) and Bluesky offer a "Connect" button.
    expect(screen.getAllByRole('button', { name: 'Connect' })).toHaveLength(2);
    expect(screen.getByText(/Twitter \/ X isn.t set up on this server yet/i)).toBeInTheDocument();
  });

  it('says so up front when no OAuth platform is set up, and points to Bluesky', async () => {
    dist.oauthStatus.mockResolvedValue({ all: ['linkedin', 'twitter'], configured: [] });
    const { wrapper } = renderWithProviders();
    render(<Connections />, { wrapper });

    expect(
      await screen.findByText(/no sign-in platforms are set up on this server yet/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/you can still connect bluesky below/i)).toBeInTheDocument();
  });

  it('a failed OAuth start shows an error instead of nothing', async () => {
    dist.oauthStatus.mockResolvedValue({ all: ['linkedin'], configured: ['linkedin'] });
    dist.oauthStart.mockRejectedValue({
      response: { status: 400, data: { detail: 'linkedin OAuth is not configured on this server' } },
    });
    const { wrapper } = renderWithProviders();
    render(<Connections />, { wrapper });

    // Wait for the LinkedIn card (Bluesky's disabled Connect renders before status loads).
    await waitFor(() => expect(screen.getAllByRole('button', { name: 'Connect' })).toHaveLength(2));
    fireEvent.click(screen.getAllByRole('button', { name: 'Connect' })[0]);
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
    expect(String(toast.error.mock.calls[0][0])).toMatch(/couldn.t start connecting linkedin/i);
  });

  it('the Bluesky form says what it needs while Connect is disabled', async () => {
    dist.oauthStatus.mockResolvedValue({ all: [], configured: [] });
    const { wrapper } = renderWithProviders();
    render(<Connections />, { wrapper });

    const hint = await screen.findByText(/enter your handle and app password to connect/i);
    const grid = screen.getByLabelText(/app password/i).closest('div.grid') as HTMLElement;
    const btn = within(grid).getByRole('button', { name: 'Connect' });
    expect(btn).toBeDisabled();
    expect(btn).toHaveAttribute('aria-describedby', hint.id);

    fireEvent.change(screen.getByLabelText('Handle'), { target: { value: 'me.bsky.social' } });
    fireEvent.change(screen.getByLabelText('App password'), { target: { value: 'pw' } });
    expect(screen.queryByText(/enter your handle and app password to connect/i)).toBeNull();
  });
});

describe('Bluesky Connect (#341)', () => {
  const { toast } = jest.requireMock('sonner') as { toast: { error: jest.Mock } };
  beforeEach(() => {
    jest.clearAllMocks();
    dist.oauthStatus.mockResolvedValue({ all: ['bluesky'], configured: [] });
    dist.listCredentials.mockResolvedValue([]);
    clients.list.mockResolvedValue([]);
  });

  async function fill() {
    const { wrapper } = renderWithProviders();
    render(<Connections />, { wrapper });
    fireEvent.change(await screen.findByLabelText('Handle'), { target: { value: 'me.bsky.social' } });
    fireEvent.change(screen.getByLabelText('App password'), { target: { value: 'xxxx-xxxx-xxxx-xxxx' } });
    const btns = screen.getAllByRole('button', { name: 'Connect' });
    return btns[btns.length - 1];
  }

  it('double-click connects once', async () => {
    dist.connect.mockImplementation(() => new Promise((r) => setTimeout(() => r({} as never), 50)));
    const btn = await fill();
    fireEvent.click(btn);
    fireEvent.click(btn);
    await waitFor(() => expect(dist.connect).toHaveBeenCalledTimes(1));
  });

  it('a 500 toasts a friendly error and Connect is usable again', async () => {
    dist.connect.mockRejectedValue({ response: { status: 500, data: {} } });
    const btn = await fill();
    fireEvent.click(btn);
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(btn).toBeEnabled());
  });
});
