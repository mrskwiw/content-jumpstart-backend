/**
 * Single source of truth for the client "Tone Preference" choices, used by both the
 * create (wizard profile) and edit (EditClientDialog) forms.
 *
 * Must match the backend `TonePreference` enum (src/models/client_brief.py): a value outside
 * it makes content generation fail validation, so do not add tones here without adding them there.
 */
export const TONE_OPTIONS = [
  'professional',
  'conversational',
  'authoritative',
  'friendly',
  'innovative',
  'educational',
] as const;

export type ToneOption = (typeof TONE_OPTIONS)[number];

/** Capitalised display label for a tone value. */
export function toneLabel(tone: string): string {
  return tone.charAt(0).toUpperCase() + tone.slice(1);
}
