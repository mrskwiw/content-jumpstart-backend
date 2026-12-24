import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { renderWithProviders } from '@/test-utils';
import { ClientResearchSection } from '../ClientResearchSection';
import { clientResearchApi } from '@/api/clientResearch';
import '@testing-library/jest-dom';

jest.mock('@/api/clientResearch', () => ({
  clientResearchApi: { researchBrief: jest.fn() },
}));

const api = clientResearchApi as jest.Mocked<typeof clientResearchApi>;

function setup() {
  const { wrapper, client } = renderWithProviders();
  const spy = jest.spyOn(client, 'invalidateQueries');
  render(
    <ClientResearchSection businessName="Acme" location="Austin" creditBalance={1000} onApply={jest.fn()} />,
    { wrapper }
  );
  fireEvent.click(screen.getByRole('button', { name: /research this client/i }));
  return spy;
}

describe('Research This Client refreshes the header balance (issue-057)', () => {
  beforeEach(() => jest.clearAllMocks());

  it('invalidates the credits queries after a successful research', async () => {
    api.researchBrief.mockResolvedValue({
      brief: {},
      rawBrief: {},
      confidence: {},
      sources: [],
      durationSeconds: 1,
      stubMode: false,
      creditCost: 200,
    });
    const spy = setup();
    fireEvent.click(await screen.findByRole('button', { name: /research — 200 credits/i }));
    await waitFor(() => expect(spy).toHaveBeenCalledWith({ queryKey: ['credits'] }));
  });

  it('also invalidates when the research fails (a refund changes the ledger)', async () => {
    api.researchBrief.mockRejectedValue({
      response: { status: 502, data: { detail: 'Research failed. Your 200 credits were refunded.' } },
    });
    const spy = setup();
    fireEvent.click(await screen.findByRole('button', { name: /research — 200 credits/i }));
    await waitFor(() => expect(spy).toHaveBeenCalledWith({ queryKey: ['credits'] }));
  });
});
