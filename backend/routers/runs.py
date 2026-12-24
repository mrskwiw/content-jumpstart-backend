"""
Runs router - CRUD operations for generation runs.
"""

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from backend.middleware.auth_dependency import get_current_user
from backend.middleware.authorization import (
    verify_run_ownership,
    filter_user_runs,
)  # TR-021: Authorization
from backend.schemas.run import RunCreate, RunResponse, RunUpdate, LogEntry
from backend.services import crud
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.models import Run, User

router = APIRouter()


@router.get("/", response_model=List[RunResponse])
async def list_runs(
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=1000),
    project_id: Optional[str] = Query(None),
    project_id_legacy: Optional[str] = Query(None, alias="projectId", include_in_schema=False),
    status: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    List all runs with optional filters.

    Authorization: TR-021 - Users can only see runs from their own projects

    ``project_id`` is the filter (snake_case, like every other list endpoint).
    ``projectId`` is still accepted: the filter used to read only that spelling, so
    ``?project_id=`` silently returned every project's runs (BUGS #278).
    """
    project_id = project_id or project_id_legacy
    # TR-021: Filter to user's runs only (via project ownership)
    from backend.models import Run

    # BUGS #327/#329: runs of an archived project are not listed (their detail 404s).
    query = filter_user_runs(db, current_user, exclude_archived=True)

    # Apply additional filters
    if project_id:
        query = query.filter(Run.project_id == project_id)
    if status:
        query = query.filter(Run.status == status)

    # Newest first, with a stable tiebreak: offset/limit without ORDER BY returns an
    # arbitrary page (#272), so a project's latest run could fall off the first page.
    # NULLS LAST: PostgreSQL sorts NULL first under DESC; legacy rows can lack started_at.
    query = query.order_by(Run.started_at.desc().nulls_last(), Run.id.desc())

    # Apply pagination
    runs = query.offset(skip).limit(limit).all()

    return runs


@router.post("/", response_model=RunResponse, status_code=status.HTTP_201_CREATED)
async def create_run(
    run: RunCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Create a new run.

    Authorization: TR-021 - User must own the project
    """
    # Verify project exists
    project = crud.get_project(db, run.project_id)
    if not project:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {run.project_id} not found",
        )

    # Reattach detached object to session for attribute access
    project = db.merge(project)

    # TR-021: Verify user owns the project before creating run
    if project.user_id != current_user.id and not current_user.is_superuser:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: You don't own this project",
        )

    db_run = crud.create_run(db, project_id=run.project_id, is_batch=run.is_batch)
    return db_run


@router.get("/{run_id}", response_model=RunResponse)
async def get_run(
    run_id: str,
    run: Run = Depends(verify_run_ownership),  # TR-021: Authorization check
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Get run by ID.

    Authorization: TR-021 - User must own run's project
    """
    # TR-021: run already verified by dependency
    return run


@router.patch("/{run_id}", response_model=RunResponse)
async def update_run(
    run_id: str,
    run_update: RunUpdate,
    run: Run = Depends(verify_run_ownership),  # TR-021: Authorization check
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Update run.

    Authorization: superusers only. A run's status and error message decide
    whether the reconciler refunds it (BUGS #286), so a project owner must not
    be able to edit them (Codex review of 9138460). The dashboard never calls
    this endpoint; the generator writes runs directly.
    """
    if not current_user.is_superuser:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Runs are updated by the system, not through the API",
        )
    update_data = run_update.model_dump(exclude_unset=True)
    updated_run = crud.update_run(db, run_id, **update_data)
    if not updated_run:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Run {run_id} not found",
        )
    return updated_run


@router.get("/{run_id}/logs", response_model=List[LogEntry])
async def get_run_logs(
    run_id: str,
    run: Run = Depends(verify_run_ownership),  # TR-021: Authorization check
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Get logs for a specific run.

    Authorization: TR-021 - User must own run's project

    Returns structured log entries with timestamps and messages.
    """
    # TR-021: run already verified by dependency
    if not run.logs:
        return []

    # Convert logs to LogEntry objects if needed
    from datetime import datetime

    logs = []
    for item in run.logs:
        if isinstance(item, str):
            # Plain string - convert to LogEntry
            logs.append(LogEntry(timestamp=datetime.utcnow().isoformat(), message=item))
        elif isinstance(item, dict):
            # Already a dict - convert to LogEntry
            logs.append(LogEntry(**item))
        else:
            logs.append(item)

    return logs
