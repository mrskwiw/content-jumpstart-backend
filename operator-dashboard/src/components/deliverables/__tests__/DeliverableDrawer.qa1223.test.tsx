/**
 * QA-1223 (#342): a card's "Mark Delivered" opens the form directly; a DOCX deliverable's
 * Preview tab says "Download to view" instead of showing a binary-decoding error.
 */
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { DeliverableDrawer } from '@/components/deliverables/DeliverableDrawer';
import { deliverablesApi } from '@/api/deliverables';
import { renderWithProviders } from '@/test-utils';
import { mockDeliverables } from '@/__tests__/setup/fixtures';
import type { DeliverableDetails } from '@/types/domain';

jest.mock('@/api/deliverables', () => ({
  deliverablesApi: { getDetails: jest.fn(), download: jest.fn(), markDelivered: jest.fn() },
}));
jest.mock('sonner', () => ({ toast: Object.assign(jest.fn(), { success: jest.fn(), error: jest.fn() }) }));

const getDetails = deliverablesApi.getDetails as jest.Mock;

const base = mockDeliverables[0];
const details = (over: Partial<DeliverableDetails> = {}): DeliverableDetails =>
  ({ ...base, posts: [], filePreview: 'Hello', filePreviewTruncated: false, researchResults: [], ...over }) as DeliverableDetails;

function open(props: { openMarkDelivered?: boolean } = {}) {
  const { wrapper } = renderWithProviders();
  render(<DeliverableDrawer deliverable={base} onClose={() => {}} {...props} />, { wrapper });
}

describe('Deliverable drawer (#342)', () => {
  beforeEach(() => jest.clearAllMocks());

  it('opens the Mark Delivered form straight away when asked to', async () => {
    getDetails.mockResolvedValue(details());
    open({ openMarkDelivered: true });
    expect(await screen.findByRole('dialog', { name: /mark delivered/i })).toBeInTheDocument();
  });

  it('does not open the form for a plain View', async () => {
    getDetails.mockResolvedValue(details());
    open();
    await screen.findByRole('tab', { name: /preview/i });
    expect(screen.queryByRole('dialog', { name: /mark delivered/i })).not.toBeInTheDocument();
  });

  it('DOCX Preview says "Download to view" with a Download button', async () => {
    getDetails.mockResolvedValue(
      details({ format: 'docx', path: '/x/a.docx', filePreview: 'Unable to preview this file (binary or encoding issue)' }),
    );
    open();
    fireEvent.mouseDown(await screen.findByRole('tab', { name: /preview/i }), { button: 0 });
    fireEvent.click(screen.getByRole('tab', { name: /preview/i }));
    expect(await screen.findByText(/download to view/i)).toBeInTheDocument();
    expect(screen.queryByText(/binary or encoding/i)).not.toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole('button', { name: /^download$/i })).toBeInTheDocument());
  });

  it('a text deliverable still previews its content', async () => {
    getDetails.mockResolvedValue(details({ format: 'txt', filePreview: 'First line of the file' }));
    open();
    fireEvent.mouseDown(await screen.findByRole('tab', { name: /preview/i }), { button: 0 });
    fireEvent.click(screen.getByRole('tab', { name: /preview/i }));
    expect(await screen.findByText(/First line of the file/)).toBeInTheDocument();
  });
});
