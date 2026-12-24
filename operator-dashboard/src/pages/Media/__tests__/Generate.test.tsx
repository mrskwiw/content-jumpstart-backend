import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import MediaGenerate from '@/pages/Media/Generate';
import { mediaApi, PipelinesInfo } from '@/api/media';
import { renderWithProviders } from '@/test-utils';

jest.mock('@/api/media', () => ({
  mediaApi: {
    pipelines: jest.fn(),
    generate: jest.fn(),
  },
}));

const mockedPipelines = mediaApi.pipelines as jest.Mock;
const mockedGenerate = mediaApi.generate as jest.Mock;

const NAMES = ['gen_image', 'talking_head', 'cinematic', 'audio_only', 'audio_clean', 'audio_master', 'dub'];

/** Availability fixture: the named types are available, the rest are not. */
function info(
  available: string[],
  reason = 'Not set up on this workspace',
  dryRun = false,
): PipelinesInfo {
  return {
    pipelines: {},
    image_credits: 10,
    dry_run: dryRun,
    availability: Object.fromEntries(
      NAMES.map((n) => [
        n,
        available.includes(n) ? { available: true, reason: null } : { available: false, reason },
      ]),
    ),
  };
}

function renderPage() {
  const { wrapper } = renderWithProviders();
  render(<MediaGenerate />, { wrapper });
}

describe('MediaGenerate — availability comes from the server (MEDIA-WIZARD-01 step 9)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockedGenerate.mockResolvedValue({
      estimate: { pipeline: 'gen_image', stages: [], total_cost_cents: 5 },
      confirmed: false,
    });
  });

  it('with nothing available, says media generation is coming soon and disables the form', async () => {
    mockedPipelines.mockResolvedValue(info([]));
    renderPage();
    expect(await screen.findByText(/media generation is coming soon/i)).toBeInTheDocument();
    const submit = screen.getByRole('button', { name: /coming soon/i });
    expect(submit).toBeDisabled();
    fireEvent.click(submit);
    expect(mockedGenerate).not.toHaveBeenCalled();
  });

  it('lists every type and labels the unavailable ones "Coming soon" (disabled)', async () => {
    mockedPipelines.mockResolvedValue(info(['talking_head']));
    renderPage();
    const video = await screen.findByRole('option', { name: /talking-head video \(heygen\)$/i });
    expect(video).not.toBeDisabled();
    for (const label of [/cinematic/i, /voiceover/i, /clean/i, /master/i, /dub/i]) {
      const opt = screen.getByRole('option', { name: label });
      expect(opt).toBeDisabled();
      expect(opt.textContent).toMatch(/coming soon/i);
    }
  });

  it('defaults to an available type and lets it be estimated', async () => {
    mockedPipelines.mockResolvedValue(info(['talking_head']));
    renderPage();
    const script = await screen.findByPlaceholderText(/what should it say/i);
    await waitFor(() => expect(script).not.toBeDisabled());
    fireEvent.change(script, { target: { value: 'Welcome to the team.' } });
    fireEvent.click(screen.getByRole('button', { name: /estimate cost/i }));
    await waitFor(() =>
      expect(mockedGenerate).toHaveBeenCalledWith(
        expect.objectContaining({ pipeline: 'talking_head', confirm: false }),
      ),
    );
  });

  it('Bug #305: moves focus to the cost estimate once it appears', async () => {
    mockedPipelines.mockResolvedValue(info(['talking_head']));
    renderPage();
    const script = await screen.findByPlaceholderText(/what should it say/i);
    await waitFor(() => expect(script).not.toBeDisabled());
    fireEvent.change(script, { target: { value: 'Welcome to the team.' } });
    fireEvent.click(screen.getByRole('button', { name: /estimate cost/i }));
    const panel = await screen.findByLabelText('Cost estimate');
    await waitFor(() => expect(panel).toHaveFocus());
  });

  it('does not offer Image (Flux) here; it explains images come from posts and links to Content Review (#303)', async () => {
    mockedPipelines.mockResolvedValue(info(['gen_image', 'talking_head']));
    renderPage();
    const link = await screen.findByRole('link', { name: /content review/i });
    expect(screen.getByRole('option', { name: /^talking-head video \(heygen\)$/i })).toBeInTheDocument();
    expect(screen.queryByRole('option', { name: /image \(flux\)/i })).not.toBeInTheDocument();
    expect(screen.getByText(/add visual/i)).toBeInTheDocument();
    expect(link).toHaveAttribute('href', '/dashboard/content-review');
    // Codex review of cd781ac: an image-only workspace is not "coming soon".
    expect(screen.queryByText(/media generation is coming soon/i)).not.toBeInTheDocument();
  });

  it('an image-only workspace still explains where images are made', async () => {
    mockedPipelines.mockResolvedValue(info(['gen_image']));
    renderPage();
    expect(await screen.findByRole('link', { name: /content review/i })).toBeInTheDocument();
    expect(screen.queryByText(/media generation is coming soon/i)).not.toBeInTheDocument();
  });

  it('Bug #303: Estimate cost with an empty script shows an inline error, a summary, aria and focus', async () => {
    mockedPipelines.mockResolvedValue(info(['talking_head']));
    renderPage();
    const button = await screen.findByRole('button', { name: /estimate cost/i });
    await waitFor(() => expect(button).toBeEnabled());
    fireEvent.click(button);

    const script = screen.getByRole('textbox', { name: /script/i });
    expect(await screen.findByRole('alert')).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent('Script is required');
    expect(script).toHaveAttribute('aria-invalid', 'true');
    expect(script.getAttribute('aria-describedby')).toBe('media-script-error');
    expect(document.getElementById('media-script-error')).toHaveTextContent('Script is required');
    expect(script).toHaveFocus();
    expect(mockedGenerate).not.toHaveBeenCalled();
  });

  it('Bug #303: the error clears once a script is entered and the estimate then runs', async () => {
    mockedPipelines.mockResolvedValue(info(['talking_head']));
    renderPage();
    const button = await screen.findByRole('button', { name: /estimate cost/i });
    await waitFor(() => expect(button).toBeEnabled());
    fireEvent.click(button);
    const script = await screen.findByRole('textbox', { name: /script/i });
    fireEvent.change(script, { target: { value: 'Hello world' } });
    expect(script).not.toHaveAttribute('aria-invalid');
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    fireEvent.click(button);
    await waitFor(() =>
      expect(mockedGenerate).toHaveBeenCalledWith(
        expect.objectContaining({ pipeline: 'talking_head', confirm: false }),
      ),
    );
  });

  it('Bug #303: voiceover-only ops require a source asset id inline', async () => {
    mockedPipelines.mockResolvedValue(info(['audio_clean']));
    renderPage();
    const button = await screen.findByRole('button', { name: /estimate cost/i });
    await waitFor(() => expect(button).toBeEnabled());
    fireEvent.click(button);
    expect(await screen.findByRole('alert')).toHaveTextContent('Source asset id is required');
    expect(document.getElementById('media-source-asset-error')).toHaveTextContent('Source asset id is required');
    expect(screen.getByPlaceholderText(/asset id from a previous job/i)).toHaveFocus();
  });

  it('shows the server reason for unavailable types (administrators get the missing key)', async () => {
    mockedPipelines.mockResolvedValue(info(['audio_only'], 'Not set up on this workspace: needs HEYGEN_API_KEY'));
    renderPage();
    expect((await screen.findAllByText(/needs HEYGEN_API_KEY/)).length).toBeGreaterThan(0);
  });

  it('a failed availability check is an error with Retry, not "coming soon" (#341); nothing is submittable', async () => {
    mockedPipelines.mockRejectedValue(new Error('boom'));
    renderPage();
    expect(await screen.findByText(/couldn't load media generation options/i)).toBeInTheDocument();
    expect(screen.queryByText(/coming soon/i)).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /estimate cost/i })).not.toBeInTheDocument();
  });
});

describe('MediaGenerate — dry-run instance (Bug #307)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockedGenerate.mockResolvedValue({
      estimate: {
        pipeline: 'talking_head',
        stages: [{ kind: 'talking_head', provider: 'heygen', cost_cents: 250 }],
        total_cost_cents: 250,
      },
      confirmed: false,
    });
  });

  async function estimate() {
    const script = await screen.findByPlaceholderText(/what should it say/i);
    await waitFor(() => expect(script).not.toBeDisabled());
    fireEvent.change(script, { target: { value: 'Hello' } });
    fireEvent.click(screen.getByRole('button', { name: /estimate cost/i }));
    return screen.findByLabelText('Cost estimate');
  }

  it('shows a dry-run notice and a zero-credit cost, with no provider dollars or billing claim', async () => {
    mockedPipelines.mockResolvedValue(info(['talking_head'], undefined, true));
    renderPage();
    expect(await screen.findByText(/dry-run mode/i)).toBeInTheDocument();
    const panel = await estimate();
    expect(panel).toHaveTextContent(/0 credits/i);
    expect(panel).not.toHaveTextContent(/\$2\.50/);
    expect(panel).not.toHaveTextContent(/billed per provider/i);
  });

  it('on a live instance shows no dry-run notice and keeps the provider estimate', async () => {
    mockedPipelines.mockResolvedValue(info(['talking_head']));
    renderPage();
    const panel = await estimate();
    expect(screen.queryByText(/dry-run mode/i)).not.toBeInTheDocument();
    expect(panel).toHaveTextContent(/\$2\.50/);
    expect(panel).toHaveTextContent(/billed per provider/i);
    // A live instance has no dry-run credit line; it must not claim "0 credits".
    expect(panel).not.toHaveTextContent(/credit cost/i);
  });
});

describe('MediaGenerate: one confirm starts one run (BUGS #308)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockedPipelines.mockResolvedValue(info(['talking_head']));
    mockedGenerate.mockImplementation(async (body: { confirm: boolean }) =>
      body.confirm
        ? {
            estimate: { pipeline: 'talking_head', stages: [], total_cost_cents: 250 },
            confirmed: true,
            root_job: { id: 'j1', pipeline_run_id: 'run1' },
          }
        : {
            estimate: {
              pipeline: 'talking_head',
              stages: [{ kind: 'talking_head', provider: 'heygen', cost_cents: 250 }],
              total_cost_cents: 250,
            },
            confirmed: false,
          },
    );
  });

  async function toConfirm() {
    renderPage();
    const script = await screen.findByPlaceholderText(/what should it say/i);
    await waitFor(() => expect(script).not.toBeDisabled());
    fireEvent.change(script, { target: { value: 'Hello' } });
    fireEvent.click(screen.getByRole('button', { name: /estimate cost/i }));
    return screen.findByRole('button', { name: /confirm & start/i });
  }

  const confirmCalls = () =>
    mockedGenerate.mock.calls.filter(([b]) => (b as { confirm: boolean }).confirm);

  it('sends one request with an idempotency key when the button is double-clicked', async () => {
    const confirm = await toConfirm();
    fireEvent.click(confirm);
    fireEvent.click(confirm);
    await waitFor(() => expect(confirmCalls()).toHaveLength(1));
    expect((confirmCalls()[0][0] as { idempotency_key?: string }).idempotency_key).toMatch(
      /^[A-Za-z0-9_-]{8,64}$/,
    );
  });

  it('disables the button while the request is in flight', async () => {
    let release: (v: unknown) => void = () => undefined;
    mockedGenerate.mockImplementation(
      (body: { confirm: boolean }) =>
        new Promise((resolve) => {
          if (!body.confirm) {
            resolve({
              estimate: { pipeline: 'talking_head', stages: [], total_cost_cents: 250 },
              confirmed: false,
            });
          } else {
            release = resolve;
          }
        }),
    );
    const confirm = await toConfirm();
    fireEvent.click(confirm);
    await waitFor(() => expect(confirm).toBeDisabled());
    release({ estimate: {}, confirmed: true, root_job: { id: 'j1', pipeline_run_id: 'r' } });
  });

  it('reuses the key when a failed confirm is retried', async () => {
    mockedGenerate.mockImplementation(async (body: { confirm: boolean }) => {
      if (!body.confirm) {
        return {
          estimate: { pipeline: 'talking_head', stages: [], total_cost_cents: 250 },
          confirmed: false,
        };
      }
      throw { response: { status: 502, data: { detail: 'try again' } } };
    });
    const confirm = await toConfirm();
    fireEvent.click(confirm);
    await waitFor(() => expect(confirmCalls()).toHaveLength(1));
    await waitFor(() => expect(confirm).not.toBeDisabled());
    fireEvent.click(confirm);
    await waitFor(() => expect(confirmCalls()).toHaveLength(2));
    const keys = confirmCalls().map(([b]) => (b as { idempotency_key?: string }).idempotency_key);
    expect(keys[0]).toBeTruthy();
    expect(keys[0]).toBe(keys[1]);
  });

  it('says when to retry a rate-limited confirm, and keeps the over-budget prefix (final review F3)', async () => {
    const { toast } = await import('sonner');
    const errorSpy = jest.spyOn(toast, 'error');
    try {
      mockedGenerate.mockImplementation(async (body: { confirm: boolean }) => {
        if (!body.confirm) {
          return { estimate: { pipeline: 'talking_head', stages: [], total_cost_cents: 250 }, confirmed: false };
        }
        throw { response: { status: 429, data: { error: { message: 'Rate limit exceeded', retry_after: 30 } } } };
      });
      const confirm = await toConfirm();
      fireEvent.click(confirm);
      await waitFor(() => expect(errorSpy).toHaveBeenCalledWith(expect.stringMatching(/try again in 30 seconds/i)));

      mockedGenerate.mockImplementation(async (body: { confirm: boolean }) => {
        if (!body.confirm) {
          return { estimate: { pipeline: 'talking_head', stages: [], total_cost_cents: 250 }, confirmed: false };
        }
        throw { response: { status: 402, data: { detail: 'monthly cap reached' } } };
      });
      await waitFor(() => expect(confirm).not.toBeDisabled());
      fireEvent.click(confirm);
      await waitFor(() => expect(errorSpy).toHaveBeenCalledWith('Over budget: monthly cap reached'));
    } finally {
      errorSpy.mockRestore();
    }
  });

  it('refreshes the credit balance after a confirmed start (final review F7)', async () => {
    const { QueryClient } = await import('@tanstack/react-query');
    const spy = jest.spyOn(QueryClient.prototype, 'invalidateQueries');
    try {
      const confirm = await toConfirm();
      fireEvent.click(confirm);
      await waitFor(() => expect(confirmCalls()).toHaveLength(1));
      await waitFor(() => expect(spy).toHaveBeenCalledWith({ queryKey: ['credits'] }));
    } finally {
      spy.mockRestore();
    }
  });
});

describe('MediaGenerate: script length limit (Bug #311)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockedGenerate.mockResolvedValue({
      estimate: { pipeline: 'talking_head', stages: [], total_cost_cents: 5 },
      confirmed: false,
    });
  });

  it('blocks an over-long script with a message and a counter, without calling the API', async () => {
    mockedPipelines.mockResolvedValue({ ...info(['talking_head']), max_script_chars: 5000 });
    renderPage();
    const script = await screen.findByPlaceholderText(/what should it say/i);
    await waitFor(() => expect(script).not.toBeDisabled());
    fireEvent.change(script, { target: { value: 'x'.repeat(5001) } });
    expect(screen.getByText(/5,001 \/ 5,000/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /estimate cost/i }));
    expect((await screen.findAllByText(/too long/i)).length).toBeGreaterThan(0);
    expect(mockedGenerate).not.toHaveBeenCalled();
  });
});
