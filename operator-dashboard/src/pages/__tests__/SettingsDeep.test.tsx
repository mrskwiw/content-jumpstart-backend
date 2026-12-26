/**
 * Comprehensive tests for Settings page (1,139 LOC)
 *
 * Coverage focus:
 * - Tab switching between 7 tabs
 * - Integration cards and configuration
 * - Workflow rules and toggles
 * - Notification settings
 * - Preferences (theme, timezone)
 * - Security features
 * - Data tab (administrators only): whole-database download, workspace close
 * - User interactions
 */

import { describe, it, expect, beforeEach, afterEach } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import { within } from '@testing-library/react';
import { renderWithProviders, userEvent } from '@/__tests__/setup/test-utils';
import Settings from '../Settings';
import { AxiosError } from 'axios';
import { authApi } from '@/api/auth';
import type { User } from '@/types/api';

/**
 * Sign the AuthProvider in as `user`: AUTH-COOKIES boots from GET /api/auth/me, not
 * from stored tokens.
 */
function signInAs(user: Partial<User>): void {
  jest.spyOn(authApi, 'me').mockResolvedValue(user as User);
}

// The Integrations tab shows an error (not "Not configured" cards) when its status
// requests fail (#341), so give it real answers instead of hitting the network.
jest.mock('@/api/settings', () => ({
  settingsApi: {
    getWebSearchConfig: jest.fn().mockResolvedValue({
      provider: 'stub',
      brave_api_key_configured: false,
      tavily_api_key_configured: false,
      serpapi_api_key_configured: false,
    }),
    getIntegrationStatus: jest.fn().mockResolvedValue({ anthropic: true }),
    testConnection: jest.fn(),
    updateWebSearchConfig: jest.fn(),
  },
}));

// Mock window.URL
global.URL.createObjectURL = jest.fn(() => 'blob:mock-url');
global.URL.revokeObjectURL = jest.fn();

// Mock fetch for database operations
global.fetch = jest.fn();

describe('Settings Page', () => {
  afterEach(() => {
    jest.mocked(authApi.me).mockRestore();
  });

  beforeEach(() => {
    jest.clearAllMocks();
    localStorage.clear();
    // Signed out unless a test calls signInAs().
    jest.spyOn(authApi, 'me').mockRejectedValue(
      new AxiosError('401', '401', undefined, null, {
        data: {}, status: 401, statusText: '401', headers: {}, config: {} as never,
      })
    );
    // Settings derives the active tab from the URL (?tab=), and renderWithProviders uses
    // a BrowserRouter backed by the shared window.location — reset it so a tab click in
    // one test can't leak a ?tab= param into the next test's initial render.
    window.history.pushState({}, '', '/');

    // Mock successful fetch responses
    (global.fetch).mockResolvedValue({
      ok: true,
      blob: async () => new Blob(['mock backup data']),
      json: async () => ({ success: true }),
      headers: {
        get: (name: string) => {
          if (name === 'Content-Disposition') {
            return 'attachment; filename="backup.db"';
          }
          return null;
        },
      },
    } as Response);
  });

  describe('Initial Rendering', () => {
    it('should render settings header', () => {
      renderWithProviders(<Settings />);
      expect(screen.getByText(/advanced settings/i)).toBeInTheDocument();
    });

    it('should render all tab buttons', () => {
      renderWithProviders(<Settings />);

      expect(screen.getByText('Integrations')).toBeInTheDocument();
      expect(screen.getByText('Workflows')).toBeInTheDocument();
      expect(screen.getByText('Notifications')).toBeInTheDocument();
      expect(screen.getByText('Preferences')).toBeInTheDocument();
      expect(screen.getByText('Security')).toBeInTheDocument();
      // Data is administrators-only (whole-database download, workspace close).
      expect(screen.queryByText('Data')).not.toBeInTheDocument();
      expect(screen.queryByText('Database')).not.toBeInTheDocument(); // retired SQLite-era tab
    });

    it('should show integrations tab by default', () => {
      renderWithProviders(<Settings />);

      expect(screen.getByText(/anthropic claude api/i)).toBeInTheDocument();
    });

    it('should not render a Save footer on tabs with nothing to save', () => {
      renderWithProviders(<Settings />);

      expect(screen.queryByText(/reset to defaults/i)).not.toBeInTheDocument();
      expect(screen.queryByText(/save changes/i)).not.toBeInTheDocument();
    });
  });

  describe('Tab Navigation', () => {
    it('should switch to workflows tab', async () => {
      const user = userEvent.setup();
      renderWithProviders(<Settings />);

      const workflowsTab = screen.getByRole('button', { name: /workflows/i });
      await user.click(workflowsTab);

      await waitFor(() => {
        expect(screen.getByText(/workflow automation/i)).toBeInTheDocument();
      });
    });

    it('should switch to notifications tab', async () => {
      const user = userEvent.setup();
      renderWithProviders(<Settings />);

      const notificationsTab = screen.getByRole('button', { name: /notifications/i });
      await user.click(notificationsTab);

      await waitFor(() => {
        expect(screen.getByText(/email notifications/i)).toBeInTheDocument();
        expect(screen.getByText(/in-app notifications/i)).toBeInTheDocument();
      });
    });

    it('should switch to preferences tab', async () => {
      const user = userEvent.setup();
      renderWithProviders(<Settings />);

      const preferencesTab = screen.getByRole('button', { name: /preferences/i });
      await user.click(preferencesTab);

      await waitFor(() => {
        expect(screen.getByText(/ui preferences/i)).toBeInTheDocument();
        expect(screen.getByText(/theme/i)).toBeInTheDocument();
      });
    });

    it('should switch to security tab', async () => {
      const user = userEvent.setup();
      renderWithProviders(<Settings />);

      const securityTab = screen.getByRole('button', { name: /security/i });
      await user.click(securityTab);

      await waitFor(() => {
        expect(screen.getByText(/session management/i)).toBeInTheDocument();
        expect(screen.getByText(/password & authentication/i)).toBeInTheDocument();
      });
    });

    it('shows the Data tab to administrators, with the whole-database download', async () => {
      const user = userEvent.setup();
      signInAs({ isSuperuser: true });
      renderWithProviders(<Settings />);

      await user.click(await screen.findByRole('button', { name: /^data$/i }));

      await waitFor(() => {
        expect(screen.getByText('Download whole database')).toBeInTheDocument();
        expect(screen.getByText('Close workspace')).toBeInTheDocument();
      });
      expect(window.location.search).toContain('tab=data');
    });

    it('does not open the Data tab for a non-administrator, even by deep link', () => {
      signInAs({ isSuperuser: false });
      window.history.pushState({}, '', '/?tab=data');
      renderWithProviders(<Settings />);

      expect(screen.queryByRole('button', { name: /^data$/i })).not.toBeInTheDocument();
      expect(screen.queryByText('Download whole database')).not.toBeInTheDocument();
    });

    it('should switch to users tab for admin', async () => {
      const user = userEvent.setup();
      // AuthProvider signs in from GET /api/auth/me (AUTH-COOKIES); the User model
      // is camelCase.
      signInAs({ isSuperuser: true });

      renderWithProviders(<Settings />);

      // Wait for the auth effect to populate the user and reveal the admin tab.
      const usersTab = await screen.findByRole('button', { name: /users/i });
      await user.click(usersTab);

      // Users tab renders UsersTab component; active tab gets the primary border.
      await waitFor(() => {
        expect(usersTab.className).toMatch(/border-primary/);
      });
    });

    it('honors a ?tab=credits deep-link on initial render', () => {
      window.history.pushState({}, '', '/?tab=credits');

      renderWithProviders(<Settings />);

      // Tab is derived from the URL during render, so Credits is active immediately.
      const creditsTab = screen.getByRole('button', { name: /credits/i });
      expect(creditsTab.className).toMatch(/border-primary/);
    });

    it('reflects a tab change back into the URL (bidirectional sync)', async () => {
      const user = userEvent.setup();
      renderWithProviders(<Settings />);

      await user.click(screen.getByRole('button', { name: /security/i }));

      await waitFor(() => {
        expect(window.location.search).toContain('tab=security');
      });
      // And the URL is the source of truth, so the Security tab is active.
      expect(screen.getByRole('button', { name: /security/i }).className).toMatch(/border-primary/);
    });

    it('should not show users tab for non-admin', () => {
      localStorage.setItem('user', JSON.stringify({ is_superuser: false }));

      renderWithProviders(<Settings />);

      expect(screen.queryByRole('button', { name: /users/i })).not.toBeInTheDocument();
    });
  });

  describe('Integrations Tab', () => {
    it('should render all integration cards', () => {
      renderWithProviders(<Settings />);

      expect(screen.getByText(/anthropic claude api/i)).toBeInTheDocument();
      expect(screen.getByText(/email service \(sendgrid\)/i)).toBeInTheDocument();
      expect(screen.getByText(/cloud storage \(s3\)/i)).toBeInTheDocument();
      expect(screen.getByText(/analytics \(google analytics\)/i)).toBeInTheDocument();
    });

    it('should show integration status badges', () => {
      renderWithProviders(<Settings />);

      const statusBadges = screen.getAllByText(/connected|disconnected|error/i);
      expect(statusBadges.length).toBeGreaterThan(0);
    });

    it('should render configure buttons for integrations', () => {
      renderWithProviders(<Settings />);

      const configureButtons = screen.getAllByText(/configure|connect/i);
      expect(configureButtons.length).toBeGreaterThan(3);
    });

    it('should open configure modal on button click', async () => {
      const user = userEvent.setup();
      renderWithProviders(<Settings />);

      // Query buttons, not text: /connect/i also matches the "Connected"/
      // "Disconnected" status badges, which aren't clickable.
      const configureButtons = screen.getAllByRole('button', { name: /configure|connect/i });
      await user.click(configureButtons[0]);

      await waitFor(() => {
        expect(screen.getByText(/integration settings and credentials/i)).toBeInTheDocument();
      });
    });

    it('should close configure modal', async () => {
      const user = userEvent.setup();
      renderWithProviders(<Settings />);

      const configureButtons = screen.getAllByRole('button', { name: /configure|connect/i });
      await user.click(configureButtons[0]);

      await waitFor(() => {
        expect(screen.getByText(/integration settings and credentials/i)).toBeInTheDocument();
      });

      // The modal has both an X (aria-label "Close integration configuration")
      // and a footer "Close" button; target the X by its specific label.
      const closeButton = screen.getByRole('button', { name: /close integration configuration/i });
      await user.click(closeButton);

      await waitFor(() => {
        expect(screen.queryByText(/integration settings and credentials/i)).not.toBeInTheDocument();
      });
    });

    it('discloses Coming Soon upfront for mock integrations instead of a misleading live status (Bug fix 2026-09-19)', () => {
      renderWithProviders(<Settings />);

      // Email / Storage / Analytics have no real configuration
      // UI behind them — they must show "Coming Soon" on the card itself, not a
      // "Connected"/"Error" badge that only reveals the truth after a click.
      const comingSoonBadges = screen.getAllByText(/coming soon/i);
      expect(comingSoonBadges.length).toBeGreaterThanOrEqual(3);

      // The corresponding buttons must be disabled, not a clickable "Configure".
      const comingSoonButtons = screen.getAllByRole('button', { name: /coming soon/i });
      expect(comingSoonButtons.length).toBeGreaterThanOrEqual(3); // email, storage, analytics: Anthropic is live (Bug #317)
      comingSoonButtons.forEach((btn) => expect(btn).toBeDisabled());
    });

    it('leaves real, working integrations (pytrends/brave/tavily/serpapi) with a real status badge and enabled button', () => {
      renderWithProviders(<Settings />);

      const realButtons = screen.getAllByRole('button', { name: /^(configure|connect)$/i });
      expect(realButtons.length).toBeGreaterThan(0);
      realButtons.forEach((btn) => expect(btn).not.toBeDisabled());
    });
  });

  describe('Google Trends status (BUGS #279)', () => {
    it('does not claim a connection when the health check fails', async () => {
      const { default: apiClient } = await import('@/api/client');
      const spy = jest.spyOn(apiClient, 'get').mockRejectedValue(new Error('404'));
      renderWithProviders(<Settings />);

      const title = await screen.findByRole('heading', { name: 'Google Trends (Pytrends)' });
      const card = title.closest('.rounded-lg') as HTMLElement;
      expect(card).not.toBeNull();
      expect(within(card).queryByText(/last synced/i)).not.toBeInTheDocument();
      expect(within(card).queryByText(/^connected$/i)).not.toBeInTheDocument();
      spy.mockRestore();
    });
  });

  describe('Workflows Tab', () => {
    it('should render workflow rules', async () => {
      const user = userEvent.setup();
      renderWithProviders(<Settings />);

      const workflowsTab = screen.getByRole('button', { name: /workflows/i });
      await user.click(workflowsTab);

      await waitFor(() => {
        expect(screen.getByText(/send client satisfaction survey/i)).toBeInTheDocument();
      });
    });

    it('should render workflow toggle switches', async () => {
      const user = userEvent.setup();
      renderWithProviders(<Settings />);

      const workflowsTab = screen.getByRole('button', { name: /workflows/i });
      await user.click(workflowsTab);

      await waitFor(() => {
        const toggles = screen.getAllByRole('checkbox');
        expect(toggles.length).toBeGreaterThan(0);
      });
    });

    it('should render workflow configuration sliders', async () => {
      const user = userEvent.setup();
      renderWithProviders(<Settings />);

      const workflowsTab = screen.getByRole('button', { name: /workflows/i });
      await user.click(workflowsTab);

      await waitFor(() => {
        expect(screen.getByText(/days delay/i)).toBeInTheDocument();
        const sliders = screen.getAllByRole('slider');
        expect(sliders.length).toBeGreaterThan(0);
      });
    });

    it('should handle workflow toggle', async () => {
      const user = userEvent.setup();
      renderWithProviders(<Settings />);

      const workflowsTab = screen.getByRole('button', { name: /workflows/i });
      await user.click(workflowsTab);

      await waitFor(async () => {
        const toggle = screen.getAllByRole('checkbox')[0];
        await user.click(toggle);
      });

      // Mutation would be called in real scenario
    });

    it('should handle slider value change', async () => {
      const user = userEvent.setup();
      renderWithProviders(<Settings />);

      const workflowsTab = screen.getByRole('button', { name: /workflows/i });
      await user.click(workflowsTab);

      await waitFor(async () => {
        const slider = screen.getAllByRole('slider')[0];
        await user.type(slider, '20');
      });
    });

    it('should render create new workflow button', async () => {
      const user = userEvent.setup();
      renderWithProviders(<Settings />);

      const workflowsTab = screen.getByRole('button', { name: /workflows/i });
      await user.click(workflowsTab);

      await waitFor(() => {
        expect(screen.getByText(/create new workflow rule/i)).toBeInTheDocument();
      });
    });

    it('marks "Create New Workflow Rule" as Coming Soon and disabled instead of a silent no-op (Bug fix 2026-09-19)', async () => {
      const user = userEvent.setup();
      renderWithProviders(<Settings />);

      const workflowsTab = screen.getByRole('button', { name: /workflows/i });
      await user.click(workflowsTab);

      await waitFor(() => {
        const createButton = screen.getByRole('button', { name: /create new workflow rule/i });
        expect(createButton).toBeDisabled();
        expect(createButton).toHaveTextContent(/coming soon/i);
      });
    });
  });

  describe('Notifications Tab', () => {
    it('should render email notification settings', async () => {
      const user = userEvent.setup();
      renderWithProviders(<Settings />);

      const notificationsTab = screen.getByRole('button', { name: /notifications/i });
      await user.click(notificationsTab);

      await waitFor(() => {
        expect(screen.getByText(/deliverable ready for client/i)).toBeInTheDocument();
        expect(screen.getByText(/new project assigned/i)).toBeInTheDocument();
        expect(screen.getByText(/deadline approaching/i)).toBeInTheDocument();
      });
    });

    it('should render in-app notification settings', async () => {
      const user = userEvent.setup();
      renderWithProviders(<Settings />);

      const notificationsTab = screen.getByRole('button', { name: /notifications/i });
      await user.click(notificationsTab);

      await waitFor(() => {
        expect(screen.getByText(/desktop notifications/i)).toBeInTheDocument();
        expect(screen.getByText(/sound alerts/i)).toBeInTheDocument();
        expect(screen.getByText(/daily activity summary/i)).toBeInTheDocument();
      });
    });

    it('should have toggle switches for notifications', async () => {
      const user = userEvent.setup();
      renderWithProviders(<Settings />);

      const notificationsTab = screen.getByRole('button', { name: /notifications/i });
      await user.click(notificationsTab);

      await waitFor(() => {
        const toggles = screen.getAllByRole('checkbox');
        expect(toggles.length).toBeGreaterThan(5);
      });
    });
  });

  describe('Preferences Tab', () => {
    it('should render theme selector', async () => {
      const user = userEvent.setup();
      renderWithProviders(<Settings />);

      const preferencesTab = screen.getByRole('button', { name: /preferences/i });
      await user.click(preferencesTab);

      await waitFor(() => {
        // The Theme/Timezone <label>s aren't associated with their <select>s
        // (no htmlFor/id), so query positionally: [0] = theme, [1] = timezone.
        const themeSelect = screen.getAllByRole('combobox')[0];
        expect(themeSelect).toBeInTheDocument();
      });
    });

    it('should render timezone selector', async () => {
      const user = userEvent.setup();
      renderWithProviders(<Settings />);

      const preferencesTab = screen.getByRole('button', { name: /preferences/i });
      await user.click(preferencesTab);

      await waitFor(() => {
        const timezoneSelect = screen.getAllByRole('combobox')[1];
        expect(timezoneSelect).toBeInTheDocument();
      });
    });

    it('should have multiple timezone options', async () => {
      const user = userEvent.setup();
      renderWithProviders(<Settings />);

      const preferencesTab = screen.getByRole('button', { name: /preferences/i });
      await user.click(preferencesTab);

      await waitFor(() => {
        expect(screen.getByText(/eastern time/i)).toBeInTheDocument();
        expect(screen.getByText(/pacific time/i)).toBeInTheDocument();
      });
    });

    it('should handle theme change', async () => {
      const user = userEvent.setup();
      renderWithProviders(<Settings />);

      const preferencesTab = screen.getByRole('button', { name: /preferences/i });
      await user.click(preferencesTab);

      await waitFor(async () => {
        // Theme select is the first combobox (labels aren't associated).
        const themeSelect = screen.getAllByRole('combobox')[0];
        await user.selectOptions(themeSelect, 'dark');
        expect(themeSelect).toHaveValue('dark');
      });
    });

    it('should render view mode toggles', async () => {
      const user = userEvent.setup();
      renderWithProviders(<Settings />);

      const preferencesTab = screen.getByRole('button', { name: /preferences/i });
      await user.click(preferencesTab);

      await waitFor(() => {
        expect(screen.getByText(/compact view mode/i)).toBeInTheDocument();
        expect(screen.getByText(/auto-refresh data/i)).toBeInTheDocument();
      });
    });
  });

  describe('Security Tab', () => {
    it('should render session management section', async () => {
      const user = userEvent.setup();
      renderWithProviders(<Settings />);

      const securityTab = screen.getByRole('button', { name: /security/i });
      await user.click(securityTab);

      await waitFor(() => {
        expect(screen.getByText(/session management/i)).toBeInTheDocument();
        expect(screen.getByText(/active session/i)).toBeInTheDocument();
      });
    });

    it('should render sign out button', async () => {
      const user = userEvent.setup();
      renderWithProviders(<Settings />);

      const securityTab = screen.getByRole('button', { name: /security/i });
      await user.click(securityTab);

      await waitFor(() => {
        expect(screen.getByText(/sign out & clear session/i)).toBeInTheDocument();
      });
    });

    it('should render password section', async () => {
      const user = userEvent.setup();
      renderWithProviders(<Settings />);

      const securityTab = screen.getByRole('button', { name: /security/i });
      await user.click(securityTab);

      await waitFor(() => {
        expect(screen.getByText(/password & authentication/i)).toBeInTheDocument();
        expect(screen.getByText(/change password/i)).toBeInTheDocument();
        expect(screen.getByText(/two-factor authentication/i)).toBeInTheDocument();
      });
    });

    // The privacy-section export control is role-aware (SecurityTab reads
    // user.isSuperuser). AuthProvider signs in from GET /api/auth/me, so each case
    // signs in with signInAs(). Split by role so a
    // removal/mislabel of the real export control — or an access-control regression that
    // shows the full-instance export to a non-superuser — fails the suite.
    it('points a superuser to Settings → Data for the whole-database download', async () => {
      const user = userEvent.setup();
      signInAs({ isSuperuser: true });
      renderWithProviders(<Settings />);

      await user.click(screen.getByRole('button', { name: /security/i }));

      await waitFor(() => {
        expect(screen.getByText(/data & privacy/i)).toBeInTheDocument();
        expect(screen.getByText(/settings → data/i)).toBeInTheDocument();
        expect(screen.getByRole('button', { name: /delete my account/i })).toBeInTheDocument();
      });
      expect(
        screen.queryByRole('button', { name: /export all data \(full instance\)/i })
      ).not.toBeInTheDocument();
    });

    it('offers a non-superuser only their own data (no whole-database download)', async () => {
      const user = userEvent.setup();
      signInAs({ isSuperuser: false });
      renderWithProviders(<Settings />);

      await user.click(screen.getByRole('button', { name: /security/i }));

      await waitFor(() => {
        expect(screen.getByText(/data & privacy/i)).toBeInTheDocument();
        expect(screen.getByText(/per-client exports are available/i)).toBeInTheDocument();
        expect(screen.getByRole('button', { name: /delete my account/i })).toBeInTheDocument();
      });
      expect(screen.queryByText(/settings → data/i)).not.toBeInTheDocument();
    });
  });

  describe('User Interactions', () => {
    it('should show Save / Reset on the Preferences tab and save', async () => {
      const user = userEvent.setup();
      localStorage.clear();
      renderWithProviders(<Settings />);
      await user.click(screen.getByRole('button', { name: /preferences/i }));

      await user.click(screen.getByLabelText('Compact view mode'));
      await user.click(screen.getByRole('button', { name: /save changes/i }));
      expect(localStorage.getItem('cj:settings:preferences')).toContain('"compactView":true');
      expect(screen.getByRole('button', { name: /reset to defaults/i })).toBeInTheDocument();
    });
  });

  describe('Modal Interactions', () => {
    it('should close modal with X button', async () => {
      const user = userEvent.setup();
      renderWithProviders(<Settings />);

      const configureButtons = screen.getAllByText(/configure|connect/i);
      await user.click(configureButtons[0]);

      await waitFor(async () => {
        const closeButtons = screen.getAllByRole('button');
        const xButton = closeButtons.find(btn => btn.querySelector('svg'));
        if (xButton) await user.click(xButton);
      });

      await waitFor(() => {
        expect(screen.queryByText(/integration settings/i)).not.toBeInTheDocument();
      });
    });
  });
});
