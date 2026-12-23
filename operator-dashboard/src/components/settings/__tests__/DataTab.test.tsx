/**
 * Settings → Data (administrators only): download the whole database, then
 * close the workspace. Only downloads that fully arrived (an export id came
 * back) unlock the close.
 */
import { describe, it, expect, beforeEach, jest } from '@jest/globals';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithRouter } from '@/__tests__/setup/test-utils';
import { DataTab } from '../DataTab';
import * as privacyApi from '@/api/privacyApi';

const logout = jest.fn<() => Promise<void>>();
jest.mock('@/contexts/AuthContext', () => ({
  useAuth: () => ({ user: { isSuperuser: true }, logout }),
}));

jest.mock('@/api/privacyApi', () => ({
  getWorkspaceClosePlan: jest.fn(),
  exportInstanceForExit: jest.fn(),
  exportInstanceFiles: jest.fn(),
  closeWorkspace: jest.fn(),
  downloadJson: jest.fn(),
  downloadBlob: jest.fn(),
}));

const api = privacyApi as jest.Mocked<typeof privacyApi>;
const PHRASE = 'DELETE ALL WORKSPACE DATA';
const status: privacyApi.WorkspaceExportStatus = { last_export_at: null, max_age_hours: 24, fresh: false };

function plan(files = 6): privacyApi.WorkspaceWipePlan {
  return {
    dry_run: true,
    tables: { users: 3, posts: 40 },
    missing_tables: [],
    retained: {},
    files: { storage_objects: files, local_files: 0 },
    export: { data: status, files: status, files_required: files > 0 },
    closed: false,
    closing: false,
    recovery_days: 30,
    confirm_phrase: PHRASE,
  };
}

describe('DataTab', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    logout.mockResolvedValue(undefined);
    api.getWorkspaceClosePlan.mockResolvedValue(plan());
    api.exportInstanceForExit.mockResolvedValue({ body: { tables: {} }, exportId: 'data-id' });
    api.exportInstanceFiles.mockResolvedValue({ body: new Blob(['zip']), exportId: 'files-id' });
    api.closeWorkspace.mockResolvedValue({
      dry_run: false,
      closing: true,
      erase_after: '2027-01-16T12:00:00+00:00',
      recovery_days: 30,
      accounts_deactivated: 3,
    });
  });

  const openClose = async () => {
    await userEvent.click(await screen.findByRole('button', { name: /close workspace \(client exit\)/i }));
  };

  it('downloads the whole database: data as JSON and the files as a zip', async () => {
    renderWithRouter(<DataTab />);
    await userEvent.click(await screen.findByRole('button', { name: /download data/i }));
    await waitFor(() => expect(api.downloadJson).toHaveBeenCalledTimes(1));
    expect(screen.getByRole('button', { name: /data downloaded/i })).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: /download files \(6 referenced, zip\)/i }));
    await waitFor(() => expect(api.downloadBlob).toHaveBeenCalledTimes(1));
    expect(screen.getByRole('button', { name: /files downloaded/i })).toBeInTheDocument();
  });

  it('hides the files download when there are no files', async () => {
    api.getWorkspaceClosePlan.mockResolvedValue(plan(0));
    renderWithRouter(<DataTab />);
    expect(await screen.findByText(/no media or export files/i)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /download files/i })).not.toBeInTheDocument();
  });

  it('explains the 30-day rule', async () => {
    renderWithRouter(<DataTab />);
    expect(await screen.findByText(/for 30 days support can restore it/i)).toBeInTheDocument();
    expect(screen.getByText(/erased automatically/i)).toBeInTheDocument();
  });

  it('a download without an export id is incomplete and does not unlock the close', async () => {
    api.exportInstanceForExit.mockResolvedValue({ body: {}, exportId: null });
    api.getWorkspaceClosePlan.mockResolvedValue(plan(0));
    renderWithRouter(<DataTab />);
    await userEvent.click(await screen.findByRole('button', { name: /download data/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/incomplete/i);

    await openClose();
    await userEvent.type(screen.getByLabelText(/type .* to confirm/i), PHRASE);
    expect(screen.getByRole('button', { name: /^close workspace$/i })).toBeDisabled();
  });

  it('a failed files download shows the reason', async () => {
    api.exportInstanceFiles.mockRejectedValue({
      response: { data: { detail: 'Could not read the media files: boom' } },
    });
    renderWithRouter(<DataTab />);
    await userEvent.click(await screen.findByRole('button', { name: /download files/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/could not read the media files/i);
  });

  it('closes with the ids of both downloads, then signs out', async () => {
    renderWithRouter(<DataTab />);
    await userEvent.click(await screen.findByRole('button', { name: /download data/i }));
    await userEvent.click(await screen.findByRole('button', { name: /download files/i }));
    await screen.findByRole('button', { name: /files downloaded/i });
    await openClose();
    await userEvent.type(screen.getByLabelText(/type .* to confirm/i), PHRASE);
    await userEvent.click(screen.getByRole('button', { name: /^close workspace$/i }));

    await waitFor(() =>
      expect(api.closeWorkspace).toHaveBeenCalledWith({
        confirm: PHRASE,
        export_id: 'data-id',
        files_export_id: 'files-id',
      })
    );
    await waitFor(() => expect(logout).toHaveBeenCalledTimes(1));
  });

  it('signs out even if the server-side logout fails (the session is already revoked)', async () => {
    logout.mockRejectedValue(new Error('401'));
    api.getWorkspaceClosePlan.mockResolvedValue(plan(0));
    renderWithRouter(<DataTab />);
    await userEvent.click(await screen.findByRole('button', { name: /download data/i }));
    await screen.findByRole('button', { name: /data downloaded/i });
    await openClose();
    await userEvent.type(screen.getByLabelText(/type .* to confirm/i), PHRASE);
    await userEvent.click(screen.getByRole('button', { name: /^close workspace$/i }));
    await waitFor(() => expect(logout).toHaveBeenCalledTimes(1));
  });

  it('says how many files the zip really holds versus how many were referenced', async () => {
    api.getWorkspaceClosePlan.mockResolvedValue(plan(7));
    api.exportInstanceFiles.mockResolvedValue({
      body: new Blob(['zip']),
      exportId: 'files-id',
      included: 3,
      missing: 4,
    });
    const user = userEvent.setup();
    renderWithRouter(<DataTab />);
    await user.click(await screen.findByRole('button', { name: /download files \(7 referenced, zip\)/i }));
    expect(await screen.findByText(/the zip contains 3 files/i)).toBeInTheDocument();
    expect(screen.getByText(/4 referenced files were already gone from storage/i)).toBeInTheDocument();
  });
});
