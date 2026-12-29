import { useId, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import { MapPin, Star } from 'lucide-react';
import { Button } from '@/components/ui';
import { clientsApi } from '@/api/clients';
import { getApiErrorMessage } from '@/utils/apiError';
import { describeGoogleListing } from '@/utils/googleListing';
import type { Client, GoogleListing, GoogleListingCandidates } from '@/types/domain';

/** The value of the "no Google listing" radio; never a real place id. */
const NO_LISTING = '__no_listing__';

interface GoogleListingPickerProps {
  /** The client whose listing is confirmed. */
  clientId: string;
  /** The client's saved listing, if any (`client.googleListing`). */
  listing: GoogleListing | null | undefined;
}

/**
 * Lets an operator confirm which Google Maps listing is the client's own (BUGS #359).
 *
 * The Business Report reads reviews only from the listing confirmed here, so it can
 * never quote another business's reviews. Searching shows the Maps results with the
 * likely match pre-selected; nothing is saved until the operator chooses. It always
 * searches with the client profile's name and location: the listing is saved for
 * the profile's business, and a report on an edited name or location uses no reviews.
 */
export function GoogleListingPicker({ clientId, listing }: GoogleListingPickerProps) {
  const qc = useQueryClient();
  const headingId = useId();
  const [results, setResults] = useState<GoogleListingCandidates | null>(null);
  const [choice, setChoice] = useState<string>('');

  const onSaved = (client: Client, message: string) => {
    qc.setQueryData(['client', clientId], client);
    void qc.invalidateQueries({ queryKey: ['client', clientId] });
    void qc.invalidateQueries({ queryKey: ['clients'] });
    setResults(null);
    setChoice('');
    toast.success(message);
  };

  const search = useMutation({
    mutationFn: () => clientsApi.findGoogleListingCandidates(clientId),
    onSuccess: (found) => {
      setResults(found);
      setChoice(found.candidates.find((c) => c.suggested)?.placeId ?? '');
    },
  });

  const save = useMutation({
    mutationFn: () => {
      if (!results) throw new Error('Search for the listing first.');
      // The business searched for: the server refuses the save if the profile moved.
      const subject = { forName: results.queryName, forLocation: results.queryLocation };
      if (choice === NO_LISTING) {
        return clientsApi.setGoogleListing(clientId, { ...subject, status: 'no_listing' });
      }
      const picked = results.candidates.find((c) => c.placeId === choice);
      if (!picked) throw new Error('Choose a listing first.');
      return clientsApi.setGoogleListing(clientId, {
        ...subject,
        status: 'confirmed',
        placeId: picked.placeId,
        name: picked.name,
        address: picked.address ?? null,
      });
    },
    onSuccess: (client) => onSaved(client, 'Google listing saved'),
    onError: (error) => toast.error(getApiErrorMessage(error, "Couldn't save the Google listing.")),
  });

  const clear = useMutation({
    mutationFn: () => clientsApi.clearGoogleListing(clientId),
    onSuccess: (client) => onSaved(client, 'Google listing cleared'),
    onError: (error) => toast.error(getApiErrorMessage(error, "Couldn't clear the Google listing.")),
  });

  const busy = search.isPending || save.isPending || clear.isPending;

  return (
    <section
      aria-labelledby={headingId}
      className="rounded-lg border border-neutral-200 bg-white p-4 dark:border-neutral-700 dark:bg-neutral-900"
    >
      <h3
        id={headingId}
        className="flex items-center gap-2 text-sm font-semibold text-neutral-900 dark:text-neutral-100"
      >
        <MapPin className="h-4 w-4 text-neutral-500 dark:text-neutral-400" aria-hidden="true" />
        Google listing
      </h3>
      <p className="mt-1 text-sm text-neutral-700 dark:text-neutral-300" aria-live="polite">
        {describeGoogleListing(listing)}
      </p>

      {!results && (
        <div className="mt-3 flex flex-wrap gap-2">
          <Button
            type="button"
            variant="secondary"
            size="sm"
            onClick={() => search.mutate()}
            disabled={busy}
          >
            {search.isPending ? 'Searching Google Maps…' : listing ? 'Change listing' : 'Find listing'}
          </Button>
          {listing && (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => clear.mutate()}
              disabled={busy}
            >
              Clear
            </Button>
          )}
        </div>
      )}

      {search.isError && (
        <p role="alert" className="mt-2 text-sm text-rose-600 dark:text-rose-400">
          {getApiErrorMessage(search.error, "Couldn't search Google Maps.")}
        </p>
      )}

      {results && (
        <form
          className="mt-3"
          onSubmit={(event) => {
            event.preventDefault();
            if (choice) save.mutate();
          }}
        >
          <fieldset>
            <legend className="text-sm font-medium text-neutral-800 dark:text-neutral-200">
              Which listing is {results.queryName}?
            </legend>
            {results.candidates.length === 0 && (
              <p className="mt-1 text-sm text-neutral-600 dark:text-neutral-400">
                No Google Maps listings found for “{results.queryName}” in {results.queryLocation}.
              </p>
            )}
            <div className="mt-2 space-y-2">
              {results.candidates.map((candidate) => (
                <label
                  key={candidate.placeId}
                  className="flex cursor-pointer items-start gap-2 rounded-md border border-neutral-200 p-2 text-sm dark:border-neutral-700"
                >
                  <input
                    type="radio"
                    name={`google-listing-${clientId}`}
                    value={candidate.placeId}
                    checked={choice === candidate.placeId}
                    onChange={() => setChoice(candidate.placeId)}
                    className="mt-1"
                  />
                  <span>
                    <span className="font-medium text-neutral-900 dark:text-neutral-100">
                      {candidate.name}
                    </span>
                    {candidate.suggested && (
                      <span className="ml-2 rounded bg-emerald-100 px-1.5 py-0.5 text-xs font-medium text-emerald-800 dark:bg-emerald-900/40 dark:text-emerald-300">
                        Likely match
                      </span>
                    )}
                    {candidate.address && (
                      <span className="block text-neutral-600 dark:text-neutral-400">
                        {candidate.address}
                      </span>
                    )}
                    {(candidate.rating != null || candidate.reviewsCount != null) && (
                      <span className="flex items-center gap-1 text-xs text-neutral-500 dark:text-neutral-400">
                        <Star className="h-3 w-3" aria-hidden="true" />
                        {candidate.rating != null ? `${candidate.rating} stars` : 'No rating'}
                        {candidate.reviewsCount != null && ` · ${candidate.reviewsCount} reviews`}
                      </span>
                    )}
                    {candidate.website && (
                      <span className="block truncate text-xs text-neutral-500 dark:text-neutral-400">
                        {candidate.website}
                      </span>
                    )}
                  </span>
                </label>
              ))}
              <label className="flex cursor-pointer items-start gap-2 rounded-md border border-neutral-200 p-2 text-sm dark:border-neutral-700">
                <input
                  type="radio"
                  name={`google-listing-${clientId}`}
                  value={NO_LISTING}
                  checked={choice === NO_LISTING}
                  onChange={() => setChoice(NO_LISTING)}
                  className="mt-1"
                />
                <span className="text-neutral-800 dark:text-neutral-200">
                  None of these — this business has no Google listing
                </span>
              </label>
            </div>
          </fieldset>
          <div className="mt-3 flex flex-wrap gap-2">
            <Button type="submit" variant="primary" size="sm" disabled={!choice || busy}>
              {save.isPending ? 'Saving…' : 'Save listing'}
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => {
                setResults(null);
                setChoice('');
              }}
              disabled={save.isPending}
            >
              Cancel
            </Button>
          </div>
        </form>
      )}
    </section>
  );
}
