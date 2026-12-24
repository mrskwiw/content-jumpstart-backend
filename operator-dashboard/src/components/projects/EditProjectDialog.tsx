import { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import { projectsApi } from '@/api/projects';
import type { Project } from '@/types/domain';
import { AccessibleOverlay, OverlayTitle } from '@/components/ui/AccessibleOverlay';
import { Button } from '@/components/ui/Button';
import { TONE_OPTIONS, toneLabel } from '@/config/tones';
import { projectActionError } from '@/utils/projectActions';

const PLATFORM_OPTIONS = ['linkedin', 'twitter', 'facebook', 'blog', 'email'] as const;
const INPUT_CLASS =
  'w-full rounded-lg border border-neutral-300 dark:border-neutral-600 bg-white dark:bg-neutral-800 text-neutral-900 dark:text-neutral-100 px-3 py-2 text-sm focus:border-primary-500 focus:outline-none focus:ring-1 focus:ring-primary-500';

interface EditProjectDialogProps {
  project: Project;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

/**
 * Dialog for editing a project's name, tone and platforms (PATCH /api/projects/{id}).
 *
 * @param props - The project to edit plus open state and its setter.
 * @returns The dialog, or null while closed.
 */
export function EditProjectDialog({ project, open, onOpenChange }: EditProjectDialogProps) {
  const queryClient = useQueryClient();
  const [name, setName] = useState(project.name);
  const [tone, setTone] = useState(project.tone ?? '');
  const [platforms, setPlatforms] = useState<string[]>(project.platforms ?? []);

  const save = useMutation({
    mutationFn: () =>
      projectsApi.update(project.id, {
        name: name.trim(),
        platforms,
        ...(tone ? { tone } : {}),
      }),
    onSuccess: () => {
      toast.success('Project updated');
      void queryClient.invalidateQueries({ queryKey: ['project', project.id] });
      void queryClient.invalidateQueries({ queryKey: ['projects'] });
      onOpenChange(false);
    },
    onError: (error: unknown) => {
      toast.error(projectActionError(error, 'Could not update the project. Please try again.'));
    },
  });

  if (!open) return null;

  const nameValid = name.trim().length >= 3;
  const togglePlatform = (p: string) =>
    setPlatforms((cur) => (cur.includes(p) ? cur.filter((x) => x !== p) : [...cur, p]));
  const platformChoices = [
    ...PLATFORM_OPTIONS,
    ...platforms.filter((p) => !(PLATFORM_OPTIONS as readonly string[]).includes(p)),
  ];

  return (
    <AccessibleOverlay
      open
      onClose={() => onOpenChange(false)}
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
    >
      <form
        className="w-full max-w-md rounded-lg bg-white p-6 shadow-xl dark:bg-neutral-900"
        onSubmit={(e) => {
          e.preventDefault();
          if (nameValid) save.mutate();
        }}
      >
        <OverlayTitle className="text-lg font-semibold text-neutral-900 dark:text-neutral-100">
          Edit project
        </OverlayTitle>
        <div className="mt-4 space-y-4">
          <div>
            <label htmlFor="edit-project-name" className="mb-2 block text-sm font-medium text-neutral-900 dark:text-neutral-100">
              Project name
            </label>
            <input
              id="edit-project-name"
              type="text"
              value={name}
              maxLength={200}
              onChange={(e) => setName(e.target.value)}
              className={INPUT_CLASS}
            />
            {!nameValid && (
              <p className="mt-1 text-xs text-red-600">Name must be at least 3 characters.</p>
            )}
          </div>
          <div>
            <label htmlFor="edit-project-tone" className="mb-2 block text-sm font-medium text-neutral-900 dark:text-neutral-100">
              Tone
            </label>
            <select id="edit-project-tone" value={tone} onChange={(e) => setTone(e.target.value)} className={INPUT_CLASS}>
              <option value="">Select tone...</option>
              {tone && !(TONE_OPTIONS as readonly string[]).includes(tone) && (
                <option value={tone}>{toneLabel(tone)} (legacy)</option>
              )}
              {TONE_OPTIONS.map((t) => (
                <option key={t} value={t}>
                  {toneLabel(t)}
                </option>
              ))}
            </select>
          </div>
          <fieldset>
            <legend className="mb-2 text-sm font-medium text-neutral-900 dark:text-neutral-100">Platforms</legend>
            <div className="flex flex-wrap gap-3">
              {platformChoices.map((p) => (
                <label key={p} className="flex items-center gap-2 text-sm text-neutral-800 dark:text-neutral-200">
                  <input type="checkbox" checked={platforms.includes(p)} onChange={() => togglePlatform(p)} />
                  {toneLabel(p)}
                </label>
              ))}
            </div>
          </fieldset>
        </div>
        <div className="mt-6 flex justify-end gap-2">
          <Button type="button" variant="secondary" onClick={() => onOpenChange(false)} disabled={save.isPending}>
            Cancel
          </Button>
          <Button type="submit" variant="primary" loading={save.isPending} disabled={!nameValid}>
            Save changes
          </Button>
        </div>
      </form>
    </AccessibleOverlay>
  );
}
