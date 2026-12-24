"""
Privacy API Router - GDPR/CCPA Compliance Endpoints
"""

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from backend.database import get_db
from backend.schemas.auth import DeleteAccountRequest
from backend.schemas.workspace_wipe import WorkspaceCloseRequest
from backend.services import audit_service, data_privacy_service, workspace_wipe
from backend.middleware.auth_dependency import get_current_user, require_superuser
from backend.models import Client
from backend.utils.auth import verify_password
from backend.utils.logger import logger
from backend.utils.http_rate_limiter import standard_limiter

router = APIRouter(prefix="/api/privacy", tags=["privacy"])


def _require_client_access(client_id: str, db: Session, current_user) -> None:
    """
    Authorize a privacy operation on a client.

    Loads the client (including soft-deleted rows, so restore works) and raises:
      - 404 if it does not exist
      - 403 if the caller is neither a superuser nor the client's owner

    Prevents IDOR: without this any authenticated operator could
    export/delete/anonymize/restore another user's client by id.
    """
    client = db.query(Client).filter(Client.id == client_id).first()
    if not client:
        raise HTTPException(status_code=404, detail=f"Client {client_id} not found")
    if not current_user.is_superuser and client.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Not authorized to access this client")


@router.get("/instance/export")
def export_instance(
    response: Response,
    db: Session = Depends(get_db),
    current_user=Depends(require_superuser),
):
    """
    Export the entire instance database as a single JSON bundle (migration).

    Superuser-only. Secret columns (password hashes, MFA secrets, encrypted
    setting values) are redacted. Intended for a customer migrating elsewhere.

    NOT the same as ``GET /account/export`` below, which is one user's GDPR
    subject-access export. Neither is `export_service.py` (DOCX/PDF deliverables).
    See project/CLAUDE.md → "Export means three unrelated things".

    ⚠ Serialises the whole DB into one response; needs streaming before instances
    get large.
    """
    bundle = data_privacy_service.export_full_instance(db)
    meta = bundle["export_metadata"]
    # The "export first" half of a client exit. Only a complete export counts,
    # and the wipe must present this id, which the client holds only once the
    # response has fully arrived (Codex review of 079ef4a).
    if not meta["partial"]:
        workspace_wipe.record_full_export(
            db, actor_id=str(current_user.id), export_id=meta["export_id"], kind="data"
        )
        response.headers["X-Export-Id"] = meta["export_id"]
    audit_service.record(
        db,
        current_user,
        action="Exported full workspace data",
        action_type="export",
        resource_type="data",
        resource_name="Instance export",
    )
    return bundle


@router.get("/instance/files")
def export_instance_files(
    background: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user=Depends(require_superuser),
):
    """
    Download every media object and deliverable file of the workspace as a zip.

    Superuser-only. The data export (``GET /instance/export``) only references
    these files, and the client-exit wipe deletes them, so a client exit needs
    this too. Includes ``manifest.json``. The ``X-Export-Id`` header is presented
    to the wipe as proof the archive was received. 502 if storage can't be read.
    """
    from backend.services.media.storage import StorageError

    try:
        path, export_id, manifest = workspace_wipe.build_files_archive(db)
    except StorageError:
        logger.exception("Instance files export: storage could not be read")
        raise HTTPException(
            status_code=502, detail="Could not read the media files. Please try again."
        )
    background.add_task(path.unlink, missing_ok=True)
    workspace_wipe.record_full_export(
        db, actor_id=str(current_user.id), export_id=export_id, kind="files"
    )
    audit_service.record(
        db,
        current_user,
        action="Downloaded workspace files",
        action_type="export",
        resource_type="data",
        resource_name="Workspace files archive",
    )
    return FileResponse(
        path,
        media_type="application/zip",
        filename="content-jumpstart-workspace-files.zip",
        headers={
            "X-Export-Id": export_id,
            # What the zip really holds vs what the rows reference (Bug #317): objects
            # already gone from storage are only listed in manifest.json.
            "X-Files-Included": str(
                len(manifest["storage_objects"]) + len(manifest["local_files"])
            ),
            "X-Files-Missing": str(len(manifest["missing"])),
        },
    )


@router.get("/instance/close")
def close_instance_plan(
    db: Session = Depends(get_db),
    current_user=Depends(require_superuser),
):
    """
    What closing the workspace would erase (a dry run; changes nothing).

    Superuser-only. Per-table row counts, the files that would go, whether the
    data and files exports are recent, the 30-day recovery window, and the
    phrase to type.
    """
    return workspace_wipe.wipe_plan(db)


@router.post("/instance/close")
def close_instance(
    body: WorkspaceCloseRequest,
    db: Session = Depends(get_db),
    current_user=Depends(require_superuser),
):
    """
    Close the whole workspace for a client exit (GDPR Art. 17, every table).

    Superuser-only. Needs ``confirm`` set to the exact phrase and the
    ``X-Export-Id`` values of a complete data export (``GET /instance/export``)
    and, when the workspace has files, a files export (``GET /instance/files``),
    taken within ``WIPE_EXPORT_MAX_AGE_HOURS`` (default 24) — unless
    ``skip_export_check`` is set with an ``override_reason``.

    The same 30-day rule as a deleted account: closing deactivates every account
    and revokes every session (the caller's too) and stops background
    publishing, but deletes nothing yet. Within 30 days support can restore it
    on request; after that everything is erased automatically, then the
    operator tears the instance down (exit runbook).

    Refusals are 409 with the reason.
    """
    try:
        return workspace_wipe.close_workspace(
            db,
            actor_id=str(current_user.id),
            confirm=body.confirm,
            export_id=body.export_id,
            files_export_id=body.files_export_id,
            skip_export_check=body.skip_export_check,
            override_reason=body.override_reason,
        )
    except workspace_wipe.WipeRefused as e:
        raise HTTPException(status_code=409, detail=str(e))


@router.get("/account/export")
def export_my_account(
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """
    Export all data associated with the authenticated user's own account
    (GDPR Article 15 / CCPA Right to Know). Secrets are redacted.

    Wider than it sounds: includes the full content tree the user created
    (clients, projects, posts, briefs, runs, deliverables), not just their user
    row. Narrower than ``GET /instance/export`` above, which is the whole-instance
    migration bundle and is superuser-only.
    """
    data = data_privacy_service.export_user_data(current_user.id, db)
    audit_service.record(
        db,
        current_user,
        action="Exported own account data",
        action_type="export",
        resource_type="data",
        resource_id=current_user.id,
        resource_name="Account export",
    )
    return data


@router.delete("/account")
@standard_limiter.limit("20/hour")  # password-guessing guard, as for change-password
def delete_my_account(
    request: Request,
    body: DeleteAccountRequest,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """
    Soft-delete and deactivate the authenticated user's own account
    (GDPR Article 17 / CCPA Right to Deletion). Revokes all of the user's
    sessions. Does not delete the clients/projects they created (those belong to
    the instance). Refuses to delete the last active administrator.

    Requires the current password in the JSON body (re-authentication, BUGS #296):
    a stolen or automated bearer token alone cannot delete the account. A wrong
    password returns 403 (not 401: the dashboard's axios interceptor treats a 401
    as an expired session and would try a token refresh / redirect to login) and
    leaves the account and its sessions untouched.
    """
    if not verify_password(body.password, current_user.hashed_password):
        raise HTTPException(status_code=403, detail="Password is incorrect")
    try:
        return data_privacy_service.delete_user_account(current_user.id, db)
    except PermissionError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("/users/{user_id}/restore")
def restore_user(
    user_id: str,
    db: Session = Depends(get_db),
    current_user=Depends(require_superuser),
):
    """Restore a soft-deleted user account (superuser only)."""
    try:
        return data_privacy_service.restore_user_account(user_id, db)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.delete("/clients/{client_id}")
def delete_client(
    client_id: str,
    cascade: bool = True,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    _require_client_access(client_id, db, current_user)
    try:
        result = data_privacy_service.soft_delete_client(client_id, db, cascade)
        return result
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("/clients/{client_id}/anonymize")
def anonymize_client(
    client_id: str,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    _require_client_access(client_id, db, current_user)
    try:
        result = data_privacy_service.anonymize_client(client_id, db)
        return result
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.get("/clients/{client_id}/export")
def export_client(
    client_id: str,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    _require_client_access(client_id, db, current_user)
    try:
        result = data_privacy_service.export_client_data(client_id, db)
        audit_service.record(
            db,
            current_user,
            action="Exported client data",
            action_type="export",
            resource_type="data",
            resource_id=client_id,
            resource_name="Client export",
        )
        return result
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("/clients/{client_id}/restore")
def restore_client(
    client_id: str,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    _require_client_access(client_id, db, current_user)
    try:
        result = data_privacy_service.restore_soft_deleted_client(client_id, db)
        return result
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
