/**
 * QA #335 issue-022 / issue-052: the Audit Trail export actually saves a file (real
 * downloadBlob, no mock of it), carries the page's filters, and rows read humanely.
 */
import { describe, it, expect, jest, beforeEach, afterEach } from '@jest/globals';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import AuditTrail from '../AuditTrail';
import apiClient from '@/api/client';
import { auditApi, type AuditEntry } from '@/api/audit';

jest.mock('@/api/client', () => ({ __esModule: true, default: { get: jest.fn() } }));
jest.mock('@/api/audit', () => {
  const actual = jest.requireActual('@/api/audit') as typeof import('@/api/audit');
  return { ...actual, auditApi: { ...actual.auditApi, list: jest.fn(), stats: jest.fn() } };
});

const http = apiClient as unknown as { get: jest.Mock };
const audit = auditApi as jest.Mocked<typeof auditApi>;

const teamInviteRow: AuditEntry = {
  id: 'al-1',
  timestamp: new Date().toISOString(),
  user: { id: 'u1', name: 'Owner', email: 'o@example.com', role: 'User' },
  action: 'Invited to team',
  actionType: 'create',
  resource: 'Team invite: Acme',
  resourceType: 'team_invite',
  details: 'role=editor invitee=j***@example.com',
  ipAddress: '203.0.113.9',
  status: 'success',
};

describe('Audit Trail export triggers a download', () => {
  let createUrl: jest.Mock;
  let revokeUrl: jest.Mock;
  let clickSpy: jest.SpiedFunction<() => void>;
  let downloads: string[];

  beforeEach(() => {
    jest.clearAllMocks();
    audit.list.mockResolvedValue([teamInviteRow]);
    audit.stats.mockResolvedValue({
      totalEvents: 1, todayEvents: 1, failedActions: 0, securityEvents: 0, avgEventsPerDay: 0, retentionDays: 90,
    });
    createUrl = jest.fn(() => 'blob:audit');
    revokeUrl = jest.fn();
    Object.defineProperty(URL, 'createObjectURL', { value: createUrl, configurable: true, writable: true });
    Object.defineProperty(URL, 'revokeObjectURL', { value: revokeUrl, configurable: true, writable: true });
    downloads = [];
    clickSpy = jest.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
      downloads.push(this.download);
    });
    http.get.mockResolvedValue({ data: new Blob(['x']) });
  });

  afterEach(() => clickSpy.mockRestore());

  async function openExport() {
    const user = userEvent.setup();
    renderWithProviders(<AuditTrail />);
    await user.click(await screen.findByRole('button', { name: /^export$/i }));
    return user;
  }

  it.each([
    ['CSV Format', 'csv'],
    ['JSON Format', 'json'],
  ])('%s saves audit_log.%s through the authenticated client', async (label, ext) => {
    const user = await openExport();
    await user.click(await screen.findByRole('button', { name: new RegExp(label, 'i') }));
    await waitFor(() => expect(downloads).toEqual([`audit_log.${ext}`]));
    expect(http.get).toHaveBeenCalledWith(`/api/audit/export.${ext}`, expect.objectContaining({ responseType: 'blob' }));
    expect(createUrl).toHaveBeenCalledTimes(1);
    expect(revokeUrl).toHaveBeenCalledWith('blob:audit');
  });

  it('opens an accessible dialog and closes it after saving', async () => {
    const user = await openExport();
    const dialog = await screen.findByRole('dialog', { name: /export audit logs/i });
    await user.click(within(dialog).getByRole('button', { name: /csv format/i }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  });

  it('sends the date range and the select filters with the request', async () => {
    const user = userEvent.setup();
    renderWithProviders(<AuditTrail />);
    await user.selectOptions(await screen.findByLabelText('Status'), 'failed');
    await user.selectOptions(screen.getByLabelText('Date Range'), 'week');
    await user.click(screen.getByRole('button', { name: /^export$/i }));
    await user.click(await screen.findByRole('button', { name: /csv format/i }));
    // AuthProvider's boot also GETs /api/auth/me through this client: pick the export call.
    const isExport = (call: unknown[]): boolean => String(call[0]).startsWith('/api/audit/export');
    await waitFor(() => expect(http.get.mock.calls.some(isExport)).toBe(true));
    const exportCall = http.get.mock.calls.find(isExport) as unknown[];
    const params = (exportCall[1] as { params: Record<string, string> }).params;
    expect(params.status).toBe('failed');
    expect(typeof params.date_from).toBe('string');
    expect(Number.isNaN(Date.parse(params.date_from))).toBe(false);
  });

  it('shows exportError without raw exception text when the request fails', async () => {
    http.get.mockRejectedValue(new Error('Traceback: boom at line 3'));
    const user = await openExport();
    await user.click(await screen.findByRole('button', { name: /json format/i }));
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(/export failed/i);
    expect(alert).not.toHaveTextContent(/traceback|boom/i);
    expect(downloads).toEqual([]);
  });
});

describe('Audit rows read humanely (issue-052)', () => {
  it('shows "Team invite", never the raw team_invite, and the IP', async () => {
    audit.list.mockResolvedValue([teamInviteRow]);
    audit.stats.mockResolvedValue({
      totalEvents: 1, todayEvents: 1, failedActions: 0, securityEvents: 0, avgEventsPerDay: 0, retentionDays: 90,
    });
    renderWithProviders(<AuditTrail />);
    const row = (await screen.findByText('Team invite: Acme')).closest('tr') as HTMLElement;
    expect(within(row).getByText('Team invite')).toBeInTheDocument();
    expect(row).not.toHaveTextContent(/team_invite/i);
    expect(row).toHaveTextContent('203.0.113.9');
    expect(row).toHaveTextContent('j***@example.com');
  });
});
