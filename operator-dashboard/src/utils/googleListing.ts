import type { GoogleListing } from '@/types/domain';

/**
 * Describes a saved listing in one sentence.
 *
 * @param listing - The client's saved listing, or nothing.
 * @returns What the Business Report will use.
 */
export function describeGoogleListing(listing: GoogleListing | null | undefined): string {
  if (!listing) {
    return 'No Google listing confirmed. Business Reports run without customer reviews until you confirm one.';
  }
  if (listing.status === 'no_listing') {
    return 'Confirmed: this business has no Google listing. Business Reports run without customer reviews.';
  }
  const where = [listing.name, listing.address].filter(Boolean).join(' — ');
  return `Confirmed: ${where || listing.placeId}. Business Reports use reviews from this listing only.`;
}
