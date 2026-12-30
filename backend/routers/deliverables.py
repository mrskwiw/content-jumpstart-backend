"""Deliverables router"""

from datetime import datetime
from typing import List, Optional, cast
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, RedirectResponse
from backend.middleware.auth_dependency import get_current_user
from backend.services.project_status import advance_project_status
from backend.services.export_service import generate_export_file
from backend.utils.logger import logger
from backend.middleware.authorization import (
    verify_deliverable_ownership,
    filter_user_deliverables,
)  # TR-021: Authorization
from backend.schemas.deliverable import (
    DeliverableResponse,
    DeliverableDetailResponse,
    MarkDeliveredRequest,
)
from backend.services import crud
from backend.services.deliverable_service import get_deliverable_details
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.models import Deliverable, User
from backend.utils.http_rate_limiter import standard_limiter, READ_LIMIT, WRITE_LIMIT

router = APIRouter()


@router.get("/", response_model=List[DeliverableResponse])
@standard_limiter.limit(READ_LIMIT)  # Bug #301: cheap read tier
async def list_deliverables(
    request: Request,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=1000),
    status: Optional[str] = None,
    client_id: Optional[str] = None,
    project_id: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    List deliverables with optional filters.

    Rate limit: READ_LIMIT (600/minute per user; cheap read)
    Authorization: TR-021 - User can only see deliverables from their own projects
    """
    # TR-021: Filter to user's deliverables only (via project ownership)
    from backend.models import Deliverable
    from sqlalchemy.orm import joinedload

    # BUGS #327/#329: deliverables of an archived project are not listed (detail 404s).
    query = filter_user_deliverables(db, current_user, exclude_archived=True)

    # Eager load relationships to prevent N+1 queries
    query = query.options(joinedload(Deliverable.project), joinedload(Deliverable.client))

    # Apply additional filters
    if status:
        query = query.filter(Deliverable.status == status)
    if client_id:
        query = query.filter(Deliverable.client_id == client_id)
    if project_id:
        query = query.filter(Deliverable.project_id == project_id)

    # Apply pagination
    deliverables = query.offset(skip).limit(limit).all()

    return deliverables


@router.get("/{deliverable_id}", response_model=DeliverableResponse)
@standard_limiter.limit(READ_LIMIT)  # Bug #301: cheap read tier
async def get_deliverable(
    request: Request,
    deliverable_id: str,
    deliverable: Deliverable = Depends(verify_deliverable_ownership),  # TR-021: Authorization check
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Get deliverable by ID.

    Rate limit: READ_LIMIT (600/minute per user; cheap read)
    Authorization: TR-021 - User must own deliverable's project
    """
    # TR-021: deliverable already verified by dependency
    return deliverable


@router.patch("/{deliverable_id}/mark-delivered", response_model=DeliverableResponse)
@standard_limiter.limit(WRITE_LIMIT)  # Bug #301: cheap CRUD write tier
async def mark_delivered(
    request: Request,
    deliverable_id: str,
    mark_request: MarkDeliveredRequest,
    deliverable: Deliverable = Depends(verify_deliverable_ownership),  # TR-021: Authorization check
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Mark deliverable as delivered.

    Rate limit: WRITE_LIMIT (120/minute per user; cheap write)
    Authorization: TR-021 - User must own deliverable's project
    """
    # TR-021: deliverable already verified by dependency
    # Server-authoritative delivery timestamp: stamp now() on the accepted transition and
    # ignore any client-supplied delivered_at — an operator's browser clock (possibly skewed
    # or manipulated) must not drive an audit record.
    from datetime import datetime as _dt
    from datetime import timezone as _tz

    updated_deliverable = crud.mark_deliverable_delivered(
        db,
        deliverable_id,
        _dt.now(_tz.utc),
        mark_request.proof_url,
        mark_request.proof_notes,
    )
    if not updated_deliverable:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Deliverable not found")
    # BUGS #302: the project is delivered once any of its deliverables is (idempotent on retry).
    advance_project_status(db, str(updated_deliverable.project_id), "delivered")
    return updated_deliverable


# Deliverable.format values produced by the Phase-12 media pipeline. These are served
# from media storage (asset keys), not the document-export file flow.
_MEDIA_DELIVERABLE_FORMATS = {"audio", "video", "image"}

# BUGS #336: user-facing copy when a deliverable's stored file is gone (the frontend
# shows this string verbatim).
DELIVERABLE_FILE_MISSING_DETAIL = "This file is no longer available"


@router.get("/{deliverable_id}/download")
@standard_limiter.limit("100/hour")  # TR-004: Standard operation
async def download_deliverable(
    request: Request,
    deliverable_id: str,
    deliverable: Deliverable = Depends(verify_deliverable_ownership),  # TR-021: Authorization check
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Download deliverable file.

    Rate limit: 100/hour per IP+user (standard operation)
    Authorization: TR-021 - User must own deliverable's project

    Returns the stored file as an attachment, byte-for-byte as it was delivered.
    Validates path security. Never regenerates or rewrites the stored file
    (BUGS #336): if it is gone, responds 404 "This file is no longer available".
    """
    # TR-021: deliverable already verified by dependency

    # Media-generation deliverables (audio/video/image) are stored as media-asset storage
    # keys, NOT export files under data/outputs. Serve them via a signed redirect from
    # media storage — the same path /api/media/assets/{id}/download uses — instead of the
    # export-file flow below (which would look for data/outputs/media/… and then wrongly
    # try to regenerate a document). See MEDIA-DELIVERABLE-SPLIT (BUGS.md Decision #223).
    if (deliverable.format or "").lower() in _MEDIA_DELIVERABLE_FORMATS:
        from backend.services.media.storage import StorageError, signed_url_for

        try:
            return RedirectResponse(signed_url_for(deliverable.path))
        except StorageError:
            logger.exception("Media deliverable %s could not be served", deliverable_id)
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="This media file is temporarily unavailable. Please try again shortly.",
            )

    # The local file is a cache of the durable copy (BUGS #344): after a redeploy
    # wiped the disk, it is restored from durable storage here.
    from backend.services.deliverable_files import ensure_local, media_type_for
    from backend.services.media.storage import StorageError as _StorageError

    try:
        # Blocking HTTP on a cold cache: run it off the event loop.
        file_path = await run_in_threadpool(
            ensure_local,
            str(deliverable.path),
            written_at=cast(Optional[datetime], deliverable.created_at),
        )
    except ValueError as e:
        # Path escapes data/outputs or has illegal parts.
        logger.warning(f"Deliverable {deliverable.id} has an unusable path: {e}")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access to this file is forbidden",
        )
    except _StorageError:
        logger.exception("Deliverable %s could not be read from durable storage", deliverable_id)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="This file is temporarily unavailable. Please try again shortly.",
        )

    # BUGS #336: a download serves the stored file and never rewrites it. The file is
    # what the client was delivered; regenerating it here (the old missing-file
    # fallback) overwrote the delivered record's path with a new document and moved
    # its "last modified" to the moment of the download. Ruling: a file that exists
    # neither locally nor in durable storage (lost before #344's fix) -> 404. A new
    # file is an explicit export (POST /api/generator/export), which creates a NEW
    # deliverable record.
    if file_path is None:
        logger.warning(
            f"Deliverable {deliverable.id} stored file is missing; not regenerating: "
            f"{deliverable.path}"
        )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=DELIVERABLE_FILE_MISSING_DETAIL,
        )

    return FileResponse(
        path=file_path,
        media_type=media_type_for(file_path),
        filename=file_path.name,
        headers={"Content-Disposition": f'attachment; filename="{file_path.name}"'},
    )


@router.get("/{deliverable_id}/details", response_model=DeliverableDetailResponse)
@standard_limiter.limit(READ_LIMIT)  # Bug #301: cheap read tier
async def get_deliverable_details_endpoint(
    request: Request,
    deliverable_id: str,
    deliverable: Deliverable = Depends(verify_deliverable_ownership),  # TR-021: Authorization check
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Get deliverable with extended details including:

    Rate limit: READ_LIMIT (600/minute per user; cheap read)
    Authorization: TR-021 - User must own deliverable's project

    - File preview (first 5000 characters)
    - Related posts from the same run
    - QA summary statistics
    - File modification timestamp

    This endpoint is used by the enhanced deliverable drawer
    to display comprehensive information about a deliverable.
    """
    # TR-021: deliverable already verified by dependency
    # May restore the file from durable storage (blocking HTTP): off the event loop.
    details = await run_in_threadpool(get_deliverable_details, db, deliverable_id)
    if not details:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Deliverable not found")
    return details


@router.post("/from-research")
@standard_limiter.limit("10/hour")  # TR-004: Research report generation (expensive)
async def generate_research_report(
    request: Request,
    client_id: str = Query(...),
    tools: str = Query(...),  # Comma-separated tool names
    format: str = Query("md", regex="^(md|docx|pdf)$"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Generate standalone research report from completed research tools.

    Queries ResearchResult for specified client's completed tools,
    formats them into a deliverable report, and returns download URL.

    Rate limit: 10/hour per IP+user (expensive report generation)
    Authorization: TR-021 - User must own the client
    """
    import uuid

    # TR-021: Verify user owns the client
    client = crud.get_client(db, client_id)
    if not client or client.user_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: You don't own this client",
        )

    # Get or create research project for this client
    research_project = crud.get_or_create_research_project(db, client_id, current_user.id)

    # Generate research-only report (no posts, research context only)
    exported_file = None  # BUGS #344: discarded if the deliverable row is not recorded
    try:
        from datetime import datetime as _dt

        timestamp = _dt.now().strftime("%Y%m%d_%H%M%S")
        safe_name = client.name.replace(" ", "_")
        output_path = f"{safe_name}/{safe_name}_research_report_{timestamp}.{format}"
        file_path, file_size = await generate_export_file(
            posts=[],  # No posts - research only
            client=client,
            project=research_project,  # Use research project
            format=format,
            relative_path=output_path,
            include_audit_log=False,
            include_research=True,  # Include research data
            is_research_only=True,
            db=db,
        )
        exported_file = file_path

        # Store the ACTUAL path/format — export_service may fall back (e.g. python-docx
        # absent → .txt) and return a different extension than what was requested.
        actual_format = file_path.suffix.lstrip(".")
        actual_path = file_path.relative_to(Path("data/outputs")).as_posix()

        # Create deliverable record
        deliverable = Deliverable(
            id=f"del-{uuid.uuid4().hex[:12]}",
            project_id=research_project.id,  # Use research project
            client_id=client.id,
            path=actual_path,
            format=actual_format,
            status="ready",
            file_size_bytes=file_size,
        )
        db.add(deliverable)
        db.commit()
        exported_file = None  # recorded: never discard it now
        db.refresh(deliverable)

        logger.info(f"Generated research report for client {client_id}: {file_path}")

        return {
            "download_url": f"/api/deliverables/{deliverable.id}/download",
            "file_name": file_path.name,
            "deliverable_id": deliverable.id,
        }

    except Exception:
        logger.exception("Failed to generate research report for client %s", client_id)
        from backend.services.deliverable_files import discard

        db.rollback()
        discard(exported_file, db)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to generate the research report. Please try again.",
        )
