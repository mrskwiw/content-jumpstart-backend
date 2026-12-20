/**
 * Single source of truth for the client "Tone Preference" choices, used by both the
 * create (wizard profile) and edit (EditClientDialog) forms.
 */
export const TONE_OPTIONS = [
  'professional',
  'conversational',
  'authoritative',
  'friendly',
  'casual',
  'innovative',
  'educational',
] as const;

export type ToneOption = (typeof TONE_OPTIONS)[number];

/** Capitalised display label for a tone value. */
export function toneLabel(tone: string): string {
  return tone.charAt(0).toUpperCase() + tone.slice(1);
}
