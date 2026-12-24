/**
 * a11y-004 / issue-007 (TODO.md, 2026-09-19 audit): the Client Research inputs
 * relied on placeholders for their names, and the 200-credit CTA gave no reason
 * when it was disabled.
 */
import { describe, it, expect, jest } from '@jest/globals';
import userEvent from '@testing-library/user-event';
import { renderWithProviders, screen, waitFor } from '@/__tests__/setup/test-utils';

jest.mock('@/api/credits', () => ({
  creditsApi: { getBalance: jest.fn(() => Promise.resolve({ balance: 1000 })) },
}));
jest.mock('@/api/clientResearch', () => ({
  clientResearchApi: { researchBrief: jest.fn(), saveResult: jest.fn(() => Promise.resolve()) },
}));
jest.mock('@/api/clients', () => ({ clientsApi: { create: jest.fn() } }));
jest.mock('react-router-dom', () => ({
  ...jest.requireActual<typeof import('react-router-dom')>('react-router-dom'),
  useNavigate: () => mockNavigate,
}));
const mockNavigate = jest.fn();

import ClientResearch from '../ClientResearch';
import { clientResearchApi } from '@/api/clientResearch';
import { clientsApi } from '@/api/clients';

describe('ClientResearch form accessibility', () => {
  it('names each input by its visible label', () => {
    renderWithProviders(<ClientResearch />);
    expect(screen.getByLabelText(/Business Name/)).toBeRequired();
    expect(screen.getByLabelText(/Location/)).toBeRequired();
    expect(screen.getByLabelText(/Website/)).not.toBeRequired();
  });

  it('explains why the research button is disabled until required fields are filled', async () => {
    const user = userEvent.setup();
    renderWithProviders(<ClientResearch />);
    const cta = screen.getByRole('button', { name: /Research — 200 credits/ });
    expect(cta).toBeDisabled();
    expect(cta).toHaveAccessibleDescription(/Enter a business name and location/);

    await user.type(screen.getByLabelText(/Business Name/), 'Acme');
    await user.type(screen.getByLabelText(/Location/), 'Austin, TX');
    expect(await screen.findByRole('button', { name: /Research — 200 credits/ })).toBeEnabled();
    expect(screen.queryByText(/to run research/)).not.toBeInTheDocument();
  });
});

describe('ClientResearch keeps the paid result (QA-1223)', () => {
  it('saves the result against the client it creates, so Research Results lists it', async () => {
    const result = {
      brief: { companyName: 'Blue Bottle Coffee', location: 'Oakland, CA' },
      rawBrief: { company_name: 'Blue Bottle Coffee' },
      confidence: {},
      sources: [],
      durationSeconds: 2,
      stubMode: false,
      creditCost: 200,
    };
    (clientResearchApi.researchBrief as jest.Mock).mockImplementation(() => Promise.resolve(result));
    (clientsApi.create as jest.Mock).mockImplementation(() => Promise.resolve({ id: 'c-new' }));
    const user = userEvent.setup();
    renderWithProviders(<ClientResearch />);
    await user.type(screen.getByLabelText(/Business Name/), 'Blue Bottle Coffee');
    await user.type(screen.getByLabelText(/Location/), 'Oakland, CA');
    await user.click(await screen.findByRole('button', { name: /Research — 200 credits/ }));
    await user.click(await screen.findByRole('button', { name: /Create Client/ }));
    await waitFor(() => expect(clientResearchApi.saveResult).toHaveBeenCalledWith('c-new', result));
    expect(mockNavigate).toHaveBeenCalledWith('/dashboard/clients/c-new');
  });
});
