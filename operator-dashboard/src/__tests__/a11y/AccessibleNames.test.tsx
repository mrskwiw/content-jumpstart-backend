/**
 * Accessible names (QA 2026-12-23 wave 1 + 2: #326 #333 #334 #340,
 * issue-004/011/012/035/037/059).
 *
 * One RTL test per page: every input / select / checkbox / slider / radio and every
 * button must have a non-empty accessible name, and headings must not skip a level.
 */
import { describe, it, expect, beforeEach, jest } from '@jest/globals';
import { screen, waitFor, within, fireEvent } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders, renderWithRouter } from '@/__tests__/setup/test-utils';

import UsersTab from '@/components/settings/UsersTab';
import ContentReview from '@/pages/ContentReview';
import TemplateLibrary from '@/pages/TemplateLibrary';
import { PlatformSelector } from '@/components/wizard/PlatformSelector';
import Login from '@/pages/Login';
import Team from '@/pages/Team';
import AuditTrail from '@/pages/AuditTrail';
import { PreferencesTab } from '@/components/settings/PreferencesTab';
import { WorkflowsTab } from '@/components/settings/WorkflowsTab';
import { ToolCard } from '@/components/research/ToolCard';
import { OverviewTab } from '@/components/deliverables/tabs/OverviewTab';
import { QuickActionsDropdown } from '@/components/ui/QuickActionsDropdown';
import type { DeliverableDetails } from '@/types/domain';
import type { ResearchTool } from '@/api/research';

import { usersApi } from '@/api/users';
import { postsApi } from '@/api/posts';
import { projectsApi } from '@/api/projects';
import { clientsApi } from '@/api/clients';
import { teamsApi } from '@/api/teams';
import apiClient from '@/api/client';
import { clientsApi as indexClientsApi } from '@/api';

jest.mock('@/contexts/AuthContext', () => ({
  useAuth: () => ({
    user: { id: 'me', email: 'me@x.com' },
    login: jest.fn(),
    isAuthenticated: false,
    isLoading: false,
  }),
  AuthProvider: ({ children }: { children: unknown }) => children,
}));
jest.mock('@/api/users', () => ({
  usersApi: { list: jest.fn(), getStats: jest.fn(), create: jest.fn() },
}));
jest.mock('@/api/posts', () => ({ postsApi: { list: jest.fn() } }));
jest.mock('@/api/projects', () => ({ projectsApi: { list: jest.fn() } }));
jest.mock('@/api/clients', () => ({ clientsApi: { list: jest.fn() } }));
jest.mock('@/components/media/PostVisualButton', () => ({
  PostVisualButton: () => <span />,
}));
jest.mock('@/api/client');
jest.mock('@/api');
jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock('@/api/teams', () => ({
  TEAM_KEYS: { me: ['team', 'me'], invites: ['team', 'invites'], myInvites: ['team', 'invites', 'mine'] },
  teamsApi: {
    getMyTeam: jest.fn(),
    listInvites: jest.fn(),
    listMyInvites: jest.fn(),
    inviteMember: jest.fn(),
    revokeInvite: jest.fn(),
    acceptInvite: jest.fn(),
    declineInvite: jest.fn(),
  },
}));
jest.mock('@/api/audit', () => ({
  auditApi: {
    list: jest.fn().mockResolvedValue([]),
    stats: jest.fn().mockResolvedValue({
      totalEvents: 1, todayEvents: 1, failedActions: 0, securityEvents: 0, avgEventsPerDay: 1, retentionDays: 90,
    }),
    download: jest.fn(async () => new Blob(['x'])),
  },
}));
jest.mock('@/api/deliverables', () => ({ deliverablesApi: { markDelivered: jest.fn() } }));

const CONTROL_ROLES = ['textbox', 'searchbox', 'combobox', 'checkbox', 'radio', 'spinbox', 'slider', 'button'] as const;

/** Short human description of an element for failure messages. */
function describeEl(el: HTMLElement): string {
  const attrs = ['type', 'placeholder', 'id', 'class']
    .map(a => (el.getAttribute(a) ? `${a}="${(el.getAttribute(a) ?? '').slice(0, 40)}"` : ''))
    .filter(Boolean)
    .join(' ');
  return `<${el.tagName.toLowerCase()} ${attrs}>`;
}

/**
 * List every form control / button under `root` that has no accessible name.
 *
 * @param root - Element (or document body) to scan
 * @returns Descriptions of the unnamed controls; empty when all are named
 */
function unnamedControls(root: HTMLElement = document.body): string[] {
  const unnamed: string[] = [];
  const seen = new Set<HTMLElement>();
  for (const role of CONTROL_ROLES) {
    for (const el of within(root).queryAllByRole(role)) {
      if (seen.has(el)) continue;
      seen.add(el);
      try {
        expect(el).toHaveAccessibleName();
      } catch {
        unnamed.push(`${role}: ${describeEl(el)}`);
      }
    }
  }
  return unnamed;
}

/** Assert a page has at least one control and every one is named. */
function expectAllNamed(root: HTMLElement = document.body): void {
  const total = CONTROL_ROLES.reduce((n, r) => n + within(root).queryAllByRole(r).length, 0);
  expect(total).toBeGreaterThan(0);
  expect(unnamedControls(root)).toEqual([]);
}

/** Assert heading levels never jump down by more than one (e.g. h1 -> h3). */
function expectNoHeadingSkips(root: HTMLElement = document.body): void {
  const levels = within(root).getAllByRole('heading').map(h => Number(h.tagName.charAt(1)));
  const skips: string[] = [];
  levels.forEach((level, i) => {
    const prev = i === 0 ? 0 : levels[i - 1];
    if (level > prev + 1) skips.push(`h${prev || 'start'} -> h${level} (heading #${i + 1})`);
  });
  expect(skips).toEqual([]);
}

const me = { id: 'me', email: 'me@x.com', fullName: 'Me', isActive: true, isSuperuser: true, createdAt: '', updatedAt: null };
const other = { id: 'u2', email: 'o@x.com', fullName: 'Other', isActive: true, isSuperuser: false, createdAt: '', updatedAt: null };

const posts = [
  { id: 'p1', content: 'First post body', projectId: 'proj1', approval_status: 'pending', status: 'qa' },
  { id: 'p2', content: 'Second post body', projectId: 'proj1', approval_status: 'pending', status: 'qa' },
];

const templates = [
  { id: 1, name: 'Personal Story', description: 'Hook then story', bestFor: 'Authority', difficulty: 'medium', required: [], recommended: [], optional: [], requiresWebSearch: false },
  { id: 2, name: 'Industry Insight', description: 'Trend then analysis', bestFor: 'Thought leadership', difficulty: 'fast', required: ['seo_keyword_research'], recommended: [], optional: [], requiresWebSearch: true },
];

beforeEach(() => {
  jest.clearAllMocks();
  localStorage.clear();
  jest.mocked(usersApi.list).mockResolvedValue([me, other]);
  jest.mocked(usersApi.getStats).mockResolvedValue({ total: 2, active: 2, inactive: 0, admins: 1 });
  jest.mocked(postsApi.list).mockResolvedValue({ items: posts, metadata: {} } as never);
  jest.mocked(projectsApi.list).mockResolvedValue({ items: [{ id: 'proj1', name: 'Proj', clientId: 'c1', status: 'qa' }] } as never);
  jest.mocked(clientsApi.list).mockResolvedValue([{ id: 'c1', name: 'Client' }] as never);
  jest.mocked(apiClient.get).mockImplementation(((url: string) =>
    Promise.resolve({ data: url === '/api/generator/templates' ? templates : [] })) as never);
  jest.mocked(indexClientsApi.list).mockResolvedValue([] as never);
  jest.mocked(teamsApi.getMyTeam).mockResolvedValue({ team: null } as never);
  jest.mocked(teamsApi.listInvites).mockResolvedValue({ invites: [] } as never);
  jest.mocked(teamsApi.listMyInvites).mockResolvedValue({ invites: [] } as never);
});

describe('accessible names', () => {
  it('Settings > Users: filters and the Add User dialog fields are named (issue-004)', async () => {
    const user = userEvent.setup();
    renderWithProviders(<UsersTab />);
    await screen.findByText('o@x.com');
    expectAllNamed();

    await user.click(screen.getByRole('button', { name: /add user/i }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByRole('textbox', { name: 'Email' })).toBeInTheDocument();
    expect(within(dialog).getByRole('textbox', { name: 'Full Name' })).toBeInTheDocument();
    expect(within(dialog).getByLabelText('Password')).toBeInTheDocument();
    expectAllNamed(dialog);
  });

  it('Content Review: search, filters, select-checkboxes and icon buttons in all three views (issue-011)', async () => {
    const user = userEvent.setup();
    renderWithProviders(<ContentReview />);
    await screen.findByText('First post body');
    expectAllNamed();
    expect(screen.getAllByRole('checkbox', { name: /select post/i }).length).toBe(2);
    expectNoHeadingSkips();

    await user.click(screen.getByRole('button', { name: 'List view' }));
    await screen.findByRole('table');
    expectAllNamed();
    expect(screen.getByRole('checkbox', { name: 'Select all posts' })).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Full view' }));
    await screen.findByText('Second post body');
    expectAllNamed();
    expectNoHeadingSkips();
  });

  it('Templates: filters are named, headings do not skip, the detail panel is a named dialog (issue-012, #340)', async () => {
    const user = userEvent.setup();
    renderWithProviders(<TemplateLibrary />);
    await screen.findByText('Industry Insight');
    expectAllNamed();
    expectNoHeadingSkips();

    const card = screen.getByRole('button', { name: /personal story/i });
    await user.click(card);
    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveAccessibleName(/personal story/i);
    expect(within(dialog).getByRole('button', { name: 'Close template details' })).toBeInTheDocument();
    expectAllNamed(dialog);

    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(card).toHaveFocus();
  });

  it('Wizard platform step: cards are named, operable radios (issue-035)', async () => {
    const onChange = jest.fn();
    const user = userEvent.setup();
    renderWithProviders(<PlatformSelector selected="linkedin" onChange={onChange} />);
    expectAllNamed();
    expect(screen.getAllByRole('radio')).toHaveLength(5);
    expect(screen.getByRole('radio', { name: /linkedin/i })).toBeChecked();

    await user.click(screen.getByRole('radio', { name: /facebook/i }));
    expect(onChange).toHaveBeenCalledWith('facebook');
  });

  it('Login (step 1): fields are named and carry autocomplete hints (issue-037)', () => {
    renderWithRouter(<Login />);
    expectAllNamed();
    expect(screen.getByLabelText('Email address')).toHaveAttribute('autocomplete', 'email');
    expect(screen.getByLabelText('Password')).toHaveAttribute('autocomplete', 'current-password');
  });

  it('Team: the create-team name field is named (#340)', async () => {
    renderWithProviders(<Team />);
    await screen.findByText(/not on a team yet/i);
    expect(screen.getByRole('textbox', { name: 'Team name' })).toBeInTheDocument();
    expectAllNamed();
  });

  it('Audit Trail: search and all five filters are named (#340)', async () => {
    renderWithProviders(<AuditTrail />);
    await screen.findByRole('combobox', { name: 'Action Type' });
    for (const name of ['Action Type', 'Resource Type', 'Status', 'User', 'Date Range']) {
      expect(screen.getByRole('combobox', { name })).toBeInTheDocument();
    }
    expect(screen.getByRole('textbox', { name: /search audit log/i })).toBeInTheDocument();
    expectAllNamed();
  });

  it('Settings > Preferences: theme and timezone selects are named', () => {
    renderWithProviders(<PreferencesTab />);
    expect(screen.getByRole('combobox', { name: 'Theme' })).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: 'Timezone' })).toBeInTheDocument();
    expectAllNamed();
  });

  it('Settings > Workflows: the days-delay slider is named', () => {
    renderWithProviders(<WorkflowsTab />);
    expect(screen.getByRole('slider', { name: 'Days Delay' })).toBeInTheDocument();
    expectAllNamed();
  });

  it('Research tool cards expose their selected state (#340)', () => {
    const tool: ResearchTool = { name: 'seo', label: 'SEO Keyword Research', credits: 400, status: 'available', category: 'seo' };
    const { rerender } = renderWithProviders(<ToolCard tool={tool} isSelected={false} onToggle={jest.fn()} />);
    expect(screen.getByRole('button', { name: /seo keyword research/i })).toHaveAttribute('aria-pressed', 'false');
    rerender(<ToolCard tool={tool} isSelected onToggle={jest.fn()} />);
    expect(screen.getByRole('button', { name: /seo keyword research/i })).toHaveAttribute('aria-pressed', 'true');
  });

  it('Mark Delivered dialog: named close button, Escape closes it (#340)', async () => {
    const user = userEvent.setup();
    const deliverable = {
      id: 'd1', projectId: 'p', clientId: 'c', format: 'pdf', path: 'x.pdf',
      createdAt: '2026-12-01T00:00:00Z', status: 'ready', fileSizeBytes: 10,
      filePreviewTruncated: false, posts: [], researchResults: [],
    } as unknown as DeliverableDetails;
    renderWithProviders(<OverviewTab deliverable={deliverable} />);
    await user.click(screen.getByRole('button', { name: /^mark delivered$/i }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByRole('button', { name: 'Close dialog' })).toBeInTheDocument();
    expectAllNamed(dialog);
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  });

  it('Row action menus (Clients): trigger is named and Escape closes the open menu (issue-059)', async () => {
    const user = userEvent.setup();
    renderWithProviders(
      <QuickActionsDropdown actions={[{ label: 'View Details', onClick: jest.fn() }]} />,
    );
    const trigger = screen.getByRole('button', { name: 'More actions' });
    await user.click(trigger);
    expect(trigger).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByRole('button', { name: 'View Details' })).toBeInTheDocument();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('button', { name: 'View Details' })).not.toBeInTheDocument();
    expect(trigger).toHaveFocus();
  });

  it('Row action menus: Escape pressed in another row does not pull focus back', async () => {
    const user = userEvent.setup();
    renderWithProviders(
      <div>
        <QuickActionsDropdown actions={[{ label: 'Open A', onClick: jest.fn() }]} />
        <QuickActionsDropdown actions={[{ label: 'Open B', onClick: jest.fn() }]} />
      </div>,
    );
    const [first, second] = screen.getAllByRole('button', { name: 'More actions' });
    await user.click(first);
    second.focus();
    fireEvent.keyDown(second, { key: 'Escape' });
    expect(second).toHaveFocus();
  });
});
