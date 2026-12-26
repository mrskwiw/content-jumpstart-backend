/**
 * QA-1223 (#342): the Audit Trail "Today" counts the user's local day, and the export
 * carries the search box and the User filter like it does the other filters.
 */
import { describe, it, expect, jest, beforeEach, afterEach } from '@jest/globals';
import { screen, waitFor } from '@testing-library/react';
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

function entry(id: string, userId: string, name: string, action: string, at: Date): AuditEntry {
  return {
    id,
    timestamp: at.toISOString(),
    user: { id: userId, name, email: `${name.toLowerCase()}@example.com`, role: 'User' },
    action,
    actionType: 'update',
    resource: 'Client: Acme',
    resourceType: 'client',
    details: '',
    ipAddress: '',
    status: 'success',
  };
}

const localMidnight = new Date();
localMidnight.setHours(0, 0, 0, 0);

describe('Audit Trail local day and export filters', () => {
  let clickSpy: jest.SpiedFunction<() => void>;

  beforeEach(() => {
    jest.clearAllMocks();
    audit.list.mockResolvedValue([
      entry('al-today', 'u1', 'Ann', 'Edited today', new Date(Date.now() - 1000)),
      entry('al-late', 'u2', 'Bob', 'Edited late yesterday', new Date(localMidnight.getTime() - 60_000)),
    ]);
    audit.stats.mockResolvedValue({
      totalEvents: 2, todayEvents: 1, failedActions: 0, securityEvents: 0, avgEventsPerDay: 0, retentionDays: 90,
    });
    Object.defineProperty(URL, 'createObjectURL', { value: jest.fn(() => 'blob:x'), configurable: true, writable: true });
    Object.defineProperty(URL, 'revokeObjectURL', { value: jest.fn(), configurable: true, writable: true });
    clickSpy = jest.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined);
    http.get.mockResolvedValue({ data: new Blob(['x']) });
  });

  afterEach(() => clickSpy.mockRestore());

  it('asks for stats in the browser time zone, so "Today" is the local day', async () => {
    renderWithProviders(<AuditTrail />);
    await screen.findByText('Edited today');
    expect(audit.stats).toHaveBeenCalledWith(-new Date().getTimezoneOffset());
  });

  it('the Today date range is the local calendar day, not a rolling 24 hours', async () => {
    const user = userEvent.setup();
    renderWithProviders(<AuditTrail />);
    await screen.findByText('Edited today');
    await user.selectOptions(screen.getByLabelText('Date Range'), 'today');
    expect(screen.getByText('Edited today')).toBeInTheDocument();
    expect(screen.queryByText('Edited late yesterday')).not.toBeInTheDocument();
  });

  it('exports with the search text and the selected user', async () => {
    const user = userEvent.setup();
    renderWithProviders(<AuditTrail />);
    await user.type(await screen.findByPlaceholderText(/search by action/i), 'edited');
    await user.selectOptions(screen.getByLabelText('User'), 'u2');
    await user.click(screen.getByRole('button', { name: /^export$/i }));
    await user.click(await screen.findByRole('button', { name: /csv format/i }));
    // AuthProvider's boot also GETs /api/auth/me through this client: pick the export call.
    const isExport = (call: unknown[]): boolean => String(call[0]).startsWith('/api/audit/export');
    await waitFor(() => expect(http.get.mock.calls.some(isExport)).toBe(true));
    const exportCall = http.get.mock.calls.find(isExport) as unknown[];
    const params = (exportCall[1] as { params: Record<string, string> }).params;
    expect(params.search).toBe('edited');
    expect(params.user_id).toBe('u2');
  });

  it('the dialog says the export covers every filter', async () => {
    const user = userEvent.setup();
    renderWithProviders(<AuditTrail />);
    await user.click(await screen.findByRole('button', { name: /^export$/i }));
    expect(await screen.findByText(/matching your current search and filters/i)).toBeInTheDocument();
  });
});
