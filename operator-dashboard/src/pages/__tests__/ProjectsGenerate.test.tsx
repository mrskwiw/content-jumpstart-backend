/**
 * BUGS #339: the Projects row "Generate" always shows its outcome, and a double-click
 * starts at most one generation.
 */

import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import '@testing-library/jest-dom';
import { toast } from 'sonner';
import Projects from '@/pages/Projects';
import { renderWithProviders } from '@/test-utils';
import { projectsApi } from '@/api/projects';
import { generatorApi } from '@/api/generator';

jest.mock('@/api/projects', () => ({ projectsApi: { list: jest.fn() } }));
jest.mock('@/api/generator', () => ({ generatorApi: { generateAll: jest.fn() } }));
jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn(), info: jest.fn() } }));

const project = {
  id: 'proj-1',
  clientId: 'c1',
  name: 'Delta Retail',
  status: 'ready',
  templates: [],
  platforms: ['linkedin'],
};

/** An axios-shaped error with the given status, body and headers. */
function httpError(status: number, data: unknown = {}, headers: Record<string, string> = {}) {
  return Object.assign(new Error(`Request failed with status code ${status}`), {
    response: { status, data, headers },
  });
}

async function clickGenerate() {
  const { wrapper } = renderWithProviders();
  render(<Projects />, { wrapper });
  const button = await screen.findByRole('button', { name: /^generate$/i });
  fireEvent.click(button);
  return button;
}

/** The single error toast's message. */
async function errorToast(): Promise<string> {
  await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
  return String((toast.error as jest.Mock).mock.calls[0][0]);
}

describe('Projects row Generate (#339)', () => {
  let alertSpy: jest.SpyInstance;

  beforeEach(() => {
    jest.clearAllMocks();
    (projectsApi.list as jest.Mock).mockResolvedValue({ items: [project], total: 1 });
    alertSpy = jest.spyOn(window, 'alert').mockImplementation(() => {});
  });

  afterEach(() => alertSpy.mockRestore());

  it('success: confirms the generation started', async () => {
    (generatorApi.generateAll as jest.Mock).mockResolvedValue({ id: 'run-1', projectId: 'proj-1' });
    await clickGenerate();
    await waitFor(() => expect(toast.success).toHaveBeenCalledTimes(1));
    expect(String((toast.success as jest.Mock).mock.calls[0][0])).toMatch(/generation started.*Delta Retail/i);
    expect(toast.error).not.toHaveBeenCalled();
    expect(alertSpy).not.toHaveBeenCalled();
  });

  it('404: says the project no longer exists', async () => {
    (generatorApi.generateAll as jest.Mock).mockRejectedValue(
      httpError(404, { detail: 'Project proj-1 not found' })
    );
    await clickGenerate();
    expect(await errorToast()).toBe('This project no longer exists');
    expect(alertSpy).not.toHaveBeenCalled();
  });

  it('429: says when to try again, from Retry-After', async () => {
    (generatorApi.generateAll as jest.Mock).mockRejectedValue(
      httpError(429, { detail: 'Rate limit exceeded' }, { 'retry-after': '42' })
    );
    await clickGenerate();
    expect(await errorToast()).toBe('Too many requests — try again in 42 s');
  });

  it('429 without Retry-After: still a clear message', async () => {
    (generatorApi.generateAll as jest.Mock).mockRejectedValue(httpError(429));
    await clickGenerate();
    expect(await errorToast()).toBe('Too many requests — try again in a moment');
  });

  it('500: a friendly error with no server internals', async () => {
    (generatorApi.generateAll as jest.Mock).mockRejectedValue(
      httpError(500, { detail: "KeyError: 'template_quantities' Traceback (most recent call last)" })
    );
    await clickGenerate();
    const message = await errorToast();
    expect(message).toMatch(/couldn.t start generation/i);
    expect(message).not.toMatch(/KeyError|Traceback|status code/i);
  });

  it('402: passes the backend credit message through', async () => {
    (generatorApi.generateAll as jest.Mock).mockRejectedValue(
      httpError(402, { detail: 'Insufficient credits. Required: 150 credits for 30 posts.' })
    );
    await clickGenerate();
    expect(await errorToast()).toMatch(/Insufficient credits/);
  });

  it('is disabled while pending, and a double-click sends exactly one POST', async () => {
    let resolve: (v: unknown) => void = () => {};
    (generatorApi.generateAll as jest.Mock).mockImplementation(
      () => new Promise((r) => { resolve = r; })
    );
    const { wrapper } = renderWithProviders();
    render(<Projects />, { wrapper });
    const button = await screen.findByRole('button', { name: /^generate$/i });
    fireEvent.click(button);
    fireEvent.click(button); // same tick: before React re-renders the disabled state
    await waitFor(() => expect(screen.getByRole('button', { name: /starting/i })).toBeDisabled());
    fireEvent.click(screen.getByRole('button', { name: /starting/i }));
    expect(generatorApi.generateAll).toHaveBeenCalledTimes(1);

    resolve({ id: 'run-1', projectId: 'proj-1' });
    await waitFor(() => expect(screen.getByRole('button', { name: /^generate$/i })).toBeEnabled());
    expect(generatorApi.generateAll).toHaveBeenCalledTimes(1);
  });
});
