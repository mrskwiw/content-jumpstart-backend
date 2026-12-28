import { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Plus, X } from 'lucide-react';
import { toast } from 'sonner';
import { Button, Input } from '@/components/ui';
import { clientsApi } from '@/api/clients';
import { getApiErrorMessage } from '@/utils/apiError';

interface ProfileKeywordsTabProps {
  clientId: string;
  /** Current `client.keywords` (the field the profile form and SEO research write). */
  keywords: string[];
}

/**
 * Edits the keywords stored on the client profile (`client.keywords`).
 *
 * This is the same field the create/edit forms write and a completed SEO research run
 * merges into, so what the user typed on the profile shows up here and vice versa.
 *
 * @param props - Client id and the profile's current keyword list.
 */
export function ProfileKeywordsTab({ clientId, keywords }: ProfileKeywordsTabProps) {
  const qc = useQueryClient();
  const [text, setText] = useState('');
  const [error, setError] = useState<string | null>(null);

  const saveMutation = useMutation({
    mutationFn: (next: string[]) => clientsApi.update(clientId, { keywords: next }),
    onSuccess: () => {
      setText('');
      void qc.invalidateQueries({ queryKey: ['client', clientId] });
    },
    onError: (err) => toast.error(getApiErrorMessage(err, 'Could not save keywords')),
  });

  function handleAdd() {
    const next = text.trim();
    if (next.length < 2) return;
    if (keywords.some((k) => k.trim().toLowerCase() === next.toLowerCase())) {
      setError(`"${next}" is already in the list`);
      return;
    }
    setError(null);
    saveMutation.mutate([...keywords, next]);
  }

  return (
    <div className="space-y-3">
      <div className="flex gap-2">
        <Input
          value={text}
          onChange={(e) => {
            setText(e.target.value);
            setError(null);
          }}
          onKeyDown={(e) => e.key === 'Enter' && handleAdd()}
          placeholder="Add a profile keyword…"
          aria-label="Add a profile keyword"
          disabled={saveMutation.isPending}
          aria-invalid={error ? true : undefined}
          className="flex-1"
        />
        <Button
          variant="primary"
          size="sm"
          aria-label="Save new profile keyword"
          onClick={handleAdd}
          disabled={!text.trim() || saveMutation.isPending}
        >
          <Plus className="h-4 w-4" />
        </Button>
      </div>
      {error && (
        <p role="alert" className="text-xs text-rose-600 dark:text-rose-400">
          {error}
        </p>
      )}

      {keywords.length === 0 ? (
        <p className="text-sm text-neutral-400 dark:text-neutral-500 py-4 text-center">
          No profile keywords yet. Add one above.
        </p>
      ) : (
        <ul className="divide-y divide-neutral-100 dark:divide-neutral-800 rounded-lg border border-neutral-200 dark:border-neutral-700">
          {keywords.map((kw) => (
            <li key={kw} className="flex items-center gap-2 px-3 py-2">
              <span className="flex-1 text-sm text-neutral-800 dark:text-neutral-200 truncate">{kw}</span>
              <button
                aria-label={`Remove ${kw}`}
                disabled={saveMutation.isPending}
                onClick={() => saveMutation.mutate(keywords.filter((k) => k !== kw))}
                className="text-neutral-400 hover:text-rose-600 dark:hover:text-rose-400 disabled:opacity-50"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
