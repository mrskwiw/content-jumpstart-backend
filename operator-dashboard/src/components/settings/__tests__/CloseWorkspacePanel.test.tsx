/**
 * Client exit: the "Close workspace" panel in Settings → Data. It unlocks only
 * with the export ids of downloads that fully arrived in this browser (Codex
 * review of 079ef4a) and the typed phrase, and closing follows the account
 * rule: locked now, erased after the recovery window.
 */
import { describe, it, expect, beforeEach, jest } from '@jest/globals';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithRouter } from '@/__tests__/setup/test-utils';
import { CloseWorkspacePanel } from '../CloseWorkspacePanel';
import * as privacyApi from '@/api/privacyApi';

jest.mock('@/api/privacyApi', () => ({
  closeWorkspace: jest.fn(),
}));

const api = privacyApi as jest.Mocked<typeof privacyApi>;
const PHRASE = 'DELETE ALL WORKSPACE DATA';

const status: privacyApi.WorkspaceExportStatus = { last_export_at: null, max_age_hours: 24, fresh: false };

function plan(over: Partial<privacyApi.WorkspaceWipePlan> = {}, filesRequired = true): privacyApi.WorkspaceWipePlan {
  return {
    dry_run: true,
    tables: { users: 3, clients: 2, posts: 40 },
    missing_tables: [],
    retained: { credit_packages: 'catalog' },
    files: filesRequired ? { storage_objects: 5, local_files: 1 } : { storage_objects: 0, local_files: 0 },
    export: { data: status, files: status, files_required: filesRequired },
    closed: false,
    closing: false,
    recovery_days: 30,
    confirm_phrase: PHRASE,
    ...over,
  };
}

describe('CloseWorkspacePanel', () => {
  const onClosed = jest.fn<() => Promise<void>>();

  beforeEach(() => {
    jest.clearAllMocks();
    onClosed.mockResolvedValue(undefined);
    api.closeWorkspace.mockResolvedValue({
      dry_run: false,
      closing: true,
      erase_after: '2027-01-16T12:00:00+00:00',
      recovery_days: 30,
      accounts_deactivated: 3,
    });
  });

  const open = async (
    p = plan(),
    ids: { data: string | null; files: string | null } = { data: 'data-id', files: 'files-id' }
  ) => {
    renderWithRouter(
      <CloseWorkspacePanel plan={p} dataExportId={ids.data} filesExportId={ids.files} onClosed={onClosed} />
    );
    await userEvent.click(screen.getByRole('button', { name: /close workspace \(client exit\)/i }));
  };
  const typePhrase = (text = PHRASE) => userEvent.type(screen.getByLabelText(/type .* to confirm/i), text);
  const closeButton = () => screen.getByRole('button', { name: /^close workspace$/i });

  it('says what will be erased, and when', async () => {
    await open();
    expect(screen.getByText(/after 30 days this erases 45 records across 3 tables, and 6 files/i)).toBeInTheDocument();
  });

  it('stays locked until the data export has arrived', async () => {
    await open(plan(), { data: null, files: 'files-id' });
    await typePhrase();
    expect(closeButton()).toBeDisabled();
    expect(screen.getByText(/first download the whole database/i)).toBeInTheDocument();
  });

  it('needs the files export too when the workspace has files', async () => {
    await open(plan(), { data: 'data-id', files: null });
    await typePhrase();
    expect(closeButton()).toBeDisabled();
  });

  it('does not need a files export when there are no files', async () => {
    await open(plan({}, false), { data: 'data-id', files: null });
    await typePhrase();
    expect(closeButton()).toBeEnabled();
  });

  it('closes with the exact phrase and both export ids, then signs out', async () => {
    await open();
    await typePhrase(PHRASE.toLowerCase());
    expect(closeButton()).toBeDisabled();
    await userEvent.clear(screen.getByLabelText(/type .* to confirm/i));
    await typePhrase();
    expect(closeButton()).toBeEnabled();

    await userEvent.click(closeButton());

    await waitFor(() =>
      expect(api.closeWorkspace).toHaveBeenCalledWith({
        confirm: PHRASE,
        export_id: 'data-id',
        files_export_id: 'files-id',
      })
    );
    await waitFor(() => expect(onClosed).toHaveBeenCalledTimes(1));
  });

  it('shows the server reason when closing is refused, and stays signed in', async () => {
    api.closeWorkspace.mockRejectedValue({
      response: { data: { detail: 'Download the full-instance data export first' } },
    });
    await open();
    await typePhrase();
    await userEvent.click(closeButton());

    expect(await screen.findByRole('alert')).toHaveTextContent(/data export first/i);
    expect(onClosed).not.toHaveBeenCalled();
  });

  it('cancel folds the panel without closing', async () => {
    await open();
    await userEvent.click(screen.getByRole('button', { name: /^cancel$/i }));
    expect(screen.queryByLabelText(/type .* to confirm/i)).not.toBeInTheDocument();
    expect(api.closeWorkspace).not.toHaveBeenCalled();
  });

  it('shows an already closed workspace as closed', () => {
    renderWithRouter(
      <CloseWorkspacePanel plan={plan({ closing: true })} dataExportId={null} filesExportId={null} onClosed={onClosed} />
    );
    expect(screen.getByText(/already closed/i)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /close workspace/i })).not.toBeInTheDocument();
  });
});
