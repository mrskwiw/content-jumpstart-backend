import apiClient from './client';

export interface AuditUser {
  id: string;
  name: string;
  email: string;
  role: string;
}

export interface AuditEntry {
  id: string;
  timestamp: string;
  user: AuditUser;
  action: string;
  actionType: 'create' | 'read' | 'update' | 'delete' | 'export' | 'system' | 'security';
  resource: string;
  resourceType:
    | 'project' | 'deliverable' | 'user' | 'settings' | 'template' | 'client' | 'post' | 'brief'
    | 'team' | 'team_invite' | 'data' | 'token' | 'payment' | 'research';
  details: string;
  ipAddress: string;
  status: 'success' | 'failed' | 'warning';
  metadata?: Record<string, unknown>;
}

export interface ComplianceStats {
  totalEvents: number;
  todayEvents: number;
  failedActions: number;
  securityEvents: number;
  avgEventsPerDay: number;
  retentionDays: number;
}

export interface AuditFilters {
  skip?: number;
  limit?: number;
  action_type?: string;
  resource_type?: string;
  status?: string;
  date_from?: string;
  date_to?: string;
  /** Case-insensitive text match, as the page's search box (export only). */
  search?: string;
  /** Only entries by this acting user (export only). */
  user_id?: string;
}

export const auditApi = {
  async list(filters?: AuditFilters): Promise<AuditEntry[]> {
    const { data } = await apiClient.get<AuditEntry[]>('/api/audit/', { params: filters });
    return data;
  },

  /**
   * Compliance stats.
   *
   * @param tzOffsetMinutes - Minutes the caller's clock is ahead of UTC, so "today" is the
   *   caller's local day rather than the UTC day.
   */
  async stats(tzOffsetMinutes = 0): Promise<ComplianceStats> {
    const { data } = await apiClient.get<ComplianceStats>('/api/audit/stats', {
      params: { tz_offset_minutes: tzOffsetMinutes },
    });
    return data;
  },

  /**
   * Download the filtered audit log. Goes through the authenticated API client: a plain
   * `<a href>` navigation carries no Bearer token and was answered 401 (Bug #314).
   *
   * @param format - `csv` or `json`
   * @param filters - The same filters the list uses
   * @returns The file as a Blob, ready to save
   */
  async download(format: 'csv' | 'json', filters?: AuditFilters): Promise<Blob> {
    const params: Record<string, string> = {};
    if (filters?.action_type && filters.action_type !== 'all') params.action_type = filters.action_type;
    if (filters?.resource_type && filters.resource_type !== 'all') params.resource_type = filters.resource_type;
    if (filters?.status && filters.status !== 'all') params.status = filters.status;
    if (filters?.date_from) params.date_from = filters.date_from;
    if (filters?.date_to) params.date_to = filters.date_to;
    if (filters?.search?.trim()) params.search = filters.search.trim();
    if (filters?.user_id && filters.user_id !== 'all') params.user_id = filters.user_id;
    const { data } = await apiClient.get<Blob>(`/api/audit/export.${format}`, {
      params,
      responseType: 'blob',
    });
    return data;
  },
};
