import { LogOut, Menu, X, PanelsTopLeft, FileStack, ClipboardList, Settings, Rocket, Users, Library, FileSearch, BarChart3, Coins, Globe, Share2, Send, TrendingUp, Clapperboard, Film, Bell } from 'lucide-react';
import { NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom';
import { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useAuth } from '@/contexts/AuthContext';
import ThemeToggle from '@/components/ui/ThemeToggle';
import PendingInvitesBadge from '@/components/layout/PendingInvitesBadge';
import NotificationBell from '@/components/layout/NotificationBell';
import AIAssistantSidebar from '@/components/ui/AIAssistantSidebar';
import { creditsApi } from '@/api/credits';
import { usePaymentsEnabled, PAYMENTS_OFF_MESSAGE } from '@/hooks/usePaymentsEnabled';
import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { usePreferences, useAutoRefreshInterval } from '@/hooks/usePreferences';
import { shouldRetryQuery } from '@/providers/queryClient';
import { AccessibleOverlay } from '@/components/ui/AccessibleOverlay';

const navItems = [
  { to: '/dashboard', label: 'Overview', icon: PanelsTopLeft, end: true },
  { to: '/dashboard/projects', label: 'Projects', icon: ClipboardList },
  { to: '/dashboard/clients', label: 'Clients', icon: Users },
  { to: '/dashboard/deliverables', label: 'Deliverables', icon: FileStack },
  { to: '/dashboard/wizard', label: 'Wizard / QA', icon: Rocket },
  { to: '/dashboard/notifications', label: 'Notifications', icon: Bell },
  { to: '/dashboard/settings', label: 'Settings', icon: Settings },
];

const distributionItems = [
  { to: '/dashboard/media/generate', label: 'Generate Media', icon: Clapperboard },
  { to: '/dashboard/media/jobs', label: 'Media Jobs', icon: Film },
  { to: '/dashboard/settings/connections', label: 'Connections', icon: Share2 },
  { to: '/dashboard/distribution/queue', label: 'Publishing Queue', icon: Send },
  { to: '/dashboard/engagement', label: 'Engagement', icon: TrendingUp },
];

const researchToolsItems = [
  { to: '/dashboard/research-tools/library', label: 'Tool Library', icon: Library },
  { to: '/dashboard/research-tools/results', label: 'Results', icon: FileSearch },
  { to: '/dashboard/research-tools/analytics', label: 'Analytics', icon: BarChart3 },
  { to: '/dashboard/research-tools/client-research', label: 'Client Research', icon: Globe },
];


/** The md breakpoint, where the sidebar replaces the phone menu (Bug #357). */
const DESKTOP_QUERY = '(min-width: 768px)';

/** Current breakpoint state; false where matchMedia is unavailable. */
function isDesktopNow(): boolean {
  return typeof window.matchMedia === 'function' && window.matchMedia(DESKTOP_QUERY).matches;
}

/** Subscribe to breakpoint changes (useSyncExternalStore). */
function subscribeDesktop(onChange: () => void): () => void {
  if (typeof window.matchMedia !== 'function') return () => undefined;
  const query = window.matchMedia(DESKTOP_QUERY);
  query.addEventListener('change', onChange);
  return () => query.removeEventListener('change', onChange);
}

const NAV_BOX =
  'space-y-1 rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-2 shadow-sm';

/**
 * The dashboard's navigation links (main, research tools, distribution). Rendered
 * in the desktop sidebar and, at phone width, inside the menu drawer (Bug #357).
 *
 * @param props.label - Accessible name of the nav landmark
 * @param props.className - Classes for the nav box
 * @param props.onNavigate - Called when a link is followed (closes the drawer)
 * @returns The navigation landmark
 */
function SidebarNav({
  label = 'Main',
  className = NAV_BOX,
  onNavigate,
}: {
  label?: string;
  className?: string;
  onNavigate?: () => void;
}) {
  return (
    <nav aria-label={label} className={className}>
      {navItems.map((item) => {
        const Icon = item.icon;
        return (
          <NavLink
            key={item.to}
            to={item.to}
            onClick={onNavigate}
            end={item.end}
            className={({ isActive }) =>
              [
                'flex items-center gap-2 rounded-md px-3 py-2 text-sm font-medium transition-colors',
                isActive
                  ? 'bg-primary-50 dark:bg-primary-900/20 text-primary-700 dark:text-primary-300 border-l-2 border-primary-500'
                  : 'text-neutral-700 dark:text-neutral-300 hover:bg-neutral-100 dark:hover:bg-neutral-800',
              ].join(' ')
            }
          >
            <Icon className="h-4 w-4" />
            {item.label}
          </NavLink>
        );
      })}

      {/* Research Tools Section */}
      <div className="pt-4 mt-4 border-t border-neutral-200 dark:border-neutral-700">
        <div className="px-3 py-2 text-xs font-semibold text-neutral-500 dark:text-neutral-400 uppercase tracking-wider">
          Research Tools
        </div>
        {researchToolsItems.map((item) => {
          const Icon = item.icon;
          return (
            <NavLink
              key={item.to}
              to={item.to}
              onClick={onNavigate}
              className={({ isActive }) =>
                [
                  'flex items-center gap-2 rounded-md px-3 py-2 text-sm font-medium transition-colors',
                  isActive
                    ? 'bg-primary-50 dark:bg-primary-900/20 text-primary-700 dark:text-primary-300 border-l-2 border-primary-500'
                    : 'text-neutral-700 dark:text-neutral-300 hover:bg-neutral-100 dark:hover:bg-neutral-800',
                ].join(' ')
              }
            >
              <Icon className="h-4 w-4" />
              {item.label}
            </NavLink>
          );
        })}
      </div>

      {/* Distribution Section */}
      <div className="pt-4 mt-4 border-t border-neutral-200 dark:border-neutral-700">
        <div className="px-3 py-2 text-xs font-semibold text-neutral-500 dark:text-neutral-400 uppercase tracking-wider">
          Distribution
        </div>
        {distributionItems.map((item) => {
          const Icon = item.icon;
          return (
            <NavLink
              key={item.to}
              to={item.to}
              onClick={onNavigate}
              className={({ isActive }) =>
                [
                  'flex items-center gap-2 rounded-md px-3 py-2 text-sm font-medium transition-colors',
                  isActive
                    ? 'bg-primary-50 dark:bg-primary-900/20 text-primary-700 dark:text-primary-300 border-l-2 border-primary-500'
                    : 'text-neutral-700 dark:text-neutral-300 hover:bg-neutral-100 dark:hover:bg-neutral-800',
                ].join(' ')
              }
            >
              <Icon className="h-4 w-4" />
              {item.label}
            </NavLink>
          );
        })}
      </div>
    </nav>
  );
}

export default function AppLayout() {
  const { user, logout } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const mainRef = useRef<HTMLElement>(null);
  const firstRender = useRef(true);
  // Bug #357: below the md breakpoint the sidebar is hidden; this drawer replaces it.
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  // Set when the drawer closes because a link or Buy Credits was followed: focus
  // then goes to <main>, not back to the menu button.
  const focusMainOnClose = useRef(false);

  /** Close the drawer and continue from the page content. */
  const closeDrawerToContent = () => {
    focusMainOnClose.current = true;
    setMobileNavOpen(false);
  };

  // The drawer and its menu button are md:hidden. Read the breakpoint as external
  // state so the drawer is never open at desktop width (rotation, resize at any
  // moment), where an invisible modal would keep blocking the page.
  const isDesktop = useSyncExternalStore(subscribeDesktop, isDesktopNow, () => false);
  if (isDesktop && mobileNavOpen) setMobileNavOpen(false); // adjust state during render

  // After a client-side route change keyboard focus would otherwise fall to <body>
  // (the clicked control unmounts). Move it to <main> so Tab continues from the content.
  useEffect(() => {
    if (firstRender.current) {
      firstRender.current = false;
      return;
    }
    mainRef.current?.focus({ preventScroll: true });
  }, [location.pathname]);
  const { compactView } = usePreferences();
  const pollMs = useAutoRefreshInterval(30000);

  // Fetch credit balance — only when authenticated; never retried on a 4xx
  const { paymentsEnabled } = usePaymentsEnabled();
  const { data: creditBalance } = useQuery({
    queryKey: ['credits', 'balance'],
    queryFn: () => creditsApi.getBalance(),
    enabled: !!user,
    refetchInterval: pollMs,
    // Bug #301: never retry a 4xx (401/403 token expired, 429 rate-limited).
    retry: shouldRetryQuery,
  });

  const handleLogout = async () => {
    await logout();
    navigate('/login');
  };

  const handleBuyCredits = () => {
    // TODO: Open purchase modal
    navigate('/dashboard/settings?tab=credits');
  };

  return (
    <div data-testid="app-layout-root" className={`min-h-screen bg-neutral-50 dark:bg-neutral-950${compactView ? ' compact' : ''}`}>
      {/* Bug #305: first focusable element - lets keyboard users bypass the header and nav. */}
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:fixed focus:left-4 focus:top-4 focus:z-[100] focus:rounded-md focus:bg-white focus:px-4 focus:py-2 focus:text-sm focus:font-medium focus:text-primary-700 focus:shadow-lg focus:ring-2 focus:ring-primary-500 dark:focus:bg-neutral-900 dark:focus:text-primary-300"
      >
        Skip to main content
      </a>
      <header className="border-b border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900">
        <div className="mx-auto flex h-14 items-center justify-between gap-2 px-4 sm:px-6 lg:px-8">
          <div className="flex min-w-0 items-center gap-2">
            <button
              type="button"
              onClick={() => {
                focusMainOnClose.current = false; // a fresh open starts as a plain dismissal
                setMobileNavOpen(true);
              }}
              aria-label="Open navigation menu"
              aria-expanded={mobileNavOpen}
              aria-controls="mobile-nav"
              className="inline-flex h-9 w-9 items-center justify-center rounded-md border border-neutral-300 dark:border-neutral-600 text-neutral-700 dark:text-neutral-200 hover:bg-neutral-100 dark:hover:bg-neutral-800 md:hidden"
            >
              <Menu className="h-5 w-5" aria-hidden="true" />
            </button>
            <div className="h-9 w-9 flex-shrink-0 rounded-lg bg-primary-500 text-primary-50 flex items-center justify-center font-semibold">
              O
            </div>
            <div className="hidden sm:block">
              <p className="text-sm font-semibold text-neutral-900 dark:text-neutral-100">Operator Dashboard</p>
              <p className="text-xs text-neutral-500 dark:text-neutral-400">Content Jumpstart</p>
            </div>
          </div>
          <div className="flex min-w-0 items-center gap-2 sm:gap-3">
            {/* Credit Balance Display */}
            {creditBalance && (
              <div className="flex items-center gap-2 px-2 sm:px-3 py-1.5 rounded-md border border-neutral-200 dark:border-neutral-700 bg-neutral-50 dark:bg-neutral-800">
                <Coins className="h-4 w-4 text-yellow-500" />
                <span className="text-sm font-semibold text-neutral-900 dark:text-neutral-100">
                  {creditBalance.balance.toLocaleString()}
                </span>
                <span className="hidden text-xs text-neutral-500 dark:text-neutral-400 sm:inline">credits</span>
                {creditBalance.is_enterprise && (
                  <Badge variant="secondary" className="hidden text-xs ml-1 sm:inline-flex">
                    Enterprise
                  </Badge>
                )}
              </div>
            )}
            {user && <NotificationBell />}
            {user && <PendingInvitesBadge refetchInterval={pollMs} />}
            <Button
              variant="outline"
              size="sm"
              onClick={handleBuyCredits}
              disabled={!paymentsEnabled}
              title={paymentsEnabled ? undefined : PAYMENTS_OFF_MESSAGE}
              className="hidden text-xs sm:inline-flex"
            >
              Buy Credits
            </Button>
            <ThemeToggle />
            <div className="hidden text-right lg:block">
              <p className="text-sm font-medium text-neutral-900 dark:text-neutral-100">{user?.fullName || user?.email}</p>
              <p className="text-xs text-neutral-500 dark:text-neutral-400 capitalize">{user?.isSuperuser ? 'Admin' : 'Operator'}</p>
            </div>
            <button
              onClick={handleLogout}
              aria-label="Logout"
              className="hidden items-center gap-1 rounded-md sm:inline-flex border border-neutral-300 dark:border-neutral-600 bg-white dark:bg-neutral-800 px-3 py-1.5 text-sm font-medium text-neutral-700 dark:text-neutral-200 shadow-sm hover:bg-neutral-50 dark:hover:bg-neutral-700"
            >
              <LogOut className="h-4 w-4" aria-hidden="true" />
              Logout
            </button>
          </div>
        </div>
      </header>
      <AccessibleOverlay
        open={mobileNavOpen}
        onClose={() => setMobileNavOpen(false)}
        shouldReturnFocus={() => {
          // At desktop width the menu button is hidden: continue from the content.
          const toContent = focusMainOnClose.current || isDesktopNow();
          focusMainOnClose.current = false;
          // Covers a link to the current page too, where no route change refocuses.
          if (toContent) mainRef.current?.focus({ preventScroll: true });
          return !toContent;
        }}
        title="Navigation menu"
        className="fixed inset-0 z-50 bg-black/40 md:hidden"
        onClick={(e) => {
          if (e.target === e.currentTarget) setMobileNavOpen(false);
        }}
      >
        <div
          id="mobile-nav"
          className="flex h-full w-72 max-w-[85vw] flex-col overflow-y-auto bg-white p-3 shadow-xl dark:bg-neutral-900"
        >
          <div className="mb-3 flex items-center justify-between gap-2">
            <div className="min-w-0">
              <p className="truncate text-sm font-medium text-neutral-900 dark:text-neutral-100">
                {user?.fullName || user?.email}
              </p>
              <p className="text-xs capitalize text-neutral-500 dark:text-neutral-400">
                {user?.isSuperuser ? 'Admin' : 'Operator'}
              </p>
            </div>
            <button
              type="button"
              onClick={() => setMobileNavOpen(false)}
              aria-label="Close navigation menu"
              className="inline-flex h-9 w-9 flex-shrink-0 items-center justify-center rounded-md text-neutral-700 hover:bg-neutral-100 dark:text-neutral-200 dark:hover:bg-neutral-800"
            >
              <X className="h-5 w-5" aria-hidden="true" />
            </button>
          </div>
          <SidebarNav
            label="Main (menu)"
            className="space-y-1"
            onNavigate={closeDrawerToContent}
          />
          <div className="mt-4 flex flex-col gap-2 border-t border-neutral-200 pt-4 dark:border-neutral-700">
            <Button
              variant="outline"
              size="sm"
              onClick={() => {
                closeDrawerToContent();
                handleBuyCredits();
              }}
              disabled={!paymentsEnabled}
              title={paymentsEnabled ? undefined : PAYMENTS_OFF_MESSAGE}
            >
              Buy Credits
            </Button>
            <Button variant="outline" size="sm" onClick={handleLogout}>
              <LogOut className="mr-1 h-4 w-4" aria-hidden="true" />
              Logout
            </Button>
          </div>
        </div>
      </AccessibleOverlay>
      <div className="mx-auto flex max-w-7xl gap-6 px-4 py-6 sm:px-6 lg:px-8">
        <aside className="hidden w-60 flex-shrink-0 md:block">
          <SidebarNav />
        </aside>
        {/* min-w-0: a wide table scrolls inside its own overflow box instead of
            stretching main, and with it the whole page, past the screen (Bug #357). */}
        <main ref={mainRef} id="main-content" tabIndex={-1} className="min-w-0 flex-1 outline-none">
          <Outlet />
        </main>
      </div>

      {/* AI Assistant Sidebar - Available on all pages */}
      <AIAssistantSidebar />
    </div>
  );
}
