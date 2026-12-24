/** QA-1223 (#342): the card's Mark Delivered button opens the form, View opens plain details. */
import { screen, fireEvent } from '@testing-library/react';
import Deliverables from '../Deliverables';
import { deliverablesApi } from '@/api/deliverables';
import { clientsApi } from '@/api/clients';
import { projectsApi } from '@/api/projects';
import { useLocation } from 'react-router-dom';
import { renderWithRouter } from '@/__tests__/setup/test-utils';
import { mockDeliverables } from '@/__tests__/setup/fixtures';

jest.mock('@/api/deliverables');
jest.mock('@/api/clients');
jest.mock('@/api/projects');
jest.mock('@/components/deliverables/DeliverableDrawer', () => ({
  DeliverableDrawer: ({ deliverable, openMarkDelivered }: { deliverable: { id: string } | null; openMarkDelivered?: boolean }) =>
    deliverable ? <div data-testid="drawer">{`${deliverable.id}:${openMarkDelivered ? 'mark' : 'view'}`}</div> : null,
}));

function WhereAmI() {
  const loc = useLocation();
  return <output data-testid="where">{loc.pathname + loc.search}</output>;
}

describe('Deliverables list actions (#342)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    (deliverablesApi.list as jest.Mock).mockResolvedValue([mockDeliverables[0]]);
    (clientsApi.list as jest.Mock).mockResolvedValue([]);
    (projectsApi.list as jest.Mock).mockResolvedValue({ items: [], total: 0, page: 1, pageSize: 20, totalPages: 1 });
  });

  it('Mark Delivered on a card opens the drawer with the form requested', async () => {
    renderWithRouter(<Deliverables />);
    fireEvent.click(await screen.findByRole('button', { name: /mark delivered/i }));
    expect(screen.getByTestId('drawer')).toHaveTextContent('deliv-1:mark');
  });

  it('View opens the drawer without the form', async () => {
    renderWithRouter(<Deliverables />);
    fireEvent.click(await screen.findByRole('button', { name: /^view$/i }));
    expect(screen.getByTestId('drawer')).toHaveTextContent('deliv-1:view');
  });
});

describe('Deliverables view mode in the URL (#342)', () => {
  beforeEach(() => {
    (deliverablesApi.list as jest.Mock).mockResolvedValue([mockDeliverables[0]]);
    (clientsApi.list as jest.Mock).mockResolvedValue([]);
    (projectsApi.list as jest.Mock).mockResolvedValue({ items: [], total: 0, page: 1, pageSize: 20, totalPages: 1 });
  });

  it('opens in List view when ?view=list', async () => {
    renderWithRouter(<Deliverables />, { initialEntries: ['/dashboard/deliverables?view=list'] });
    expect(await screen.findByRole('table')).toBeInTheDocument();
  });

  it('choosing List writes ?view=list; Grouped clears it', async () => {
    renderWithRouter(
      <>
        <Deliverables />
        <WhereAmI />
      </>,
      { initialEntries: ['/dashboard/deliverables'] },
    );
    await screen.findByRole('button', { name: /^list$/i });
    fireEvent.click(screen.getByRole('button', { name: /^list$/i }));
    expect(screen.getByTestId('where')).toHaveTextContent('view=list');
    fireEvent.click(screen.getByRole('button', { name: /^grouped$/i }));
    expect(screen.getByTestId('where')).not.toHaveTextContent('view=');
  });
});
