/**
 * a11y-004 / issue-007 (TODO.md, 2026-09-19 audit): the Client Research inputs
 * relied on placeholders for their names, and the 200-credit CTA gave no reason
 * when it was disabled.
 */
import { describe, it, expect, jest } from '@jest/globals';
import userEvent from '@testing-library/user-event';
import { renderWithProviders, screen } from '@/__tests__/setup/test-utils';

jest.mock('@/api/credits', () => ({
  creditsApi: { getBalance: jest.fn(() => Promise.resolve({ balance: 1000 })) },
}));
jest.mock('@/api/clientResearch', () => ({ clientResearchApi: { researchBrief: jest.fn() } }));
jest.mock('@/api/clients', () => ({ clientsApi: { create: jest.fn() } }));

import ClientResearch from '../ClientResearch';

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
