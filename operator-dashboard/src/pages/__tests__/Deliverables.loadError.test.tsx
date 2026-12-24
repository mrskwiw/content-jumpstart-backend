/** Bug #341: a failed deliverables load is an error + Retry; stat tiles never read a silent 0. */
import { render, screen, fireEvent } from '@testing-library/react';
import Deliverables from '@/pages/Deliverables';
import { deliverablesApi } from '@/api/deliverables';
import { renderWithProviders } from '@/test-utils';
import { serverError, rateLimited } from '@/__tests__/setup/httpErrors';

jest.mock('@/api/deliverables', () => ({ deliverablesApi: { list: jest.fn(), markDelivered: jest.fn() } }));
jest.mock('@/api/clients', () => ({ clientsApi: { list: jest.fn().mockResolvedValue([]) } }));

const list = deliverablesApi.list as jest.Mock;

function renderPage() {
  const { wrapper } = renderWithProviders();
  render(<Deliverables />, { wrapper });
}

describe('Deliverables load failure (#341)', () => {
  beforeEach(() => jest.clearAllMocks());

  it('500: error + Retry, not an endless spinner, no "No deliverables found"; Retry reloads', async () => {
    list.mockRejectedValueOnce(serverError()).mockResolvedValue([]);
    renderPage();
    expect(await screen.findByText(/couldn't load deliverables/i)).toBeInTheDocument();
    expect(screen.queryByText(/loading deliverables/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/no deliverables found/i)).not.toBeInTheDocument();
    expect(screen.getByText('Total Deliverables').previousElementSibling).toHaveTextContent('—');
    fireEvent.click(screen.getByRole('button', { name: /retry/i }));
    expect(await screen.findByText(/no deliverables found/i)).toBeInTheDocument();
  });

  it('429 with Retry-After: 30 says when to retry', async () => {
    list.mockRejectedValue(rateLimited(30));
    renderPage();
    expect(await screen.findByText(/try again in 30 seconds/i)).toBeInTheDocument();
  });
});
