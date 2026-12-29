/** BUGS #359: confirming the client's own Google listing for the Business Report. */
import { describe, it, expect, jest, beforeEach } from '@jest/globals';
import { screen, fireEvent, waitFor } from '@testing-library/react';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import { clientsApi } from '@/api/clients';
import { toast } from 'sonner';
import { GoogleListingPicker } from '../GoogleListingPicker';
import { describeGoogleListing } from '@/utils/googleListing';
import type { Client, GoogleListingCandidates } from '@/types/domain';

jest.mock('sonner', () => ({
  toast: Object.assign(jest.fn(), { success: jest.fn(), error: jest.fn() }),
}));
jest.mock('@/api/clients', () => ({
  clientsApi: {
    findGoogleListingCandidates: jest.fn(),
    setGoogleListing: jest.fn(),
    clearGoogleListing: jest.fn(),
  },
}));
const api = clientsApi as jest.Mocked<typeof clientsApi>;

const RESULTS: GoogleListingCandidates = {
  queryName: 'QA1227 Northwind Bakery',
  queryLocation: 'Austin, TX',
  candidates: [
    {
      placeId: 'ChIJ-northwind',
      name: 'QA1227 Northwind Bakery',
      address: '900 E 6th St, Austin, TX',
      rating: 4.6,
      reviewsCount: 12,
      website: 'https://northwind.example',
      suggested: true,
    },
    { placeId: 'ChIJ-upper-crust', name: 'Upper Crust Bakery', address: null, suggested: false },
  ],
};
const SAVED = { id: 'c1', name: 'Acme', createdAt: '2026-01-01T00:00:00Z' } as unknown as Client;

function renderPicker(listing: Client['googleListing'] = null) {
  return renderWithProviders(
    <GoogleListingPicker clientId="c1" listing={listing} />,
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  api.findGoogleListingCandidates.mockResolvedValue(RESULTS);
  api.setGoogleListing.mockResolvedValue(SAVED);
  api.clearGoogleListing.mockResolvedValue(SAVED);
});

describe('describeGoogleListing', () => {
  it('says reviews are skipped until a listing is confirmed', () => {
    expect(describeGoogleListing(null)).toMatch(/No Google listing confirmed.*without customer reviews/);
  });
  it('describes a business with no listing', () => {
    expect(describeGoogleListing({ status: 'no_listing' })).toMatch(/has no Google listing/);
  });
  it('names the confirmed listing, or its id when unnamed', () => {
    expect(
      describeGoogleListing({ status: 'confirmed', placeId: 'p', name: 'N', address: 'A' }),
    ).toContain('Confirmed: N — A.');
    expect(describeGoogleListing({ status: 'confirmed', placeId: 'p' })).toContain('Confirmed: p.');
  });
});

describe('GoogleListingPicker', () => {
  it("searches with the client's profile and pre-selects the likely match", async () => {
    renderPicker();
    expect(screen.getByRole('region', { name: 'Google listing' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Find listing' }));
    const likely = await screen.findByRole('radio', { name: /QA1227 Northwind Bakery/ });
    expect(api.findGoogleListingCandidates).toHaveBeenCalledWith('c1');
    expect(likely).toBeChecked();
    expect(screen.getByText('Likely match')).toBeInTheDocument();
    expect(screen.getByText(/4.6 stars · 12 reviews/)).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: /Upper Crust Bakery/ })).not.toBeChecked();
  });

  it('saves the chosen listing with its name and address', async () => {
    renderPicker();
    fireEvent.click(screen.getByRole('button', { name: 'Find listing' }));
    fireEvent.click(await screen.findByRole('radio', { name: /Upper Crust Bakery/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Save listing' }));
    await waitFor(() =>
      expect(api.setGoogleListing).toHaveBeenCalledWith('c1', {
        forName: 'QA1227 Northwind Bakery',
        forLocation: 'Austin, TX',
        status: 'confirmed',
        placeId: 'ChIJ-upper-crust',
        name: 'Upper Crust Bakery',
        address: null,
      }),
    );
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Google listing saved'));
    expect(screen.queryByRole('radio')).not.toBeInTheDocument();
  });

  it('records that the business has no Google listing', async () => {
    renderPicker();
    fireEvent.click(screen.getByRole('button', { name: 'Find listing' }));
    fireEvent.click(await screen.findByRole('radio', { name: /no Google listing/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Save listing' }));
    await waitFor(() =>
      expect(api.setGoogleListing).toHaveBeenCalledWith('c1', {
        forName: 'QA1227 Northwind Bakery',
        forLocation: 'Austin, TX',
        status: 'no_listing',
      }),
    );
  });

  it('suggests nothing when no listing looks like the client', async () => {
    api.findGoogleListingCandidates.mockResolvedValue({
      ...RESULTS,
      candidates: [{ ...RESULTS.candidates[1] }],
    });
    renderPicker();
    fireEvent.click(screen.getByRole('button', { name: 'Find listing' }));
    await screen.findByRole('radio', { name: /Upper Crust Bakery/ });
    expect(screen.queryByText('Likely match')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Save listing' })).toBeDisabled();
  });

  it('says when the search found nothing, and Cancel goes back', async () => {
    api.findGoogleListingCandidates.mockResolvedValue({ ...RESULTS, candidates: [] });
    renderPicker();
    fireEvent.click(screen.getByRole('button', { name: 'Find listing' }));
    expect(await screen.findByText(/No Google Maps listings found/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.getByRole('button', { name: 'Find listing' })).toBeInTheDocument();
  });

  it('shows the search error from the server', async () => {
    api.findGoogleListingCandidates.mockRejectedValue({
      response: { status: 503, data: { detail: 'Google Maps search is not configured.' } },
    });
    renderPicker();
    fireEvent.click(screen.getByRole('button', { name: 'Find listing' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Google Maps search is not configured.');
  });

  it('asks for a new search when the profile moved since this one (409)', async () => {
    api.setGoogleListing.mockRejectedValue({
      response: {
        status: 409,
        data: { detail: "The client's name or location changed since this search. Search again." },
      },
    });
    renderPicker();
    fireEvent.click(screen.getByRole('button', { name: 'Find listing' }));
    await screen.findByRole('radio', { name: /QA1227 Northwind Bakery/ });
    fireEvent.click(screen.getByRole('button', { name: 'Save listing' }));
    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        "The client's name or location changed since this search. Search again.",
      ),
    );
  });

  it('reports a failed save', async () => {
    api.setGoogleListing.mockRejectedValue({ response: { status: 500, data: {} } });
    renderPicker();
    fireEvent.click(screen.getByRole('button', { name: 'Find listing' }));
    await screen.findByRole('radio', { name: /QA1227 Northwind Bakery/ });
    fireEvent.click(screen.getByRole('button', { name: 'Save listing' }));
    await waitFor(() => expect(toast.error).toHaveBeenCalled());
  });

  it('lets a saved listing be changed or cleared', async () => {
    renderPicker({ status: 'confirmed', placeId: 'ChIJ-northwind', name: 'N', address: 'A' });
    expect(screen.getByText(/Confirmed: N — A/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Change listing' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Clear' }));
    await waitFor(() => expect(api.clearGoogleListing).toHaveBeenCalledWith('c1'));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Google listing cleared'));
  });

  it('reports a failed clear', async () => {
    api.clearGoogleListing.mockRejectedValue({ response: { status: 500, data: {} } });
    renderPicker({ status: 'no_listing' });
    fireEvent.click(screen.getByRole('button', { name: 'Clear' }));
    await waitFor(() => expect(toast.error).toHaveBeenCalled());
  });
});
