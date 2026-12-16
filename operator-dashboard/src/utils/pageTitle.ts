/**
 * Route-specific document titles (a11y-007: every page shared "Operator Dashboard").
 */

const APP_NAME = 'Content Jumpstart';

/** Exact paths, then prefixes (longest first), mapped to page names. */
const EXACT: Record<string, string> = {
  '/login': 'Sign in',
  '/forgot-password': 'Forgot password', // pragma: allowlist secret (page name, not a secret)
  '/reset-password': 'Reset password', // pragma: allowlist secret (page name, not a secret)
  '/verify-email': 'Verify email',
  '/portfolio-notice': 'Portfolio notice',
  '/subscribe': 'Subscribe',
  // Outcome-neutral: the page may show a failed or invalid payment (Codex review of 4a72a49).
  '/payment-success': 'Payment status',
  '/privacy': 'Privacy Policy',
  '/privacy-policy': 'Privacy Policy',
  '/terms': 'Terms of Service',
  '/cookies': 'Cookie Policy',
  '/cookie-policy': 'Cookie Policy',
  '/refund': 'Refund Policy',
  '/dashboard': 'Overview',
  '/dashboard/clients/new': 'New client',
};

/** Detail pages, so moving from a list into an item changes the title (Codex review of 4a72a49). */
const PATTERNS: Array<[RegExp, string]> = [
  [/^\/dashboard\/clients\/[^/]+\/keywords$/, 'Client keywords'],
  [/^\/dashboard\/clients\/[^/]+$/, 'Client'],
  [/^\/dashboard\/projects\/[^/]+$/, 'Project'],
];

const PREFIXES: Array<[string, string]> = [
  ['/dashboard/research-tools/client-research', 'Client Research'],
  ['/dashboard/research-tools/analytics', 'Research Analytics'],
  ['/dashboard/research-tools/results', 'Research Results'],
  ['/dashboard/research-tools/library', 'Research Library'],
  ['/dashboard/settings/integrations', 'Integrations'],
  ['/dashboard/settings/connections', 'Connections'],
  ['/dashboard/distribution/queue', 'Publishing Queue'],
  ['/dashboard/media/generate', 'Generate Media'],
  ['/dashboard/media/jobs', 'Media Jobs'],
  ['/dashboard/content-review', 'Content Review'],
  ['/dashboard/notifications', 'Notifications'],
  ['/dashboard/deliverables', 'Deliverables'],
  ['/dashboard/engagement', 'Engagement'],
  ['/dashboard/analytics', 'Analytics'],
  ['/dashboard/templates', 'Template Library'],
  ['/dashboard/projects', 'Projects'],
  ['/dashboard/calendar', 'Calendar'],
  ['/dashboard/settings', 'Settings'],
  ['/dashboard/clients', 'Clients'],
  ['/dashboard/wizard', 'New project'],
  ['/dashboard/audit', 'Audit Trail'],
  ['/dashboard/team', 'Team'],
];

/**
 * The document title for a pathname: "<Page> · Content Jumpstart", or the app
 * name alone for paths without a page name.
 * @param pathname a location pathname, e.g. "/dashboard/clients/abc"
 */
export function pageTitle(pathname: string): string {
  const path = pathname.length > 1 ? pathname.replace(/\/+$/, '') : pathname;
  const name =
    EXACT[path] ??
    PATTERNS.find(([pattern]) => pattern.test(path))?.[1] ??
    PREFIXES.find(([prefix]) => path === prefix || path.startsWith(`${prefix}/`))?.[1];
  return name ? `${name} · ${APP_NAME}` : APP_NAME;
}
