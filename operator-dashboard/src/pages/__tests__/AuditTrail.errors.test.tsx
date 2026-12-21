/**
 * Final review F2: a failed stats or list load is shown as an error, not as an endless
 * spinner or "0 events".
 */
import { describe, it, expect, jest, beforeEach } from '@jest/globals';
import { screen, fireEvent } from '@testing-library/react';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import AuditTrail from '../AuditTrail';
import { auditApi } from '@/api/audit';

jest.mock('@/api/audit', () => ({
  auditApi: { list: jest.fn(), stats: jest.fn(), download: jest.fn() },
}));

const api = auditApi as jest.Mocked<typeof auditApi>;
const STATS = {
  totalEvents: 8456,
  todayEvents: 127,
  failedActions: 23,
  securityEvents: 8,
  avgEventsPerDay: 142,
  retentionDays: 90,
};

describe('AuditTrail failed loads', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    api.list.mockResolvedValue([]);
    api.stats.mockResolvedValue(STATS as never);
  });

  it('shows the stats error with a retry instead of spinning forever', async () => {
    api.stats.mockRejectedValue({ response: { status: 500, data: { detail: 'down' } } });
    renderWithProviders(<AuditTrail />);
    expect(await screen.findByText(/couldn't load audit statistics/i)).toBeInTheDocument();
    expect(screen.queryByText(/loading audit trail/i)).not.toBeInTheDocument();

    api.stats.mockResolvedValue(STATS as never);
    fireEvent.click(screen.getByRole('button', { name: /retry/i }));
    expect(await screen.findByText('8,456')).toBeInTheDocument();
  });

  it('shows the list error instead of "0 events" / "No events found"', async () => {
    api.list.mockRejectedValue({ response: { status: 500, data: { detail: 'down' } } });
    renderWithProviders(<AuditTrail />);
    expect(await screen.findByText(/couldn't load audit events/i)).toBeInTheDocument();
    expect(screen.queryByText(/no events found/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/^events$/)).not.toBeInTheDocument();
  });
});
