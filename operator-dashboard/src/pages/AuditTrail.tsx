import { vsAverageLabel } from '@/utils/vsAverage';
import { useState, useMemo } from 'react';
import { useQuery } from '@tanstack/react-query';
import { LoadingSpinner } from '@/components/ui/LoadingSpinner';
import { QueryErrorState } from '@/components/ui/QueryErrorState';
import { auditApi } from '@/api/audit';
import { downloadBlob } from '@/api/privacyApi';
import { getApiErrorMessage, getErrorStatus } from '@/utils/apiError';
import type { AuditEntry, ComplianceStats } from '@/api/audit';
import {
  FileText,
  Download,
  Filter,
  Search,
  User,
  Settings,
  FileEdit,
  Trash2,
  CheckCircle,
  XCircle,
  AlertTriangle,
  Info,
  Shield,
  Clock,
  Calendar,
} from 'lucide-react';

// Local alias so the rest of the component doesn't change
type AuditLog = AuditEntry;


// Helper functions
const getActionTypeIcon = (type: string) => {
  switch (type) {
    case 'create':
      return FileEdit;
    case 'read':
      return FileText;
    case 'update':
      return Settings;
    case 'delete':
      return Trash2;
    case 'export':
      return Download;
    case 'system':
      return Info;
    case 'security':
      return Shield;
    default:
      return FileText;
  }
};

const getActionTypeColor = (type: string) => {
  switch (type) {
    case 'create':
      return 'text-emerald-600 dark:text-emerald-400 bg-emerald-100 dark:bg-emerald-900/20';
    case 'read':
      return 'text-primary-600 dark:text-primary-400 bg-primary-100 dark:bg-primary-900/20';
    case 'update':
      return 'text-orange-600 dark:text-orange-400 bg-orange-100 dark:bg-orange-900/20';
    case 'delete':
      return 'text-red-600 dark:text-red-400 bg-red-100 dark:bg-red-900/20';
    case 'export':
      return 'text-purple-600 dark:text-purple-400 bg-purple-100 dark:bg-purple-900/20';
    case 'system':
      return 'text-neutral-600 dark:text-neutral-400 bg-neutral-100 dark:bg-neutral-800';
    case 'security':
      return 'text-amber-600 dark:text-amber-400 bg-amber-100 dark:bg-amber-900/20';
    default:
      return 'text-neutral-600 dark:text-neutral-400 bg-neutral-100 dark:bg-neutral-800';
  }
};

const getStatusIcon = (status: string) => {
  switch (status) {
    case 'success':
      return CheckCircle;
    case 'failed':
      return XCircle;
    case 'warning':
      return AlertTriangle;
    default:
      return Info;
  }
};

const getStatusColor = (status: string) => {
  switch (status) {
    case 'success':
      return 'text-emerald-600 dark:text-emerald-400';
    case 'failed':
      return 'text-red-600 dark:text-red-400';
    case 'warning':
      return 'text-amber-600 dark:text-amber-400';
    default:
      return 'text-neutral-600 dark:text-neutral-400';
  }
};

const formatTimeAgo = (timestamp: string) => {
  const now = new Date();
  const then = new Date(timestamp);
  const diffMs = now.getTime() - then.getTime();
  const diffMins = Math.floor(diffMs / 60000);
  const diffHours = Math.floor(diffMs / 3600000);
  const diffDays = Math.floor(diffMs / 86400000);

  if (diffMins < 1) return 'Just now';
  if (diffMins < 60) return `${diffMins}m ago`;
  if (diffHours < 24) return `${diffHours}h ago`;
  if (diffDays === 1) return 'Yesterday';
  return `${diffDays}d ago`;
};

const formatDateTime = (timestamp: string) => {
  const date = new Date(timestamp);
  return date.toLocaleString('en-US', {
    month: 'short',
    day: 'numeric',
    year: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
    hour12: true,
  });
};

/**
 * Readable form of a snake_case resource type for display (`team_invite` -> `Team invite`).
 *
 * @param type - Raw resource type from the audit API
 */
const humanizeResourceType = (type: string): string => {
  const spaced = type.replace(/_/g, ' ').trim();
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
};

/** Rolling-window length in days for the date-range filter values. */
const RANGE_DAYS: Record<string, number> = { week: 7, month: 30, quarter: 90 };

/**
 * Oldest allowed instant for a date-range filter value, or `undefined` for all time.
 * "Today" is the start of the user's local calendar day, matching the Today stat card.
 */
const dateRangeCutoff = (range: string): Date | undefined => {
  if (range === 'today') {
    const midnight = new Date();
    midnight.setHours(0, 0, 0, 0);
    return midnight;
  }
  const n = RANGE_DAYS[range];
  return n ? new Date(Date.now() - n * 24 * 60 * 60 * 1000) : undefined;
};

/** Minutes the browser's clock is ahead of UTC (UTC-6 is -360). */
const localUtcOffsetMinutes = (): number => -new Date().getTimezoneOffset();

export default function AuditTrail() {
  const [searchQuery, setSearchQuery] = useState('');
  const [selectedActionType, setSelectedActionType] = useState<string>('all');
  const [selectedResourceType, setSelectedResourceType] = useState<string>('all');
  const [selectedStatus, setSelectedStatus] = useState<string>('all');
  const [selectedUser, setSelectedUser] = useState<string>('all');
  const [dateRange, setDateRange] = useState<string>('all');
  const [showExportModal, setShowExportModal] = useState(false);
  const [exportError, setExportError] = useState<string | null>(null);
  const [selectedLog, setSelectedLog] = useState<AuditLog | null>(null);

  // Fetch audit logs from real API
  const logsQuery = useQuery<AuditLog[]>({
    queryKey: ['audit-logs'],
    queryFn: () => auditApi.list({ limit: 500 }),
  });
  const auditLogs = useMemo(() => logsQuery.data ?? [], [logsQuery.data]);

  // Fetch compliance stats from real API
  const statsQuery = useQuery<ComplianceStats>({
    queryKey: ['compliance-stats', localUtcOffsetMinutes()],
    queryFn: () => auditApi.stats(localUtcOffsetMinutes()),
  });
  const complianceStats = statsQuery.data;

  // Filter logs
  const filteredLogs = useMemo(() => {
    let filtered = [...auditLogs];

    // Search filter
    if (searchQuery) {
      const query = searchQuery.toLowerCase();
      filtered = filtered.filter(
        log =>
          log.action.toLowerCase().includes(query) ||
          log.resource.toLowerCase().includes(query) ||
          log.details.toLowerCase().includes(query) ||
          log.user.name.toLowerCase().includes(query) ||
          log.user.email.toLowerCase().includes(query)
      );
    }

    // Action type filter
    if (selectedActionType !== 'all') {
      filtered = filtered.filter(log => log.actionType === selectedActionType);
    }

    // Resource type filter
    if (selectedResourceType !== 'all') {
      filtered = filtered.filter(log => log.resourceType === selectedResourceType);
    }

    // Status filter
    if (selectedStatus !== 'all') {
      filtered = filtered.filter(log => log.status === selectedStatus);
    }

    // User filter
    if (selectedUser !== 'all') {
      filtered = filtered.filter(log => log.user.id === selectedUser);
    }

    // Date range filter
    const cutoff = dateRangeCutoff(dateRange);
    if (cutoff) {
      filtered = filtered.filter(log => new Date(log.timestamp) >= cutoff);
    }

    return filtered;
  }, [auditLogs, searchQuery, selectedActionType, selectedResourceType, selectedStatus, selectedUser, dateRange]);

  // Get unique users
  const uniqueUsers = useMemo(() => {
    const users = new Map();
    auditLogs.forEach(log => {
      if (!users.has(log.user.id)) {
        users.set(log.user.id, log.user);
      }
    });
    return Array.from(users.values());
  }, [auditLogs]);

  /**
   * Fetch the export with the user's token and save it (Bug #314). Failures are shown in
   * the dialog instead of being swallowed.
   */
  const handleExport = async (format: 'csv' | 'json') => {
    const filters = {
      action_type: selectedActionType !== 'all' ? selectedActionType : undefined,
      resource_type: selectedResourceType !== 'all' ? selectedResourceType : undefined,
      status: selectedStatus !== 'all' ? selectedStatus : undefined,
      date_from: dateRangeCutoff(dateRange)?.toISOString(),
      search: searchQuery,
      user_id: selectedUser !== 'all' ? selectedUser : undefined,
    };
    setExportError(null);
    try {
      const blob = await auditApi.download(format, filters);
      downloadBlob(blob, `audit_log.${format}`);
      setShowExportModal(false);
    } catch (err) {
      // Only an HTTP answer gets a status-based message; anything else (network, a thrown
      // Error) must never put its raw text in front of the user.
      const fallback = 'The export failed. Please try again.';
      setExportError(getErrorStatus(err) !== undefined ? getApiErrorMessage(err, fallback) : fallback);
    }
  };

  // A failed stats load renders the page with an error in place of the cards (final
  // review F2); only a load still in flight shows the spinner.
  if (!complianceStats && !statsQuery.isError) {
    return (
      <LoadingSpinner message="Loading audit trail..." />
    );
  }

  return (
    <div className="space-y-6">
      {/* Header */}
      <div>
        <h1 className="text-2xl font-bold text-neutral-900 dark:text-neutral-100">Audit Trail</h1>
        <p className="text-sm text-neutral-600 dark:text-neutral-400 mt-1">Compliance logging and activity monitoring</p>
      </div>

      {/* Stats Cards */}
      {complianceStats ? (
        <div className="grid grid-cols-1 gap-6 sm:grid-cols-2 lg:grid-cols-6">
          <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6">
            <div className="flex items-center justify-between">
              <p className="text-sm font-medium text-neutral-600 dark:text-neutral-400">Total Events</p>
              <FileText className="h-5 w-5 text-neutral-400 dark:text-neutral-500" />
            </div>
            <p className="mt-2 text-3xl font-bold text-neutral-900 dark:text-neutral-100">{complianceStats.totalEvents.toLocaleString()}</p>
            <p className="mt-1 text-xs text-neutral-500 dark:text-neutral-400">All time</p>
          </div>

          <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6">
            <div className="flex items-center justify-between">
              <p className="text-sm font-medium text-neutral-600 dark:text-neutral-400">Today</p>
              <Calendar className="h-5 w-5 text-primary-400 dark:text-primary-500" />
            </div>
            <p className="mt-2 text-3xl font-bold text-primary-600 dark:text-primary-400">{complianceStats.todayEvents}</p>
            <p className="mt-1 text-xs text-neutral-500 dark:text-neutral-400">{vsAverageLabel(complianceStats.todayEvents, complianceStats.avgEventsPerDay)}</p>
          </div>

          <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6">
            <div className="flex items-center justify-between">
              <p className="text-sm font-medium text-neutral-600 dark:text-neutral-400">Failed Actions</p>
              <XCircle className="h-5 w-5 text-red-400 dark:text-red-500" />
            </div>
            <p className="mt-2 text-3xl font-bold text-red-600 dark:text-red-400">{complianceStats.failedActions}</p>
            <p className="mt-1 text-xs text-neutral-500 dark:text-neutral-400">Last 30 days</p>
          </div>

          <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6">
            <div className="flex items-center justify-between">
              <p className="text-sm font-medium text-neutral-600 dark:text-neutral-400">Security Events</p>
              <Shield className="h-5 w-5 text-amber-400 dark:text-amber-500" />
            </div>
            <p className="mt-2 text-3xl font-bold text-amber-600 dark:text-amber-400">{complianceStats.securityEvents}</p>
            <p className="mt-1 text-xs text-neutral-500 dark:text-neutral-400">Last 30 days</p>
          </div>

          <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6">
            <div className="flex items-center justify-between">
              <p className="text-sm font-medium text-neutral-600 dark:text-neutral-400">Avg Per Day</p>
              <Clock className="h-5 w-5 text-neutral-400 dark:text-neutral-500" />
            </div>
            <p className="mt-2 text-3xl font-bold text-neutral-900 dark:text-neutral-100">{complianceStats.avgEventsPerDay}</p>
            <p className="mt-1 text-xs text-neutral-500 dark:text-neutral-400">30-day average</p>
          </div>

          <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6">
            <div className="flex items-center justify-between">
              <p className="text-sm font-medium text-neutral-600 dark:text-neutral-400">Retention</p>
              <Info className="h-5 w-5 text-neutral-400 dark:text-neutral-500" />
            </div>
            <p className="mt-2 text-3xl font-bold text-neutral-900 dark:text-neutral-100">{complianceStats.retentionDays}d</p>
            <p className="mt-1 text-xs text-neutral-500 dark:text-neutral-400">Then archived</p>
          </div>
        </div>
      ) : (
        <QueryErrorState
          title="Couldn't load audit statistics"
          error={statsQuery.error}
          onRetry={() => void statsQuery.refetch()}
          retrying={statsQuery.isFetching}
        />
      )}

      {/* Filters and Search */}
      <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6">
        <div className="space-y-4">
          {/* Search */}
          <div>
            <div className="relative">
              <Search className="absolute left-3 top-1/2 h-5 w-5 -translate-y-1/2 text-neutral-400 dark:text-neutral-500" />
              <input
                type="text"
                aria-label="Search audit log"
                placeholder="Search by action, resource, user, or details..."
                value={searchQuery}
                onChange={e => setSearchQuery(e.target.value)}
                className="w-full rounded-lg border border-neutral-300 dark:border-neutral-600 bg-white dark:bg-neutral-900 text-neutral-900 dark:text-neutral-100 py-2 pl-10 pr-4 text-sm placeholder-neutral-400 dark:placeholder-neutral-500 focus:border-primary-500 dark:focus:border-primary-400 focus:outline-none focus:ring-1 focus:ring-primary-500 dark:focus:ring-primary-400"
              />
            </div>
          </div>

          {/* Filter Row */}
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-5">
            <div>
              <label htmlFor="audit-action-type" className="mb-1.5 block text-xs font-medium text-neutral-700 dark:text-neutral-300">Action Type</label>
              <select
                id="audit-action-type"
                value={selectedActionType}
                onChange={e => setSelectedActionType(e.target.value)}
                className="w-full rounded-lg border border-neutral-300 dark:border-neutral-600 bg-white dark:bg-neutral-900 text-neutral-900 dark:text-neutral-100 px-3 py-2 text-sm focus:border-primary-500 dark:focus:border-primary-400 focus:outline-none focus:ring-1 focus:ring-primary-500 dark:focus:ring-primary-400"
              >
                <option value="all">All Actions</option>
                <option value="create">Create</option>
                <option value="read">Read</option>
                <option value="update">Update</option>
                <option value="delete">Delete</option>
                <option value="export">Export</option>
                <option value="system">System</option>
                <option value="security">Security</option>
              </select>
            </div>

            <div>
              <label htmlFor="audit-resource-type" className="mb-1.5 block text-xs font-medium text-neutral-700 dark:text-neutral-300">Resource Type</label>
              <select
                id="audit-resource-type"
                value={selectedResourceType}
                onChange={e => setSelectedResourceType(e.target.value)}
                className="w-full rounded-lg border border-neutral-300 dark:border-neutral-600 bg-white dark:bg-neutral-900 text-neutral-900 dark:text-neutral-100 px-3 py-2 text-sm focus:border-primary-500 dark:focus:border-primary-400 focus:outline-none focus:ring-1 focus:ring-primary-500 dark:focus:ring-primary-400"
              >
                <option value="all">All Resources</option>
                <option value="project">Projects</option>
                <option value="deliverable">Deliverables</option>
                <option value="user">Users</option>
                <option value="settings">Settings</option>
                <option value="template">Templates</option>
                <option value="team">Teams</option>
                <option value="team_invite">Team invites</option>
                <option value="data">Data exports</option>
                <option value="client">Clients</option>
              </select>
            </div>

            <div>
              <label htmlFor="audit-status" className="mb-1.5 block text-xs font-medium text-neutral-700 dark:text-neutral-300">Status</label>
              <select
                id="audit-status"
                value={selectedStatus}
                onChange={e => setSelectedStatus(e.target.value)}
                className="w-full rounded-lg border border-neutral-300 dark:border-neutral-600 bg-white dark:bg-neutral-900 text-neutral-900 dark:text-neutral-100 px-3 py-2 text-sm focus:border-primary-500 dark:focus:border-primary-400 focus:outline-none focus:ring-1 focus:ring-primary-500 dark:focus:ring-primary-400"
              >
                <option value="all">All Statuses</option>
                <option value="success">Success</option>
                <option value="failed">Failed</option>
                <option value="warning">Warning</option>
              </select>
            </div>

            <div>
              <label htmlFor="audit-user" className="mb-1.5 block text-xs font-medium text-neutral-700 dark:text-neutral-300">User</label>
              <select
                id="audit-user"
                value={selectedUser}
                onChange={e => setSelectedUser(e.target.value)}
                className="w-full rounded-lg border border-neutral-300 dark:border-neutral-600 bg-white dark:bg-neutral-900 text-neutral-900 dark:text-neutral-100 px-3 py-2 text-sm focus:border-primary-500 dark:focus:border-primary-400 focus:outline-none focus:ring-1 focus:ring-primary-500 dark:focus:ring-primary-400"
              >
                <option value="all">All Users</option>
                {uniqueUsers.map(user => (
                  <option key={user.id} value={user.id}>
                    {user.name}
                  </option>
                ))}
              </select>
            </div>

            <div>
              <label htmlFor="audit-date-range" className="mb-1.5 block text-xs font-medium text-neutral-700 dark:text-neutral-300">Date Range</label>
              <select
                id="audit-date-range"
                value={dateRange}
                onChange={e => setDateRange(e.target.value)}
                className="w-full rounded-lg border border-neutral-300 dark:border-neutral-600 bg-white dark:bg-neutral-900 text-neutral-900 dark:text-neutral-100 px-3 py-2 text-sm focus:border-primary-500 dark:focus:border-primary-400 focus:outline-none focus:ring-1 focus:ring-primary-500 dark:focus:ring-primary-400"
              >
                <option value="all">All Time</option>
                <option value="today">Today</option>
                <option value="week">Last 7 Days</option>
                <option value="month">Last 30 Days</option>
                <option value="quarter">Last 90 Days</option>
              </select>
            </div>
          </div>

          {/* Actions */}
          <div className="flex items-center justify-between border-t border-neutral-200 dark:border-neutral-700 pt-4">
            {logsQuery.isError ? (
              <span />
            ) : (
              <p className="text-sm text-neutral-600 dark:text-neutral-400">
                Showing <span className="font-semibold text-neutral-900 dark:text-neutral-100">{filteredLogs.length}</span> of{' '}
                <span className="font-semibold text-neutral-900 dark:text-neutral-100">{auditLogs.length}</span> events
              </p>
            )}
            <button
              onClick={() => {
                setExportError(null);
                setShowExportModal(true);
              }}
              className="flex items-center gap-2 rounded-lg border border-neutral-300 dark:border-neutral-600 bg-white dark:bg-neutral-900 px-4 py-2 text-sm font-medium text-neutral-700 dark:text-neutral-300 hover:bg-neutral-50 dark:hover:bg-neutral-800"
            >
              <Download className="h-4 w-4" />
              Export
            </button>
          </div>
        </div>
      </div>

      {logsQuery.isError && (
        <QueryErrorState
          title="Couldn't load audit events"
          error={logsQuery.error}
          onRetry={() => void logsQuery.refetch()}
          retrying={logsQuery.isFetching}
        />
      )}

      {/* Audit Logs Table */}
      {!logsQuery.isError && (
        <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900">
          <div className="overflow-x-auto">
            <table className="w-full">
              <thead>
                <tr className="border-b border-neutral-200 dark:border-neutral-700 bg-neutral-50 dark:bg-neutral-800">
                  <th className="px-6 py-3 text-left text-xs font-medium uppercase tracking-wider text-neutral-700 dark:text-neutral-300">
                    Timestamp
                  </th>
                  <th className="px-6 py-3 text-left text-xs font-medium uppercase tracking-wider text-neutral-700 dark:text-neutral-300">
                    User
                  </th>
                  <th className="px-6 py-3 text-left text-xs font-medium uppercase tracking-wider text-neutral-700 dark:text-neutral-300">
                    Action
                  </th>
                  <th className="px-6 py-3 text-left text-xs font-medium uppercase tracking-wider text-neutral-700 dark:text-neutral-300">
                    Resource
                  </th>
                  <th className="px-6 py-3 text-left text-xs font-medium uppercase tracking-wider text-neutral-700 dark:text-neutral-300">
                    IP Address
                  </th>
                  <th className="px-6 py-3 text-left text-xs font-medium uppercase tracking-wider text-neutral-700 dark:text-neutral-300">
                    Status
                  </th>
                  <th className="px-6 py-3 text-left text-xs font-medium uppercase tracking-wider text-neutral-700 dark:text-neutral-300">
                    Details
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-neutral-200 dark:divide-neutral-700 bg-white dark:bg-neutral-900">
                {filteredLogs.length === 0 ? (
                  <tr>
                    <td colSpan={7} className="px-6 py-12 text-center">
                      <Filter className="mx-auto h-12 w-12 text-neutral-400 dark:text-neutral-600" />
                      <h3 className="mt-4 text-sm font-medium text-neutral-900 dark:text-neutral-100">No events found</h3>
                      <p className="mt-1 text-sm text-neutral-600 dark:text-neutral-400">Try adjusting your filters</p>
                    </td>
                  </tr>
                ) : (
                  filteredLogs.map(log => {
                    const ActionIcon = getActionTypeIcon(log.actionType);
                    const StatusIcon = getStatusIcon(log.status);

                    return (
                      <tr
                        key={log.id}
                        onClick={() => setSelectedLog(log)}
                        className="cursor-pointer hover:bg-neutral-50 dark:hover:bg-neutral-800"
                      >
                        <td className="whitespace-nowrap px-6 py-4">
                          <div>
                            <p className="text-sm font-medium text-neutral-900 dark:text-neutral-100">{formatTimeAgo(log.timestamp)}</p>
                            <p className="text-xs text-neutral-500 dark:text-neutral-400">{formatDateTime(log.timestamp)}</p>
                          </div>
                        </td>
                        <td className="px-6 py-4">
                          <div className="flex items-center gap-3">
                            <div className="flex h-8 w-8 items-center justify-center rounded-full bg-neutral-100 dark:bg-neutral-800">
                              <User className="h-4 w-4 text-neutral-600 dark:text-neutral-400" />
                            </div>
                            <div>
                              <p className="text-sm font-medium text-neutral-900 dark:text-neutral-100">{log.user.name}</p>
                              <p className="text-xs text-neutral-500 dark:text-neutral-400">{log.user.role}</p>
                            </div>
                          </div>
                        </td>
                        <td className="px-6 py-4">
                          <div className="flex items-center gap-2">
                            <div className={`rounded-lg p-2 ${getActionTypeColor(log.actionType)}`}>
                              <ActionIcon className="h-4 w-4" />
                            </div>
                            <span className="text-sm font-medium text-neutral-900 dark:text-neutral-100">{log.action}</span>
                          </div>
                        </td>
                        <td className="px-6 py-4">
                          <div>
                            <p className="text-sm font-medium text-neutral-900 dark:text-neutral-100">{log.resource}</p>
                            <p className="text-xs text-neutral-500 dark:text-neutral-400">{humanizeResourceType(log.resourceType)}</p>
                          </div>
                        </td>
                        <td className="whitespace-nowrap px-6 py-4">
                          <p className="font-mono text-xs text-neutral-600 dark:text-neutral-400">{log.ipAddress}</p>
                        </td>
                        <td className="whitespace-nowrap px-6 py-4">
                          <div className="flex items-center gap-1.5">
                            <StatusIcon className={`h-4 w-4 ${getStatusColor(log.status)}`} />
                            <span className={`text-sm font-medium capitalize ${getStatusColor(log.status)}`}>
                              {log.status}
                            </span>
                          </div>
                        </td>
                        <td className="px-6 py-4">
                          <p className="text-sm text-neutral-600 dark:text-neutral-400 line-clamp-2">{log.details}</p>
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* Export Modal */}
      {showExportModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-neutral-900/40 dark:bg-neutral-950/60">
          <div
            role="dialog"
            aria-modal="true"
            aria-labelledby="audit-export-title"
            className="w-full max-w-md rounded-lg bg-white dark:bg-neutral-900 border border-neutral-200 dark:border-neutral-700 p-6 shadow-xl"
          >
            <h2 id="audit-export-title" className="text-lg font-bold text-neutral-900 dark:text-neutral-100">Export Audit Logs</h2>
            <p className="mt-1 text-sm text-neutral-600 dark:text-neutral-400">
              Export the events matching your current search and filters ({filteredLogs.length} shown) for compliance reporting
            </p>

            {exportError && (
              <p role="alert" className="mt-4 rounded-lg border border-red-200 dark:border-red-800 bg-red-50 dark:bg-red-900/20 p-3 text-sm text-red-700 dark:text-red-300">
                {exportError}
              </p>
            )}

            <div className="mt-6 space-y-3">
              <button
                onClick={() => handleExport('csv')}
                className="flex w-full items-center justify-between rounded-lg border border-neutral-300 dark:border-neutral-600 bg-white dark:bg-neutral-900 p-4 text-left hover:bg-neutral-50 dark:hover:bg-neutral-800"
              >
                <div>
                  <p className="text-sm font-semibold text-neutral-900 dark:text-neutral-100">CSV Format</p>
                  <p className="text-xs text-neutral-600 dark:text-neutral-400">Excel-compatible spreadsheet format</p>
                </div>
                <FileText className="h-5 w-5 text-neutral-400 dark:text-neutral-500" />
              </button>

              <button
                onClick={() => handleExport('json')}
                className="flex w-full items-center justify-between rounded-lg border border-neutral-300 dark:border-neutral-600 bg-white dark:bg-neutral-900 p-4 text-left hover:bg-neutral-50 dark:hover:bg-neutral-800"
              >
                <div>
                  <p className="text-sm font-semibold text-neutral-900 dark:text-neutral-100">JSON Format</p>
                  <p className="text-xs text-neutral-600 dark:text-neutral-400">Machine-readable structured data</p>
                </div>
                <FileText className="h-5 w-5 text-neutral-400 dark:text-neutral-500" />
              </button>
            </div>

            <div className="mt-6 flex justify-end gap-3">
              <button
                onClick={() => setShowExportModal(false)}
                className="rounded-lg border border-neutral-300 dark:border-neutral-600 bg-white dark:bg-neutral-900 px-4 py-2 text-sm font-medium text-neutral-700 dark:text-neutral-300 hover:bg-neutral-50 dark:hover:bg-neutral-800"
              >
                Cancel
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Log Detail Modal */}
      {selectedLog && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-neutral-900/40 dark:bg-neutral-950/60"
          onClick={() => setSelectedLog(null)}
        >
          <div
            className="w-full max-w-2xl rounded-lg bg-white dark:bg-neutral-900 border border-neutral-200 dark:border-neutral-700 p-6 shadow-xl"
            onClick={e => e.stopPropagation()}
          >
            <div className="flex items-start justify-between">
              <div>
                <h2 className="text-lg font-bold text-neutral-900 dark:text-neutral-100">Event Details</h2>
                <p className="text-sm text-neutral-600 dark:text-neutral-400">ID: {selectedLog.id}</p>
              </div>
              <button
                onClick={() => setSelectedLog(null)}
                className="text-neutral-400 dark:text-neutral-500 hover:text-neutral-600 dark:hover:text-neutral-300"
              >
                <XCircle className="h-6 w-6" />
              </button>
            </div>

            <div className="mt-6 space-y-4">
              <div className="grid grid-cols-2 gap-4">
                <div>
                  <p className="text-xs font-medium text-neutral-600 dark:text-neutral-400">Timestamp</p>
                  <p className="mt-1 text-sm text-neutral-900 dark:text-neutral-100">{formatDateTime(selectedLog.timestamp)}</p>
                </div>
                <div>
                  <p className="text-xs font-medium text-neutral-600 dark:text-neutral-400">Time Ago</p>
                  <p className="mt-1 text-sm text-neutral-900 dark:text-neutral-100">{formatTimeAgo(selectedLog.timestamp)}</p>
                </div>
              </div>

              <div className="grid grid-cols-2 gap-4">
                <div>
                  <p className="text-xs font-medium text-neutral-600 dark:text-neutral-400">User</p>
                  <p className="mt-1 text-sm font-semibold text-neutral-900 dark:text-neutral-100">{selectedLog.user.name}</p>
                  <p className="text-xs text-neutral-600 dark:text-neutral-400">{selectedLog.user.email}</p>
                </div>
                <div>
                  <p className="text-xs font-medium text-neutral-600 dark:text-neutral-400">Role</p>
                  <p className="mt-1 text-sm text-neutral-900 dark:text-neutral-100">{selectedLog.user.role}</p>
                </div>
              </div>

              <div>
                <p className="text-xs font-medium text-neutral-600 dark:text-neutral-400">Action</p>
                <p className="mt-1 text-sm font-semibold text-neutral-900 dark:text-neutral-100">{selectedLog.action}</p>
                <p className="text-xs text-neutral-600 dark:text-neutral-400 capitalize">Type: {selectedLog.actionType}</p>
              </div>

              <div>
                <p className="text-xs font-medium text-neutral-600 dark:text-neutral-400">Resource</p>
                <p className="mt-1 text-sm font-semibold text-neutral-900 dark:text-neutral-100">{selectedLog.resource}</p>
                <p className="text-xs text-neutral-600 dark:text-neutral-400">Type: {humanizeResourceType(selectedLog.resourceType)}</p>
              </div>

              <div>
                <p className="text-xs font-medium text-neutral-600 dark:text-neutral-400">Details</p>
                <p className="mt-1 text-sm text-neutral-900 dark:text-neutral-100">{selectedLog.details}</p>
              </div>

              <div className="grid grid-cols-2 gap-4">
                <div>
                  <p className="text-xs font-medium text-neutral-600 dark:text-neutral-400">IP Address</p>
                  <p className="mt-1 font-mono text-sm text-neutral-900 dark:text-neutral-100">{selectedLog.ipAddress}</p>
                </div>
                <div>
                  <p className="text-xs font-medium text-neutral-600 dark:text-neutral-400">Status</p>
                  <div className="mt-1 flex items-center gap-1.5">
                    {(() => {
                      const StatusIcon = getStatusIcon(selectedLog.status);
                      return (
                        <>
                          <StatusIcon className={`h-4 w-4 ${getStatusColor(selectedLog.status)}`} />
                          <span className={`text-sm font-medium capitalize ${getStatusColor(selectedLog.status)}`}>
                            {selectedLog.status}
                          </span>
                        </>
                      );
                    })()}
                  </div>
                </div>
              </div>

              {selectedLog.metadata && Object.keys(selectedLog.metadata).length > 0 && (
                <div>
                  <p className="text-xs font-medium text-neutral-600 dark:text-neutral-400">Additional Metadata</p>
                  <div className="mt-2 rounded-lg bg-neutral-50 dark:bg-neutral-800 p-4">
                    <pre className="text-xs text-neutral-900 dark:text-neutral-100 overflow-x-auto">
                      {JSON.stringify(selectedLog.metadata, null, 2)}
                    </pre>
                  </div>
                </div>
              )}
            </div>

            <div className="mt-6 flex justify-end">
              <button
                onClick={() => setSelectedLog(null)}
                className="rounded-lg bg-primary-600 dark:bg-primary-500 px-4 py-2 text-sm font-medium text-white hover:bg-primary-700 dark:hover:bg-primary-600"
              >
                Close
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
