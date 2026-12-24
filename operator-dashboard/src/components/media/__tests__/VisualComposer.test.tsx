import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { VisualComposer, type ComposerPost } from '@/components/media/VisualComposer';
import { mediaApi } from '@/api/media';
import { creditsApi } from '@/api/credits';
import { postsApi } from '@/api/posts';
import { renderWithProviders } from '@/test-utils';
import { CREDITS_PER_IMAGE_PROMPT } from '@/config/pricing';

jest.mock('@/api/media', () => ({
  TERMINAL_JOB_STATUSES: ['done', 'failed', 'canceled'],
  mediaApi: {
    pipelines: jest.fn(),
    visualPrompts: jest.fn(),
    createVisuals: jest.fn(),
    visualStatus: jest.fn(),
    setPostVisual: jest.fn(),
  },
}));
jest.mock('@/api/credits', () => ({
  creditsApi: { getBalance: jest.fn() },
}));

jest.mock('@/api/posts', () => ({
  postsApi: { updateAltText: jest.fn() },
}));

const m = mediaApi as jest.Mocked<typeof mediaApi>;
const balance = creditsApi.getBalance as jest.Mock;

const POSTS: ComposerPost[] = [
  { id: 'p1', content: 'Lighthouses keep ships safe.', targetPlatform: 'linkedin' },
  { id: 'p2', content: 'Teamwork in a storm.', targetPlatform: 'twitter' },
];

function available(on: boolean) {
  m.pipelines.mockResolvedValue({
    pipelines: {},
    image_credits: 10,
    availability: { gen_image: on ? { available: true, reason: null } : { available: false, reason: 'Not set up on this workspace' } },
  });
}

function renderComposer(props: Partial<React.ComponentProps<typeof VisualComposer>> = {}) {
  const { wrapper } = renderWithProviders();
  return render(<VisualComposer posts={POSTS} {...props} />, { wrapper });
}

beforeEach(() => {
  jest.clearAllMocks();
  available(true);
  balance.mockResolvedValue({ balance: 100 });
  m.visualStatus.mockResolvedValue([]);
  m.visualPrompts.mockImplementation(async (ids: string[]) =>
    ids.map((id) => ({ post_id: id, prompt: `prompt for ${id}`, width: 1024, height: 1024 })),
  );
  m.createVisuals.mockResolvedValue({ batch_id: 'b1', images: 2, credits: 20, job_ids: ['j1', 'j2'], confirmed: true });
  m.setPostVisual.mockResolvedValue(undefined);
});

async function writePrompts() {
  fireEvent.click(await screen.findByRole('button', { name: /write image prompts/i }));
  return screen.findAllByRole('textbox', { name: /image prompt/i });
}

describe('VisualComposer prompt-writing cost label (issue-034)', () => {
  it('says prompts are free only because the backend charges nothing for them', async () => {
    // Mirrors backend/services/media/visuals.py write_prompts ("Spends tokens, never credits";
    // tests/integration/test_media_visuals.py::test_prompts_spend_no_credits).
    expect(CREDITS_PER_IMAGE_PROMPT).toBe(0);
    renderComposer();
    expect(await screen.findByText(/writing prompts is free/i)).toBeInTheDocument();
    fireEvent.click(await screen.findByRole('button', { name: /write image prompts/i }));
    await screen.findAllByRole('textbox', { name: /image prompt/i });
    expect(balance).toHaveBeenCalled();
  });
});

describe('VisualComposer (MEDIA-WIZARD-01 step 6)', () => {
  it('shows "Coming soon" and never writes prompts when images are unavailable', async () => {
    available(false);
    renderComposer();
    expect(await screen.findByText(/coming soon/i)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /write image prompts/i })).not.toBeInTheDocument();
    expect(m.visualPrompts).not.toHaveBeenCalled();
  });

  it('preselects every post, writes one editable prompt each, and shows the cost', async () => {
    renderComposer();
    const boxes = await writePrompts();
    expect(m.visualPrompts).toHaveBeenCalledWith(['p1', 'p2']);
    expect(boxes).toHaveLength(2);
    expect(boxes[0]).toHaveValue('prompt for p1');
    expect(screen.getByText(/2 images · 20 credits/i)).toBeInTheDocument();
  });

  it('only writes prompts for the posts left selected', async () => {
    renderComposer();
    fireEvent.click(await screen.findByRole('checkbox', { name: /teamwork in a storm/i }));
    await writePrompts();
    expect(m.visualPrompts).toHaveBeenCalledWith(['p1']);
    expect(screen.getByText(/1 image · 10 credits/i)).toBeInTheDocument();
  });

  it('generates with the edited prompts and an idempotency key', async () => {
    renderComposer();
    const boxes = await writePrompts();
    fireEvent.change(boxes[1], { target: { value: 'a ship in a storm, cinematic' } });
    fireEvent.click(screen.getByRole('button', { name: /generate 2 images/i }));
    await waitFor(() => expect(m.createVisuals).toHaveBeenCalled());
    const [items, key] = m.createVisuals.mock.calls[0];
    expect(items).toEqual([
      { post_id: 'p1', prompt: 'prompt for p1' },
      { post_id: 'p2', prompt: 'a ship in a storm, cinematic' },
    ]);
    expect(typeof key).toBe('string');
    expect((key as string).length).toBeGreaterThanOrEqual(8);
  });

  it('reuses the same idempotency key when retrying a failed confirm', async () => {
    m.createVisuals.mockRejectedValueOnce(new Error('network down'));
    renderComposer();
    await writePrompts();
    fireEvent.click(screen.getByRole('button', { name: /generate 2 images/i }));
    await screen.findByRole('alert');
    fireEvent.click(screen.getByRole('button', { name: /generate 2 images/i }));
    await waitFor(() => expect(m.createVisuals).toHaveBeenCalledTimes(2));
    expect(m.createVisuals.mock.calls[0][1]).toBe(m.createVisuals.mock.calls[1][1]);
  });

  it('blocks generating when the balance is too low', async () => {
    balance.mockResolvedValue({ balance: 15 });
    renderComposer();
    await writePrompts();
    expect(await screen.findByText(/not enough credits/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /generate 2 images/i })).toBeDisabled();
  });

  it("shows the server's reason on a 402", async () => {
    m.createVisuals.mockRejectedValue({ response: { status: 402, data: { detail: 'over the cap 10¢' } } });
    renderComposer();
    await writePrompts();
    fireEvent.click(screen.getByRole('button', { name: /generate 2 images/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/over the cap 10¢/);
  });

  it('lets the user choose a finished image as the post visual', async () => {
    m.visualStatus.mockResolvedValue([
      {
        post_id: 'p1',
        media_asset_id: null,
        visual_url: null,
        jobs: [{ id: 'j1', status: 'done', asset_id: 'a1', thumbnail_url: 'https://img/1.png', error: null }],
      },
      { post_id: 'p2', media_asset_id: null, visual_url: null, jobs: [] },
    ]);
    const onChosen = jest.fn();
    renderComposer({ onChosen });
    const use = await screen.findByRole('button', { name: /use this image/i });
    fireEvent.click(use);
    await waitFor(() => expect(m.setPostVisual).toHaveBeenCalledWith('p1', 'a1'));
    await waitFor(() => expect(onChosen).toHaveBeenCalledWith('p1', 'a1'));
  });

  it('marks the chosen image and shows rendering and failed states', async () => {
    m.visualStatus.mockResolvedValue([
      {
        post_id: 'p1',
        media_asset_id: 'a1',
        visual_url: 'https://img/1.png',
        jobs: [
          { id: 'j3', status: 'processing', asset_id: null, thumbnail_url: null, error: null },
          { id: 'j2', status: 'failed', asset_id: null, thumbnail_url: null, error: 'Flux Error' },
          { id: 'j1', status: 'done', asset_id: 'a1', thumbnail_url: 'https://img/1.png', error: null },
        ],
      },
    ]);
    renderComposer({ posts: [POSTS[0]] });
    const gallery = await screen.findByRole('region', { name: /images/i });
    expect(within(gallery).getByText(/rendering/i)).toBeInTheDocument();
    expect(within(gallery).getByText(/couldn.t make this image/i)).toBeInTheDocument();
    expect(within(gallery).getByText(/chosen/i)).toBeInTheDocument();
  });

  it('regenerates one post with its last prompt', async () => {
    m.visualStatus.mockResolvedValue([
      {
        post_id: 'p1',
        media_asset_id: null,
        visual_url: null,
        jobs: [{ id: 'j1', status: 'done', asset_id: 'a1', thumbnail_url: 'https://img/1.png', error: null }],
      },
    ]);
    renderComposer({ posts: [POSTS[0]] });
    await writePrompts();
    fireEvent.click(await screen.findByRole('button', { name: /regenerate/i }));
    await waitFor(() => expect(m.createVisuals).toHaveBeenCalled());
    expect(m.createVisuals.mock.calls[0][0]).toEqual([{ post_id: 'p1', prompt: 'prompt for p1' }]);
  });

  it('reuses the regeneration key after a failed regenerate (Codex review of c90f6f6)', async () => {
    m.visualStatus.mockResolvedValue([
      {
        post_id: 'p1',
        media_asset_id: null,
        visual_url: null,
        jobs: [{ id: 'j1', status: 'done', asset_id: 'a1', thumbnail_url: 'https://img/1.png', error: null }],
      },
    ]);
    m.createVisuals.mockRejectedValueOnce(new Error('response lost'));
    renderComposer({ posts: [POSTS[0]] });
    await writePrompts();
    fireEvent.click(await screen.findByRole('button', { name: /regenerate/i }));
    await screen.findByRole('alert');
    fireEvent.click(screen.getByRole('button', { name: /regenerate/i }));
    await waitFor(() => expect(m.createVisuals).toHaveBeenCalledTimes(2));
    expect(m.createVisuals.mock.calls[0][1]).toBe(m.createVisuals.mock.calls[1][1]);
  });

  it('a single post is selectable even when it is not preselected (Codex review of c90f6f6)', async () => {
    renderComposer({ posts: [POSTS[0]], preselectedIds: [] });
    const write = await screen.findByRole('button', { name: /write image prompts/i });
    expect(write).not.toBeDisabled();
  });

  const doneStatus = [
    {
      post_id: 'p1',
      media_asset_id: null,
      visual_url: null,
      jobs: [{ id: 'j1', status: 'done', asset_id: 'a1', thumbnail_url: 'https://img/1.png', error: null }],
    },
  ];

  it('ignores a second Regenerate click while the first is still preparing (Codex review of d41b44a)', async () => {
    m.visualStatus.mockResolvedValue(doneStatus);
    let release: (v: unknown) => void = () => {};
    m.visualPrompts.mockImplementationOnce(
      () => new Promise((r) => { release = r; }) as ReturnType<typeof m.visualPrompts>,
    );
    renderComposer({ posts: [POSTS[0]] });
    const regen = await screen.findByRole('button', { name: /regenerate/i });
    fireEvent.click(regen);
    fireEvent.click(regen);
    release([{ post_id: 'p1', prompt: 'fresh prompt', width: 1024, height: 1024 }]);
    await waitFor(() => expect(m.createVisuals).toHaveBeenCalledTimes(1));
    expect(m.visualPrompts).toHaveBeenCalledTimes(1);
  });

  it('a changed prompt after a failed regenerate is a new request with a new key (Codex review of d41b44a)', async () => {
    m.visualStatus.mockResolvedValue(doneStatus);
    m.createVisuals.mockRejectedValueOnce(new Error('response lost'));
    renderComposer({ posts: [POSTS[0]] });
    const [box] = await writePrompts();
    fireEvent.click(await screen.findByRole('button', { name: /regenerate/i }));
    await screen.findByRole('alert');
    fireEvent.change(box, { target: { value: 'an edited prompt' } });
    fireEvent.click(screen.getByRole('button', { name: /regenerate/i }));
    await waitFor(() => expect(m.createVisuals).toHaveBeenCalledTimes(2));
    expect(m.createVisuals.mock.calls[1][0]).toEqual([{ post_id: 'p1', prompt: 'an edited prompt' }]);
    expect(m.createVisuals.mock.calls[0][1]).not.toBe(m.createVisuals.mock.calls[1][1]);
  });

  it('an edited Generate after a lost response gets a new key; an unchanged retry keeps it (Codex review of 1bc21d0)', async () => {
    m.createVisuals.mockRejectedValueOnce(new Error('response lost')).mockRejectedValueOnce(new Error('again'));
    renderComposer();
    const boxes = await writePrompts();
    const generate = () => fireEvent.click(screen.getByRole('button', { name: /generate 2 images/i }));
    generate();
    await waitFor(() => expect(m.createVisuals).toHaveBeenCalledTimes(1));
    await screen.findByRole('alert');
    generate(); // unchanged retry
    await waitFor(() => expect(m.createVisuals).toHaveBeenCalledTimes(2));
    await screen.findByRole('alert');
    fireEvent.change(boxes[0], { target: { value: 'edited after the failure' } });
    generate(); // changed request
    await waitFor(() => expect(m.createVisuals).toHaveBeenCalledTimes(3));
    const keys = m.createVisuals.mock.calls.map((c) => c[1]);
    expect(keys[0]).toBe(keys[1]);
    expect(keys[2]).not.toBe(keys[1]);
  });

  it('keeps the key of every unresolved request, so going back to A replays A (Codex review of e747e07)', async () => {
    m.createVisuals
      .mockRejectedValueOnce(new Error('A lost'))
      .mockRejectedValueOnce(new Error('B lost'));
    renderComposer();
    const boxes = await writePrompts();
    const generate = () => fireEvent.click(screen.getByRole('button', { name: /generate 2 images/i }));
    generate(); // A
    await waitFor(() => expect(m.createVisuals).toHaveBeenCalledTimes(1));
    await screen.findByRole('alert');
    fireEvent.change(boxes[0], { target: { value: 'prompt B' } });
    generate(); // B
    await waitFor(() => expect(m.createVisuals).toHaveBeenCalledTimes(2));
    await screen.findByRole('alert');
    fireEvent.change(boxes[0], { target: { value: 'prompt for p1' } });
    generate(); // A again
    await waitFor(() => expect(m.createVisuals).toHaveBeenCalledTimes(3));
    const keys = m.createVisuals.mock.calls.map((c) => c[1]);
    expect(keys[2]).toBe(keys[0]);
    expect(keys[1]).not.toBe(keys[0]);
  });

  it('Generate and Regenerate never share a key, even with the same prompt (Codex review of 8bc4465)', async () => {
    m.visualStatus.mockResolvedValue(doneStatus);
    m.createVisuals.mockRejectedValueOnce(new Error('generate lost'));
    renderComposer({ posts: [POSTS[0]] });
    await writePrompts();
    fireEvent.click(screen.getByRole('button', { name: /generate 1 image/i }));
    await waitFor(() => expect(m.createVisuals).toHaveBeenCalledTimes(1));
    await screen.findByRole('alert');
    fireEvent.click(screen.getByRole('button', { name: /regenerate/i }));
    await waitFor(() => expect(m.createVisuals).toHaveBeenCalledTimes(2));
    fireEvent.click(screen.getByRole('button', { name: /generate 1 image/i })); // retry the lost Generate
    await waitFor(() => expect(m.createVisuals).toHaveBeenCalledTimes(3));
    const keys = m.createVisuals.mock.calls.map((c) => c[1]);
    expect(keys[1]).not.toBe(keys[0]);
    expect(keys[2]).toBe(keys[0]);
  });
});

describe('VisualComposer required posts (MEDIA-WIZARD-02)', () => {
  it('keeps a required post selected: its checkbox is checked and locked', async () => {
    renderComposer({ preselectedIds: [], requiredIds: ['p2'] });
    const locked = await screen.findByRole('checkbox', { name: /teamwork in a storm/i });
    expect(locked).toBeChecked();
    expect(locked).toBeDisabled();
    await writePrompts();
    expect(m.visualPrompts).toHaveBeenCalledWith(['p2']);
  });

  it('names a caption-less image post instead of showing a blank label', async () => {
    renderComposer({
      posts: [
        { id: 'i1', content: '', targetPlatform: 'instagram', isImagePost: true },
        POSTS[0],
      ],
    });
    expect(await screen.findByRole('checkbox', { name: /image post \(no caption yet\)/i })).toBeInTheDocument();
  });
});

describe('VisualComposer alt text (MEDIA-FOLLOWUPS task 9)', () => {
  const ALT_LABEL = /alt text \(describes the image for screen readers\)/i;
  const job = { id: 'j1', status: 'done', asset_id: 'a1', thumbnail_url: 'https://img/1.png', error: null };
  const update = postsApi.updateAltText as jest.Mock;

  function chosenStatus() {
    m.visualStatus.mockResolvedValue([
      { post_id: 'p1', media_asset_id: 'a1', visual_url: 'https://img/1.png', jobs: [job] },
    ]);
  }

  it('shows alt text field only after an image is chosen', async () => {
    m.visualStatus.mockResolvedValue([
      { post_id: 'p1', media_asset_id: null, visual_url: null, jobs: [job] },
    ]);
    renderComposer({ posts: [POSTS[0]] });
    await screen.findByRole('button', { name: /use this image/i });
    expect(screen.queryByLabelText(ALT_LABEL)).not.toBeInTheDocument();
    chosenStatus();
    const { wrapper } = renderWithProviders();
    render(<VisualComposer posts={[{ ...POSTS[0], imageAltText: 'Existing alt' }]} />, { wrapper });
    expect(await screen.findByLabelText(ALT_LABEL)).toHaveValue('Existing alt');
  });

  it('prefills alt text from the chosen visual response', async () => {
    m.visualStatus.mockResolvedValue([
      { post_id: 'p1', media_asset_id: null, visual_url: null, jobs: [job] },
    ]);
    m.setPostVisual.mockResolvedValue({ imageAltText: 'A barista pouring coffee' });
    renderComposer({ posts: [POSTS[0]] });
    fireEvent.click(await screen.findByRole('button', { name: /use this image/i }));
    expect(await screen.findByLabelText(ALT_LABEL)).toHaveValue('A barista pouring coffee');
  });

  it('saves alt text on blur', async () => {
    chosenStatus();
    update.mockResolvedValue({ imageAltText: 'A barista' });
    renderComposer({ posts: [POSTS[0]] });
    const box = await screen.findByLabelText(ALT_LABEL);
    fireEvent.change(box, { target: { value: 'A barista' } });
    fireEvent.blur(box);
    await waitFor(() => expect(update).toHaveBeenCalledWith('p1', 'A barista'));
    expect(await screen.findByText('Saved')).toBeInTheDocument();
    fireEvent.blur(box); // unchanged: no second save
    expect(update).toHaveBeenCalledTimes(1);
  });

  it('shows server error when alt text save fails', async () => {
    chosenStatus();
    update.mockRejectedValue({ response: { status: 422, data: { detail: 'Alt text is too long.' } } });
    renderComposer({ posts: [POSTS[0]] });
    const box = await screen.findByLabelText(ALT_LABEL);
    fireEvent.change(box, { target: { value: 'x' } });
    fireEvent.blur(box);
    expect(await screen.findByText('Alt text is too long.')).toBeInTheDocument();
  });

  it('shows alt text for a post with a chosen visual but no jobs', async () => {
    m.visualStatus.mockResolvedValue([
      { post_id: 'p1', media_asset_id: 'a1', visual_url: 'https://img/1.png', jobs: [] },
    ]);
    renderComposer({ posts: [{ ...POSTS[0], imageAltText: 'Kept alt' }] });
    expect(await screen.findByLabelText(ALT_LABEL)).toHaveValue('Kept alt');
  });

  it('saves a pending alt text edit when the composer unmounts', async () => {
    chosenStatus();
    update.mockResolvedValue({ imageAltText: 'Late edit' });
    const { wrapper } = renderWithProviders();
    const view = render(<VisualComposer posts={[POSTS[0]]} />, { wrapper });
    fireEvent.change(await screen.findByLabelText(ALT_LABEL), { target: { value: 'Late edit' } });
    view.unmount();
    await waitFor(() => expect(update).toHaveBeenCalledWith('p1', 'Late edit'));
  });

  it('logs a failed save-on-close instead of swallowing it (final review)', async () => {
    chosenStatus();
    const failure = new Error('Network Error');
    update.mockRejectedValue(failure);
    const logged = jest.spyOn(console, 'error').mockImplementation(() => {});
    try {
      const { wrapper } = renderWithProviders();
      const view = render(<VisualComposer posts={[POSTS[0]]} />, { wrapper });
      fireEvent.change(await screen.findByLabelText(ALT_LABEL), { target: { value: 'Late edit' } });
      view.unmount();
      await waitFor(() =>
        expect(logged).toHaveBeenCalledWith(expect.stringMatching(/alt text/i), failure),
      );
    } finally {
      logged.mockRestore();
    }
  });

  it('caps input at 1000 characters', async () => {
    chosenStatus();
    renderComposer({ posts: [POSTS[0]] });
    const box = await screen.findByLabelText(ALT_LABEL);
    expect(box).toHaveAttribute('maxlength', '1000');
    fireEvent.change(box, { target: { value: 'y'.repeat(1200) } });
    expect((box as HTMLTextAreaElement).value).toHaveLength(1000);
  });
});
