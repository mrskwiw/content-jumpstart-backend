/** QA-1223 fix round: a paid research run in the wizard needs a saved client so its result is kept. */
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { renderWithProviders } from '@/test-utils';
import { ClientResearchSection } from '../ClientResearchSection';
import { clientResearchApi } from '@/api/clientResearch';
import '@testing-library/jest-dom';

jest.mock('@/api/clientResearch', () => ({ clientResearchApi: { researchBrief: jest.fn() } }));
const api = clientResearchApi as jest.Mocked<typeof clientResearchApi>;
const HINT = 'Save the client first so the research result is kept.';

function setup(clientId?: string) {
  const { wrapper } = renderWithProviders();
  const view = (id?: string) => (
    <ClientResearchSection
      businessName="Acme"
      location="Austin"
      creditBalance={1000}
      clientId={id}
      requireSavedClient
      onApply={jest.fn()}
    />
  );
  const result = render(view(clientId), { wrapper });
  fireEvent.click(screen.getByRole('button', { name: /research this client/i }));
  return { ...result, view };
}

describe('Research waits for a saved client in the wizard', () => {
  beforeEach(() => jest.clearAllMocks());

  it('new client: button disabled, hint visible, no request', () => {
    setup();
    const btn = screen.getByRole('button', { name: /research — 200 credits/i });
    expect(btn).toBeDisabled();
    expect(screen.getByText(HINT)).toBeInTheDocument();
    fireEvent.click(btn);
    expect(api.researchBrief).not.toHaveBeenCalled();
  });

  it('after save: enabled and the request carries the clientId', async () => {
    api.researchBrief.mockResolvedValue({
      brief: {}, rawBrief: {}, confidence: {}, sources: [], durationSeconds: 1, stubMode: false, creditCost: 200,
    });
    const { rerender, view } = setup();
    rerender(view('c-9'));
    expect(screen.queryByText(HINT)).not.toBeInTheDocument();
    const btn = screen.getByRole('button', { name: /research — 200 credits/i });
    expect(btn).toBeEnabled();
    fireEvent.click(btn);
    await waitFor(() =>
      expect(api.researchBrief).toHaveBeenCalledWith(expect.objectContaining({ clientId: 'c-9' })),
    );
  });
});
