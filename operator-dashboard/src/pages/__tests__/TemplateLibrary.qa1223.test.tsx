/** QA-1223: "Use in Wizard" carries the template in the URL; a double-click on a card doesn't flicker. */
import { screen, fireEvent, render } from '@testing-library/react';
import { Routes, Route, useLocation } from 'react-router-dom';
import { renderWithProviders } from '@/test-utils';
import TemplateLibrary from '../TemplateLibrary';
import apiClient from '@/api/client';
import { clientsApi } from '@/api';

jest.mock('@/api/client');
jest.mock('@/api');

const tpl = { id: 7, name: 'Personal Story', description: 'd', bestFor: 'b', difficulty: 'medium', required: [], recommended: [], optional: [], requiresWebSearch: false };

function Where() {
  const loc = useLocation();
  return <div data-testid="where">{loc.pathname + loc.search}</div>;
}

function renderLibrary() {
  const { wrapper } = renderWithProviders(['/dashboard/templates']);
  render(
    <Routes>
      <Route path="/dashboard/templates" element={<TemplateLibrary />} />
      <Route path="*" element={<Where />} />
    </Routes>,
    { wrapper },
  );
}

describe('TemplateLibrary (QA-1223)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    jest.mocked(clientsApi.list).mockResolvedValue([]);
    jest.mocked(apiClient.get).mockImplementation((url: string) =>
      Promise.resolve({ data: url === '/api/generator/templates' ? [tpl] : [] }),
    );
  });

  it('Use in Wizard opens the wizard with the template id in the query string', async () => {
    renderLibrary();
    fireEvent.click(await screen.findByText('Personal Story'));
    fireEvent.click(await screen.findByRole('button', { name: /use in wizard/i }));
    expect((await screen.findByTestId('where')).textContent).toBe('/dashboard/wizard?template=7');
  });

  it('a double-click on a card leaves the detail panel open', async () => {
    renderLibrary();
    const card = await screen.findByText('Personal Story');
    fireEvent.click(card, { detail: 1 });
    const dialog = await screen.findByRole('dialog');
    // The second click of the double-click lands on the backdrop that just appeared.
    fireEvent.click(dialog, { detail: 2 });
    expect(screen.getByRole('dialog')).toBeTruthy();
    // A deliberate later click on the backdrop still closes it.
    fireEvent.click(screen.getByRole('dialog'), { detail: 1 });
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});
