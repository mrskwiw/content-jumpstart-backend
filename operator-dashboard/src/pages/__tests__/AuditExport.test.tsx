/**
 * Audit Trail export goes through the authenticated API (Bug #314): the old plain
 * <a href> sent no Bearer token and was answered 401.
 */
import { describe, it, expect, jest, beforeEach } from '@jest/globals';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import AuditTrail from '../AuditTrail';
import { auditApi } from '@/api/audit';
import * as privacyApi from '@/api/privacyApi';

jest.mock('@/api/audit', () => ({
  auditApi: {
    list: jest.fn(),
    stats: jest.fn(),
    download: jest.fn(),
  },
}));
jest.mock('@/api/privacyApi', () => ({ downloadBlob: jest.fn() }));

const audit = auditApi as jest.Mocked<typeof auditApi>;
const priv = privacyApi as jest.Mocked<typeof privacyApi>;

describe('Audit Trail export', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    audit.list.mockResolvedValue([]);
    audit.stats.mockResolvedValue({
      totalEvents: 1, todayEvents: 1, failedActions: 0, securityEvents: 0, avgEventsPerDay: 0, retentionDays: 90,
    });
  });

  async function openExport() {
    const user = userEvent.setup();
    renderWithProviders(<AuditTrail />);
    await user.click(await screen.findByRole('button', { name: /export/i }));
    return user;
  }

  it('fetches the CSV with auth and saves it as a file', async () => {
    const blob = new Blob(['id,timestamp']);
    audit.download.mockResolvedValue(blob);
    const user = await openExport();
    await user.click(await screen.findByRole('button', { name: /csv format/i }));
    await waitFor(() => expect(priv.downloadBlob).toHaveBeenCalledWith(blob, 'audit_log.csv'));
    expect(audit.download.mock.calls[0][0]).toBe('csv');
  });

  it('shows the error in the dialog when the export fails', async () => {
    audit.download.mockRejectedValue({ response: { status: 401, data: { detail: 'Not authenticated' } } });
    const user = await openExport();
    await user.click(await screen.findByRole('button', { name: /json format/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Not authenticated');
    expect(priv.downloadBlob).not.toHaveBeenCalled();
  });
});
