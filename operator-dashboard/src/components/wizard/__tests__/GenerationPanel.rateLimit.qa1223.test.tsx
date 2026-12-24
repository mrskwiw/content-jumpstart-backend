/** QA-1223: a 429 on Generate All says how long to wait, not "Request failed with status code 429". */
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { GenerationPanel } from '../GenerationPanel';
import { generatorApi } from '@/api/generator';
import { creditsApi } from '@/api/credits';
import { renderWithProviders } from '@/test-utils';
import { rateLimited, serverError } from '@/__tests__/setup/httpErrors';

jest.mock('sonner', () => ({ toast: Object.assign(jest.fn(), { success: jest.fn(), error: jest.fn(), info: jest.fn() }) }));
jest.mock('@/api/generator', () => ({ generatorApi: { generateAll: jest.fn() } }));
jest.mock('@/api/runs', () => ({ runsApi: { get: jest.fn() } }));
jest.mock('@/api/credits', () => ({ creditsApi: { getBalance: jest.fn() } }));
jest.mock('@/api/media', () => ({ mediaApi: { createImagePosts: jest.fn() } }));
jest.mock('@/components/costs', () => ({ TokenUsageDisplay: () => null }));

function renderPanel() {
  const { wrapper } = renderWithProviders();
  render(<GenerationPanel projectId="proj-1" clientId="cl-1" templateQuantities={{ 1: 3 }} />, { wrapper });
}

describe('GenerationPanel start failure (QA-1223)', () => {
  let alertSpy: jest.SpyInstance;
  beforeEach(() => {
    jest.clearAllMocks();
    alertSpy = jest.spyOn(window, 'alert').mockImplementation(() => undefined);
    (creditsApi.getBalance as jest.Mock).mockResolvedValue({ balance: 500 });
  });
  afterEach(() => alertSpy.mockRestore());

  it('429 with Retry-After: 45 shows the wait time, once, without raw axios text', async () => {
    (generatorApi.generateAll as jest.Mock).mockRejectedValue(rateLimited(45));
    renderPanel();
    const button = await screen.findByRole('button', { name: /generate all/i });
    await waitFor(() => expect(button).toBeEnabled());
    fireEvent.click(button);
    expect(await screen.findByText(/try again in 45 seconds/i)).toBeInTheDocument();
    expect(screen.queryByText(/status code 429/i)).not.toBeInTheDocument();
    expect(alertSpy).not.toHaveBeenCalled();
  });

  it('a 500 shows a friendly message, not the axios text', async () => {
    (generatorApi.generateAll as jest.Mock).mockRejectedValue(serverError());
    renderPanel();
    const button = await screen.findByRole('button', { name: /generate all/i });
    await waitFor(() => expect(button).toBeEnabled());
    fireEvent.click(button);
    expect(await screen.findByText(/internal server error|server error/i)).toBeInTheDocument();
    expect(screen.queryByText(/status code 500/i)).not.toBeInTheDocument();
  });
});
