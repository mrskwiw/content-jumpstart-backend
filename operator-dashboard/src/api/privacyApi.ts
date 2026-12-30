/**
 * Privacy API Client - GDPR/CCPA Compliance
 */
import apiClient from './client';
import type { Client, Project, ResearchResult } from '@/types/domain';

export interface DeleteClientResponse {
  status: string;
  client_id: string;
  deleted_at: string;
  cascade: boolean;
  deleted_counts: {
    client: number;
    projects: number;
    posts: number;
    research_results: number;
  };
  recovery_period_days: number;
  message: string;
}

export interface AnonymizeClientResponse {
  status: string;
  client_id: string;
  anonymized_at: string;
}

export interface ExportClientDataResponse {
  export_metadata: {
    client_id: string;
    exported_at: string;
    format: string;
  };
  client: Client;
  projects: Project[];
  research_results: ResearchResult[];
}

/**
 * Soft delete a client (GDPR Article 17 / CCPA Section 1798.105)
 */
export async function deleteClient(
  clientId: string,
  cascade: boolean = true
): Promise<DeleteClientResponse> {
  const response = await apiClient.delete(`/api/privacy/clients/${clientId}?cascade=${cascade}`);
  return response.data;
}

/**
 * Anonymize client PII while preserving analytics
 */
export async function anonymizeClient(
  clientId: string
): Promise<AnonymizeClientResponse> {
  const response = await apiClient.post(`/api/privacy/clients/${clientId}/anonymize`);
  return response.data;
}

/**
 * Export all client data (GDPR Article 15 / CCPA Right to Know)
 */
export async function exportClientData(
  clientId: string
): Promise<ExportClientDataResponse> {
  const response = await apiClient.get(`/api/privacy/clients/${clientId}/export`);
  return response.data;
}

/**
 * Restore a soft-deleted client (within 90-day recovery period)
 */
export async function restoreClient(
  clientId: string
): Promise<{ status: string; client_id: string }> {
  const response = await apiClient.post(`/api/privacy/clients/${clientId}/restore`);
  return response.data;
}

/**
 * Export the entire instance database as a single JSON bundle (superuser only).
 * GDPR/CCPA data portability — intended for a customer migrating elsewhere.
 */
export async function exportInstanceData(): Promise<unknown> {
  const response = await apiClient.get('/api/privacy/instance/export');
  return response.data;
}

/**
 * Export the signed-in user's own data (GDPR Article 15 / CCPA Right to Know):
 * their account record plus the content tree they created. Any authenticated user.
 */
export async function exportMyData(): Promise<unknown> {
  const response = await apiClient.get('/api/privacy/account/export');
  return response.data;
}

/**
 * Delete (deactivate) the signed-in user's own account and revoke all of its
 * sessions (GDPR Article 17 / CCPA Right to Deletion). The server refuses with a
 * 400 and a readable `detail` when this is the last active administrator, and
 * with a 401 when `password` is wrong (re-authentication, BUGS #296).
 *
 * @param password - The signed-in user's current password.
 */
export async function deleteMyAccount(password: string): Promise<void> {
  await apiClient.delete('/api/privacy/account', { data: { password } });
}

/** Export bookkeeping the wipe checks ("export first"). */
export interface WorkspaceExportStatus {
  last_export_at: string | null;
  max_age_hours: number;
  fresh: boolean;
}

/**
 * A client-exit export that has fully arrived. `exportId` is the X-Export-Id
 * header — the wipe needs it back as proof of receipt; null when the server
 * didn't count the export (e.g. a partial data export).
 */
export interface ReceivedExport<T> {
  body: T;
  exportId: string | null;
  /** Files archive only: files actually in the zip (X-Files-Included). */
  included?: number;
  /** Files archive only: referenced files already gone from storage (X-Files-Missing). */
  missing?: number;
}

function countHeader(headers: unknown, name: string): number | undefined {
  const raw = (headers as Record<string, unknown> | undefined)?.[name];
  const n = typeof raw === 'string' ? Number.parseInt(raw, 10) : NaN;
  return Number.isFinite(n) ? n : undefined;
}

function exportIdOf(headers: unknown): string | null {
  const value = (headers as Record<string, unknown> | undefined)?.['x-export-id'];
  return typeof value === 'string' && value ? value : null;
}

/** Full-instance data export for a client exit, with its export id. */
export async function exportInstanceForExit(): Promise<ReceivedExport<unknown>> {
  const response = await apiClient.get('/api/privacy/instance/export');
  return { body: response.data, exportId: exportIdOf(response.headers) };
}

/**
 * Zip of every media object and deliverable file (superuser only). The data
 * export only references these, and the wipe deletes them.
 */
export async function exportInstanceFiles(): Promise<ReceivedExport<Blob>> {
  const response = await apiClient.get('/api/privacy/instance/files', { responseType: 'blob' });
  return {
    body: response.data as Blob,
    exportId: exportIdOf(response.headers),
    included: countHeader(response.headers, 'x-files-included'),
    missing: countHeader(response.headers, 'x-files-missing'),
  };
}

/** GET /api/privacy/instance/close: what closing the workspace would erase. */
export interface WorkspaceWipePlan {
  dry_run: true;
  tables: Record<string, number>;
  missing_tables: string[];
  retained: Record<string, string>;
  files: {
    storage_objects: number;
    local_files: number;
    /** Durable copies of document deliverables (BUGS #344); absent from older backends. */
    deliverable_objects?: number;
  };
  export: {
    data: WorkspaceExportStatus;
    files: WorkspaceExportStatus;
    /** True when the workspace has files, so a files export is needed too. */
    files_required: boolean;
  };
  /** Already erased. */
  closed: boolean;
  /** Closed and waiting out its recovery window. */
  closing: boolean;
  /** Days between closing and automatic erasure (the account rule: 30). */
  recovery_days: number;
  confirm_phrase: string;
}

/** Outcome of closing the workspace: locked now, erased after `erase_after`. */
export interface WorkspaceCloseResult {
  dry_run: false;
  closing: true;
  erase_after: string;
  recovery_days: number;
  accounts_deactivated: number;
}

export interface WorkspaceCloseRequest {
  confirm: string;
  /** X-Export-Id of the data export. */
  export_id?: string;
  /** X-Export-Id of the files export (needed when the workspace has files). */
  files_export_id?: string;
  skip_export_check?: boolean;
  override_reason?: string;
}

/** What closing the workspace would erase (superuser only; changes nothing). */
export async function getWorkspaceClosePlan(): Promise<WorkspaceWipePlan> {
  const response = await apiClient.get('/api/privacy/instance/close');
  return response.data;
}

/**
 * Close the workspace for a client exit (superuser only). The same 30-day rule
 * as a deleted account: every account is deactivated and signed out now,
 * support can restore it within the window, and it is erased automatically
 * after. Needs the typed phrase and the export ids of a recent data export
 * (and files export, when there are files). Refusals are 409 with a `detail`.
 */
export async function closeWorkspace(body: WorkspaceCloseRequest): Promise<WorkspaceCloseResult> {
  const response = await apiClient.post('/api/privacy/instance/close', body);
  return response.data;
}

/**
 * Trigger a browser download of an arbitrary JSON payload.
 */
export function downloadJson(data: unknown, filename: string) {
  const blob = new Blob([JSON.stringify(data, null, 2)], {
    type: 'application/json',
  });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename.endsWith('.json') ? filename : `${filename}.json`;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  URL.revokeObjectURL(url);
}

/**
 * Download exported client data as JSON file
 */
export function downloadClientData(data: ExportClientDataResponse, clientName: string) {
  downloadJson(data, `${clientName}_data_export`);
}

/** Trigger a browser download of a Blob (e.g. the files export zip). */
export function downloadBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  URL.revokeObjectURL(url);
}
