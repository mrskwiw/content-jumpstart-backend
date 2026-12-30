/** BUGS #359: the Business Report setup asks which Google listing is the client's. */
import { describe, it, expect, jest } from '@jest/globals';
import { screen } from '@testing-library/react';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import { ResearchDataCollectionPanel } from '../ResearchDataCollectionPanel';
import type { Client } from '@/types/domain';

jest.mock('@/api/research');
jest.mock('@/api/clients');

const client = {
  id: 'c1',
  name: 'QA1227 Northwind Bakery',
  location: 'Austin, TX',
  createdAt: '2026-01-01T00:00:00Z',
  googleListing: { status: 'no_listing' },
} as unknown as Client;

function renderPanel(selectedTools: string[], clientData: Client | null = client) {
  return renderWithProviders(
    <ResearchDataCollectionPanel
      selectedTools={selectedTools}
      clientData={clientData}
      onContinue={jest.fn()}
      onBack={jest.fn()}
    />,
  );
}

describe('ResearchDataCollectionPanel Google listing (#359)', () => {
  it('shows the client\'s saved listing in the Business Report setup', () => {
    renderPanel(['business_report']);
    expect(screen.getByRole('region', { name: 'Google listing' })).toBeInTheDocument();
    expect(screen.getByText(/this business has no Google listing/)).toBeInTheDocument();
  });

  it('is not shown for other tools', () => {
    renderPanel(['seo_keyword_research']);
    expect(screen.queryByRole('region', { name: 'Google listing' })).not.toBeInTheDocument();
  });

  it('is not shown when there is no saved client to attach a listing to', () => {
    renderPanel(['business_report'], null);
    expect(screen.queryByRole('region', { name: 'Google listing' })).not.toBeInTheDocument();
  });
});
