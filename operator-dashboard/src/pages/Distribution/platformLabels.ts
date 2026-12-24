/** Display names for publishing platforms, keyed by the backend platform id. */
export const PLATFORM_LABELS: Record<string, string> = {
  linkedin: 'LinkedIn',
  twitter: 'Twitter / X',
  facebook: 'Facebook',
  instagram: 'Instagram',
  tiktok: 'TikTok',
  youtube: 'YouTube',
  bluesky: 'Bluesky',
  threads: 'Threads',
  pinterest: 'Pinterest',
};

/**
 * The only text shown for a failed publish. The server's `error_message` is raw exception
 * text (it can carry URLs with access tokens), so it is never rendered; users get a fixed
 * message naming the platform and the next step.
 *
 * @param platform - Backend platform id (e.g. `twitter`); unknown ids are shown as given.
 * @returns A user-safe failure sentence.
 */
export function publishFailureText(platform: string): string {
  const name = PLATFORM_LABELS[platform] ?? platform;
  return `Publishing failed on ${name}. Check the connection in Settings \u2192 Connections and try again.`;
}
