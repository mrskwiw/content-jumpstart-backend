"""Clients router"""

from typing import List
from pathlib import Path
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from backend.middleware.auth_dependency import get_current_user
from backend.middleware.authorization import (
    _check_ownership,
    verify_client_ownership,
    filter_user_clients,
)  # TR-021: Authorization
from backend.schemas.client import (
    ClientCreate,
    ClientRestoreResponse,
    ClientResponse,
    ClientUpdate,
    GoogleListingCandidate,
    GoogleListingCandidatesResponse,
    GoogleListingUpdate,
)
from backend.services import crud
from backend.services.audit_service import get_client_ip, log_action
from sqlalchemy import update
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.models import Client, User
from backend.models.client import same_subject, subject_key
from backend.utils.http_rate_limiter import (
    LISTING_SEARCH_LIMIT,
    READ_LIMIT,
    WRITE_LIMIT,
    standard_limiter,
)
from backend.utils.logger import logger

router = APIRouter()


@router.get("/", response_model=List[ClientResponse])
@standard_limiter.limit(READ_LIMIT)  # Bug #301: cheap read tier
async def list_clients(
    request: Request,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=1000),
    archived: bool = Query(False, description="Show archived clients"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    List all clients.

    Rate limit: READ_LIMIT (600/minute per user; cheap read)
    Authorization: TR-021 - Users see only their own clients
    """
    # TR-021: Filter to user's clients only
    query = filter_user_clients(db, current_user)
    if archived:
        query = query.filter(Client.is_deleted.is_(True))
    else:
        query = query.filter(Client.is_deleted.is_(False))
    return query.offset(skip).limit(limit).all()


@router.post(
    "/",
    response_model=ClientResponse,
    status_code=status.HTTP_201_CREATED,
)
@standard_limiter.limit(WRITE_LIMIT)  # Bug #301: cheap CRUD write tier
async def create_client(
    request: Request,
    client: ClientCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Create a new client.

    Rate limit: WRITE_LIMIT (120/minute per user; cheap write)
    Authorization: TR-021 - Client owned by creating user
    """
    # TR-021: Create client with user_id for ownership
    new_client = crud.create_client(db, client, user_id=current_user.id)
    log_action(
        db,
        user_id=current_user.id,
        user_email=current_user.email,
        user_name=current_user.full_name or current_user.email,
        action="Created client",
        action_type="create",
        resource_type="client",
        resource_id=new_client.id,
        resource_name=new_client.name,
        ip_address=get_client_ip(request),
    )
    return new_client


@router.get("/{client_id}", response_model=ClientResponse)
@standard_limiter.limit(READ_LIMIT)  # Bug #301: cheap read tier
async def get_client(
    request: Request,
    client_id: str,
    client: Client = Depends(verify_client_ownership),  # TR-021: Authorization check
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Get client by ID.

    Rate limit: READ_LIMIT (600/minute per user; cheap read)
    Authorization: TR-021 - User must own client
    """
    # TR-021: client already verified by dependency
    return client


@router.patch("/{client_id}", response_model=ClientResponse)
@standard_limiter.limit(WRITE_LIMIT)  # Bug #301: cheap CRUD write tier
async def update_client(
    request: Request,
    client_id: str,
    client_update: ClientUpdate,
    client: Client = Depends(verify_client_ownership),  # TR-021: Authorization check
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Update client.

    Rate limit: WRITE_LIMIT (120/minute per user; cheap write)
    Authorization: TR-021 - User must own client
    """
    # TR-021: client already verified by dependency
    updated_client = crud.update_client(db, client_id, client_update)
    if not updated_client:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Client not found")
    log_action(
        db,
        user_id=current_user.id,
        user_email=current_user.email,
        user_name=current_user.full_name or current_user.email,
        action="Updated client",
        action_type="update",
        resource_type="client",
        resource_id=client_id,
        resource_name=updated_client.name,
        ip_address=get_client_ip(request),
    )
    return updated_client


# ── BUGS #359: the client's operator-confirmed Google listing ────────────────
#
# The Business Report reads reviews only from the listing confirmed here; it never
# searches Maps and picks one itself (that picked another bakery's reviews).


@router.get(
    "/{client_id}/google-listing/candidates",
    response_model=GoogleListingCandidatesResponse,
)
@standard_limiter.limit(LISTING_SEARCH_LIMIT)  # each call is a paid SerpAPI search
async def find_google_listing_candidates(
    request: Request,
    client_id: str,
    name: str | None = Query(default=None, max_length=200),
    location: str | None = Query(default=None, max_length=200),
    website: str | None = Query(default=None, max_length=500),
    client: Client = Depends(verify_client_ownership),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """List Google Maps listings the operator can confirm as this client's own.

    ``name`` and ``location`` default to the client's profile. The results are
    ranked and the likely one is marked ``suggested``; nothing is saved.

    Rate limit: LISTING_SEARCH_LIMIT (30/hour per user; paid search)
    Authorization: TR-021 - User must own client
    Errors: 400 without a name and location; 503 when Maps search is not
    configured; 502 when the search fails.
    """
    from backend.services.web_search_factory import get_instance_search_client
    from src.research.business_report import find_listing_candidates
    from src.utils.web_search import use_search_client

    query_name = (name or client.name or "").strip()
    query_location = (location or client.location or "").strip()
    if len(query_name) < 2 or len(query_location) < 2:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A business name and location are needed to look up the Google listing.",
        )
    # The instance's SerpAPI key may live only in Settings, so search with the
    # instance client, as research runs do. The provider call blocks (requests), so
    # run it off the event loop.
    search_client = get_instance_search_client(db)

    def _search() -> list:
        with use_search_client(search_client):
            return find_listing_candidates(query_name, query_location, website=website)

    try:
        found = await run_in_threadpool(_search)
    except RuntimeError as exc:
        if "SerpAPI key" in str(exc):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Google Maps search is not configured on this instance.",
            ) from exc
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="The Google Maps search failed. Please try again.",
        ) from exc
    return GoogleListingCandidatesResponse(
        query_name=query_name,
        query_location=query_location,
        candidates=[GoogleListingCandidate(**c) for c in found],
    )


def _write_google_listing(
    db: Session,
    client: Client,
    *,
    listing_status: str | None,
    place_id: str | None,
    name: str | None,
    address: str | None,
    confirmed_at: datetime | None,
    confirmed_by: str | None,
    subject: str | None,
    expect_profile: tuple[str | None, str | None] | None = None,
) -> None:
    """Write all seven listing columns in one UPDATE, then reload the client.

    Setting attributes on the loaded row would write only the ones that changed
    since it was loaded, so two overlapping saves could leave one save's place id
    with the other's status. One statement that sets every column cannot mix them.
    It matches only a live client: a client deleted or anonymised since it was
    loaded is not written back to (404). With ``expect_profile`` it also matches
    only while the profile's name and location are still the ones checked, so a
    profile move that lands meanwhile makes the save fail (409) instead of binding
    the listing to the moved profile.

    Args:
        db: Database session.
        client: The client row (reloaded after the write).
        listing_status: "confirmed", "no_listing" or None (cleared).
        place_id: Google place id, only with "confirmed".
        name: Listing name, only with "confirmed".
        address: Listing address, only with "confirmed".
        confirmed_at: When the choice was made, or None when cleared.
        confirmed_by: Id of the user who made it, or None when cleared.
        subject: ``subject_key`` of the business the choice is for, or None when cleared.
        expect_profile: The (name, location) the save was checked against, if any.

    Raises:
        HTTPException: 404 when the client was deleted or anonymised meanwhile;
            409 when its name or location changed meanwhile.
    """
    # Read the id now: after a rollback the row is expired, and if it was deleted
    # meanwhile, reading client.id would raise instead of answering 404.
    client_id = client.id
    conditions = [Client.id == client_id, Client.is_deleted.is_(False)]
    if expect_profile is not None:
        for column, value in zip((Client.name, Client.location), expect_profile):
            conditions.append(column.is_(None) if value is None else column == value)
    written = db.execute(
        update(Client)
        .where(*conditions)
        .values(
            google_listing_status=listing_status,
            google_place_id=place_id,
            google_listing_name=name,
            google_listing_address=address,
            google_listing_confirmed_at=confirmed_at,
            google_listing_confirmed_by=confirmed_by,
            google_listing_subject=subject,
        )
        .execution_options(synchronize_session=False)
    )
    if written.rowcount == 0:
        db.rollback()
        live = (
            db.query(Client.id).filter(Client.id == client_id, Client.is_deleted.is_(False)).first()
        )
        if live is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Client not found")
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=_PROFILE_MOVED)
    db.commit()
    db.refresh(client)


_PROFILE_MOVED = (
    "The client's name or location changed since this search, so the listing may "
    "not be this business. Search again."
)


@router.put("/{client_id}/google-listing", response_model=ClientResponse)
@standard_limiter.limit(WRITE_LIMIT)
async def confirm_google_listing(
    request: Request,
    client_id: str,
    body: GoogleListingUpdate,
    client: Client = Depends(verify_client_ownership),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Save the client's Google listing, or record that it has none.

    Rate limit: WRITE_LIMIT (120/minute per user; cheap write)
    Authorization: TR-021 - User must own client
    """
    # The choice is for the business the operator searched for. If the profile no
    # longer names it (it moved while the picker was open), refuse: search again.
    if not (
        same_subject(body.for_name, client.name)
        and same_subject(body.for_location, client.location)
    ):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=_PROFILE_MOVED)
    confirmed = body.status == "confirmed"
    _write_google_listing(
        db,
        client,
        expect_profile=(client.name, client.location),
        subject=subject_key(client.name, client.location),
        listing_status=body.status,
        place_id=body.place_id if confirmed else None,
        name=body.name if confirmed else None,
        address=body.address if confirmed else None,
        confirmed_at=datetime.now(timezone.utc),
        confirmed_by=current_user.id,
    )
    log_action(
        db,
        user_id=current_user.id,
        user_email=current_user.email,
        user_name=current_user.full_name or current_user.email,
        action=(
            f"Confirmed Google listing: {body.name or body.place_id}"
            if confirmed
            else "Confirmed client has no Google listing"
        ),
        action_type="update",
        resource_type="client",
        resource_id=client_id,
        resource_name=client.name,
        ip_address=get_client_ip(request),
    )
    return client


@router.delete("/{client_id}/google-listing", response_model=ClientResponse)
@standard_limiter.limit(WRITE_LIMIT)
async def clear_google_listing(
    request: Request,
    client_id: str,
    client: Client = Depends(verify_client_ownership),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Forget the client's confirmed Google listing (reports then use no reviews).

    Rate limit: WRITE_LIMIT (120/minute per user; cheap write)
    Authorization: TR-021 - User must own client
    """
    _write_google_listing(
        db,
        client,
        listing_status=None,
        subject=None,
        place_id=None,
        name=None,
        address=None,
        confirmed_at=None,
        confirmed_by=None,
    )
    log_action(
        db,
        user_id=current_user.id,
        user_email=current_user.email,
        user_name=current_user.full_name or current_user.email,
        action="Cleared Google listing",
        action_type="update",
        resource_type="client",
        resource_id=client_id,
        resource_name=client.name,
        ip_address=get_client_ip(request),
    )
    return client


@router.delete("/{client_id}", status_code=status.HTTP_204_NO_CONTENT)
@standard_limiter.limit(WRITE_LIMIT)  # Bug #301: cheap CRUD write tier
async def delete_client(
    request: Request,
    client_id: str,
    force: bool = Query(False, description="Force delete even if client has projects"),
    client: Client = Depends(verify_client_ownership),  # TR-021: Authorization check
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Delete client.

    Rate limit: WRITE_LIMIT (120/minute per user; cheap write)
    Authorization: TR-021 - User must own client

    Args:
        client_id: Client ID to delete
        force: If True, cascade delete all associated projects. If False, fail if projects exist.

    Returns:
        204 No Content on success
        400 Bad Request if client has projects and force=False
    """
    # TR-021: client already verified by dependency

    # Lazy imports — all used below for GDPR cascade delete
    import uuid
    from backend.models import (
        Brief,
        DeletionAuditLog,
        Deliverable,
        MinedStory,
        Post,
        Project,
        ResearchResult,
        Run,
        StoryUsage,
        TrendsInterestData,
        TrendsKeywordInsight,
        TrendsRelatedQuery,
        TrendsSearch,
    )

    projects = db.query(Project).filter(Project.client_id == client_id).all()

    if projects and not force:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Client has {len(projects)} associated project(s). Use force=true to delete all related data.",
        )

    # BUGS #344: the deliverable rows go below; queue their durable copies' keys in
    # this same transaction, so a copy can never outlive its row untracked.
    from sqlalchemy import or_

    from backend.services import deliverable_files

    project_ids = [p.id for p in projects]
    doc_paths = [
        str(path)
        for fmt, path in db.query(Deliverable.format, Deliverable.path)
        .filter(or_(Deliverable.client_id == client_id, Deliverable.project_id.in_(project_ids)))
        .all()
        if path and (fmt or "").lower() not in deliverable_files.MEDIA_DELIVERABLE_FORMATS
    ]
    # A path made before export names were unique (BUGS #344) could be shared by
    # another client's deliverable: never delete a file a surviving row uses.
    shared = {
        str(path)
        for (path,) in db.query(Deliverable.path)
        .filter(
            Deliverable.client_id != client_id,
            Deliverable.path.in_(doc_paths),
        )
        .all()
    }
    doc_paths = [p for p in doc_paths if p not in shared]
    durable_keys = []
    for path in doc_paths:
        try:
            durable_keys.append(deliverable_files.storage_key(path))
        except ValueError:
            logger.warning("Skipping unusable deliverable path %r", path)
    if durable_keys and deliverable_files.storage_used(db):
        deliverable_files.queue_deletes(db, durable_keys)

    if projects:
        for project in projects:
            project_id = project.id

            # Story usage must be deleted before mined_stories (no SQL cascade)
            story_ids = [
                s.id
                for s in db.query(MinedStory.id).filter(MinedStory.project_id == project_id).all()
            ]
            if story_ids:
                db.query(StoryUsage).filter(StoryUsage.story_id.in_(story_ids)).delete(
                    synchronize_session=False
                )
            db.query(MinedStory).filter(MinedStory.project_id == project_id).delete(
                synchronize_session=False
            )

            # Trends: delete child tables before parent
            trend_ids = [
                t.id
                for t in db.query(TrendsSearch.id)
                .filter(TrendsSearch.project_id == project_id)
                .all()
            ]
            if trend_ids:
                db.query(TrendsInterestData).filter(
                    TrendsInterestData.search_id.in_(trend_ids)
                ).delete(synchronize_session=False)
                db.query(TrendsRelatedQuery).filter(
                    TrendsRelatedQuery.search_id.in_(trend_ids)
                ).delete(synchronize_session=False)
            db.query(TrendsSearch).filter(TrendsSearch.project_id == project_id).delete(
                synchronize_session=False
            )
            db.query(TrendsKeywordInsight).filter(
                TrendsKeywordInsight.project_id == project_id
            ).delete(synchronize_session=False)

            db.query(ResearchResult).filter(ResearchResult.project_id == project_id).delete(
                synchronize_session=False
            )
            db.query(Post).filter(Post.project_id == project_id).delete(synchronize_session=False)
            db.query(Run).filter(Run.project_id == project_id).delete(synchronize_session=False)
            db.query(Brief).filter(Brief.project_id == project_id).delete(synchronize_session=False)
            db.query(Deliverable).filter(Deliverable.project_id == project_id).delete(
                synchronize_session=False
            )
            db.delete(project)

    # Client-level cleanup: records that may not have a project_id
    # (or belong to archived/deleted projects)
    client_story_ids = [
        s.id for s in db.query(MinedStory.id).filter(MinedStory.client_id == client_id).all()
    ]
    if client_story_ids:
        db.query(StoryUsage).filter(StoryUsage.story_id.in_(client_story_ids)).delete(
            synchronize_session=False
        )
    db.query(MinedStory).filter(MinedStory.client_id == client_id).delete(synchronize_session=False)

    client_trend_ids = [
        t.id for t in db.query(TrendsSearch.id).filter(TrendsSearch.client_id == client_id).all()
    ]
    if client_trend_ids:
        db.query(TrendsInterestData).filter(
            TrendsInterestData.search_id.in_(client_trend_ids)
        ).delete(synchronize_session=False)
        db.query(TrendsRelatedQuery).filter(
            TrendsRelatedQuery.search_id.in_(client_trend_ids)
        ).delete(synchronize_session=False)
    db.query(TrendsSearch).filter(TrendsSearch.client_id == client_id).delete(
        synchronize_session=False
    )
    db.query(TrendsKeywordInsight).filter(TrendsKeywordInsight.client_id == client_id).delete(
        synchronize_session=False
    )
    db.query(ResearchResult).filter(ResearchResult.client_id == client_id).delete(
        synchronize_session=False
    )
    db.query(Deliverable).filter(Deliverable.client_id == client_id).delete(
        synchronize_session=False
    )
    # Communications are handled by SQL-level ondelete="CASCADE" on the FK

    # Write audit log entry before commit (same transaction — rolls back together if commit fails)
    db.add(
        DeletionAuditLog(
            id=f"del-{uuid.uuid4().hex[:12]}",
            deleted_by_user_id=current_user.id,
            resource_type="client",
            resource_id=client_id,
            resource_name=client.name,
            deletion_type="hard",
            projects_deleted=len(projects),
        )
    )

    db.delete(client)
    db.commit()

    # Delete the queued durable copies now; any that fail stay queued and the
    # hourly loop retries them (account_erasure._tick).
    try:
        # Blocking HTTP: off the event loop.
        await run_in_threadpool(deliverable_files.drain_delete_queue, db)
    except Exception:  # noqa: BLE001 - the queue is committed; the hourly loop retries
        db.rollback()
        logger.exception("Deliverable copy deletes for client %s left queued", client_id)
    for path in doc_paths:
        try:
            deliverable_files.local_path(path).unlink(missing_ok=True)
        except (ValueError, OSError):
            pass  # a cache file; never more than that

    log_action(
        db,
        user_id=current_user.id,
        user_email=current_user.email,
        user_name=current_user.full_name or current_user.email,
        action="Deleted client",
        action_type="delete",
        resource_type="client",
        resource_id=client_id,
        resource_name=client.name,
        details=f"Hard delete — {len(projects)} project(s) removed",
        ip_address=get_client_ip(request),
    )
    return None


@router.post("/{client_id}/archive", response_model=ClientResponse)
@standard_limiter.limit(WRITE_LIMIT)  # Bug #301: cheap CRUD write tier
async def archive_client(
    request: Request,
    client_id: str,
    client: Client = Depends(verify_client_ownership),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Archive a client together with its projects, posts and research (BUGS #329).

    Same path as ``DELETE /api/privacy/clients/{id}?cascade=true``: both call
    ``data_privacy_service.soft_delete_client`` so an archived client never leaves
    live projects behind.
    """
    from backend.services import data_privacy_service

    try:
        data_privacy_service.soft_delete_client(client_id, db, cascade=True)
    except ValueError:
        raise HTTPException(status_code=404, detail="Client not found")
    db.refresh(client)
    log_action(
        db,
        user_id=current_user.id,
        user_email=current_user.email,
        user_name=current_user.full_name or current_user.email,
        action="Archived client",
        action_type="update",
        resource_type="client",
        resource_id=client_id,
        resource_name=client.name,
        ip_address=get_client_ip(request),
    )
    return client


@router.post("/{client_id}/unarchive", response_model=ClientRestoreResponse)
@standard_limiter.limit(WRITE_LIMIT)  # Bug #301: cheap CRUD write tier
async def unarchive_client(
    request: Request,
    client_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Restore an archived client and the projects its archive cascaded to (BUGS #327).

    Authorized with the same team-aware write rule as ``verify_client_ownership``:
    a teammate with a write role may restore; a caller who can read the client but
    not write it (a view-only teammate, who already sees it under ``?archived=true``)
    gets 403; anyone else gets 404, so an archived client's existence is not
    revealed to outsiders. Restoring a client that is not archived is a no-op that
    returns it.

    The response counts the scheduled posts the archive cancelled: re-queued (still
    in the future) and not re-queued (their time passed while archived; BUGS #343).
    """
    from backend.services import data_privacy_service

    client = db.query(Client).filter(Client.id == client_id).first()
    if not client or not _check_ownership("Client", client, current_user, db, is_write=False):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Client not found")
    if not _check_ownership("Client", client, current_user, db, is_write=True):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Access denied: You don't own this client"
        )
    outcome: dict = {}
    if client.is_deleted:
        try:
            outcome = data_privacy_service.restore_soft_deleted_client(client_id, db)
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This client was archived more than 90 days ago and can no longer be restored.",
            )
    db.refresh(client)
    log_action(
        db,
        user_id=current_user.id,
        user_email=current_user.email,
        user_name=current_user.full_name or current_user.email,
        action="Unarchived client",
        action_type="update",
        resource_type="client",
        resource_id=client_id,
        resource_name=client.name,
        ip_address=get_client_ip(request),
    )
    return ClientRestoreResponse.model_validate(client).model_copy(
        update={
            "scheduled_posts_requeued": outcome.get("scheduled_posts_requeued", 0),
            "scheduled_posts_not_requeued": outcome.get("scheduled_posts_not_requeued", 0),
        }
    )


@router.get("/{client_id}/export-profile")
@standard_limiter.limit(READ_LIMIT)  # Bug #301: cheap read tier
async def export_client_profile(
    request: Request,
    client_id: str,
    client: Client = Depends(verify_client_ownership),  # TR-021: Authorization check
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Export client profile as a standalone markdown document.

    Rate limit: READ_LIMIT (600/minute per user; cheap read)
    Authorization: TR-021 - User must own client

    Returns a downloadable markdown file containing:
    - Company information
    - Business description
    - Ideal customer profile
    - Pain points
    - Customer questions
    - Tone preferences
    - Platform preferences

    This export does NOT include project-specific data.
    """
    # TR-021: client already verified by dependency

    # Create output directory if it doesn't exist
    output_dir = Path("data/outputs/client_profiles")
    output_dir.mkdir(parents=True, exist_ok=True)

    # Generate timestamp for filename
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_client_name = (
        "".join(c for c in client.name if c.isalnum() or c in (" ", "-", "_"))
        .strip()
        .replace(" ", "_")
    )
    filename = f"{safe_client_name}_Profile_{timestamp}.md"
    file_path = output_dir / filename

    # Generate markdown content
    content = f"""# Client Profile: {client.name}

**Export Date:** {datetime.now(timezone.utc).strftime("%B %d, %Y at %I:%M %p")} UTC

---

## Company Information

**Company Name:** {client.name}

**Email:** {client.email or 'Not provided'}

**Industry:** {client.industry or 'Not provided'}

**Location:** {client.location or 'Not provided'}

**Created:** {client.created_at.strftime("%B %d, %Y") if client.created_at else 'Unknown'}

---

## Business Description

{client.business_description or 'Not provided'}

---

## Ideal Customer Profile

{client.ideal_customer or 'Not provided'}

---

## Main Problem Solved

{client.main_problem_solved or 'Not provided'}

---

## Customer Pain Points

"""

    # Add pain points list
    if client.customer_pain_points and isinstance(client.customer_pain_points, list):
        for i, pain_point in enumerate(client.customer_pain_points, 1):
            content += f"{i}. {pain_point}\n"
    else:
        content += "Not provided\n"

    content += "\n---\n\n## Customer Questions\n\n"

    # Add customer questions
    if client.customer_questions and isinstance(client.customer_questions, list):
        for i, question in enumerate(client.customer_questions, 1):
            content += f"{i}. {question}\n"
    else:
        content += "Not provided\n"

    content += "\n---\n\n## Brand Voice & Preferences\n\n"
    content += f"**Tone Preference:** {client.tone_preference or 'professional'}\n\n"

    # Add platforms
    content += "**Target Platforms:**\n\n"
    if client.platforms and isinstance(client.platforms, list):
        for platform in client.platforms:
            content += f"- {platform}\n"
    else:
        content += "Not specified\n"

    content += "\n---\n\n"
    content += "*This client profile was generated by the 30-Day Content Jumpstart system.*\n"
    content += "*For project-specific deliverables, see individual project exports.*\n"

    # Write content to file
    with open(file_path, "w", encoding="utf-8") as f:
        f.write(content)

    # Return file as download
    return FileResponse(
        path=file_path,
        media_type="text/markdown",
        filename=filename,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
