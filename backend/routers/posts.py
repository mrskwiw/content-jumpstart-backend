"""Posts router"""

import json
from typing import Any, Dict, Optional, cast

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from backend.utils.logger import logger
from backend.middleware.auth_dependency import get_current_user
from src.validators.prompt_injection_defense import sanitize_prompt_input
from backend.middleware.authorization import (
    verify_post_ownership,
    filter_user_posts,
)  # TR-021: Authorization
from backend.schemas.atomize import AtomizeRequest, AtomizeResponse
from backend.schemas.post import (
    PostListItem,
    PostResponse,
    PostUpdate,
    PostVisualUpdate,
)
from backend.services import crud
from backend.services.atomize import pull_quotes, to_thread
from backend.services.media.alt_text import alt_text_from_prompt
from sqlalchemy.orm import Session
from fastapi.responses import JSONResponse
from backend.utils.pagination import paginate_hybrid, get_pagination_params

from backend.database import get_db
from backend.models import Post, Project, User
from backend.utils.http_rate_limiter import lenient_limiter, READ_LIMIT

router = APIRouter()


@router.post("/atomize", response_model=AtomizeResponse)
@lenient_limiter.limit("500/hour")  # TR-004: cheap, stateless CPU-only transform
async def atomize_content(
    request: Request,
    body: AtomizeRequest,
    current_user: User = Depends(get_current_user),
) -> AtomizeResponse:
    """Repurpose long-form content into a numbered thread + pull-quotes (ATOMIZE-01).

    Deterministic, no LLM call and no persistence — a stateless transform over the
    supplied text, so it needs auth but no ownership check.
    """
    if not body.text.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="text must not be blank"
        )
    thread = to_thread(body.text, max_chars=body.max_chars)
    quotes = pull_quotes(body.text, limit=body.max_quotes)
    return AtomizeResponse(thread=thread, thread_count=len(thread), pull_quotes=quotes)


@router.get("/")
@lenient_limiter.limit(READ_LIMIT)  # Bug #301: cheap read tier
async def list_posts(
    request: Request,
    page: Optional[int] = Query(
        None, ge=1, description="Page number (1-indexed, for offset pagination)"
    ),
    cursor: Optional[str] = Query(
        None, description="Pagination cursor (for cursor-based pagination)"
    ),
    page_size: int = Query(20, ge=1, le=500, description="Number of items per page"),
    project_id: Optional[str] = Query(None, description="Filter by project ID"),
    client_id: Optional[str] = Query(
        None, description="Filter to posts from this client's projects"
    ),
    run_id: Optional[str] = Query(None, description="Filter by run ID"),
    status: Optional[str] = Query(None, description="Filter by status (approved, flagged)"),
    platform: Optional[str] = Query(
        None, description="Filter by platform (linkedin, twitter, facebook, blog)"
    ),
    has_cta: Optional[bool] = Query(None, description="Filter by CTA presence"),
    template_id: Optional[str] = Query(None, description="Filter by template ID"),
    template_name: Optional[str] = Query(
        None, description="Filter by template name (partial match)"
    ),
    needs_review: Optional[bool] = Query(
        None, description="Filter posts with/without review flags"
    ),
    search: Optional[str] = Query(None, description="Search in post content"),
    min_word_count: Optional[int] = Query(None, ge=0, description="Minimum word count"),
    max_word_count: Optional[int] = Query(None, ge=0, description="Maximum word count"),
    min_readability: Optional[float] = Query(
        None, ge=0, le=100, description="Minimum readability score"
    ),
    max_readability: Optional[float] = Query(
        None, ge=0, le=100, description="Maximum readability score"
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Dict[str, Any]:
    """
    List posts with comprehensive filtering options.

    Rate limit: READ_LIMIT (600/minute per user; cheap read)

    Pagination:
    - Hybrid approach: offset pagination for first 5 pages, cursor for deeper pagination
    - Use 'page' parameter for traditional pagination (e.g., page=1, page=2)
    - Use 'cursor' parameter for efficient deep pagination (get cursor from previous response)
    - Automatically switches to cursor pagination when page >= 6

    Supports filtering by:
    - Project, run, status
    - Platform (linkedin, twitter, facebook, blog)
    - CTA presence
    - Template name (partial match)
    - Review flags (needs_review=true for flagged posts)
    - Content search
    - Word count range
    - Readability score range

    Caching:
    - max-age: 300 seconds (5 minutes)
    - stale-while-revalidate: 600 seconds (10 minutes)
    - ETag support for 304 Not Modified responses

    Example:
        GET /api/posts?page=1&page_size=20&project_id=proj-123
        GET /api/posts?cursor=2025-12-15T10:30:00:post-abc123&page_size=20
    """
    # Validate pagination params
    pagination_params = get_pagination_params(page=page, cursor=cursor, page_size=page_size)

    # TR-021: Build base query filtered by user ownership
    # Users can only see posts from projects they own
    # BUGS #327/#329: never list a post whose detail 404s (archived project, or
    # the post itself soft-deleted).
    query = filter_user_posts(db, current_user, exclude_archived=True)

    # Additional filter by project_id if specified
    if project_id:
        # Verify user owns the project before showing its posts
        project = crud.get_project(db, project_id)
        if project:
            # Reattach detached object to session for attribute access
            project = db.merge(project)
            if project.user_id != current_user.id and not current_user.is_superuser:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Access denied: You don't own this project",
                )
        query = query.filter(Post.project_id == project_id)
    if client_id:
        # BUGS #267: lets Client Detail ask for one client's posts instead of
        # filtering page 1 of every post in the browser. The base query is already
        # ownership-scoped, so this can only narrow it.
        query = query.filter(
            Post.project_id.in_(db.query(Project.id).filter(Project.client_id == client_id))
        )
    if run_id:
        query = query.filter(Post.run_id == run_id)
    if status:
        query = query.filter(Post.status == status)
    if platform:
        query = query.filter(Post.target_platform == platform)
    if has_cta is not None:
        query = query.filter(Post.has_cta == has_cta)
    if template_id is not None:
        query = query.filter(Post.template_id == template_id)
    if template_name:
        query = query.filter(Post.template_name.ilike(f"%{template_name}%"))
    if needs_review is not None:
        if needs_review:
            # Posts with flags (flags is not null and not empty array)
            query = query.filter(Post.flags.isnot(None))
            query = query.filter(Post.flags != [])
        else:
            # Posts without flags (flags is null or empty array)
            from sqlalchemy import or_

            query = query.filter(or_(Post.flags.is_(None), Post.flags == []))
    if search:
        query = query.filter(Post.content.ilike(f"%{search}%"))
    if min_word_count is not None:
        query = query.filter(Post.word_count >= min_word_count)
    if max_word_count is not None:
        query = query.filter(Post.word_count <= max_word_count)
    if min_readability is not None:
        query = query.filter(Post.readability_score >= min_readability)
    if max_readability is not None:
        query = query.filter(Post.readability_score <= max_readability)

    # Apply pagination
    paginated = paginate_hybrid(
        query=query,
        page=pagination_params["page"],
        cursor=pagination_params["cursor"],
        page_size=pagination_params["page_size"],
        order_by_field="created_at",
        order_direction="desc",
    )

    # Batch-fetch team-review status for the whole page in ONE query (PostApproval.post_id is
    # unique + indexed) so the content-review grid can show per-row approval status WITHOUT an
    # N+1 per-post fetch (the per-post review panel stays lazy — Decision #217).
    from backend.models.post_approval import PostApproval

    items = paginated["items"]
    post_ids = [p.id for p in items]
    approval_by_post: Dict[str, str] = {}
    if post_ids:
        for row in (
            db.query(PostApproval.post_id, PostApproval.status)
            .filter(PostApproval.post_id.in_(post_ids))
            .all()
        ):
            approval_by_post[row[0]] = row[1]

    # Serialize via PostListItem — the list-only schema that carries approval_status (a typed
    # home for the field, kept OFF the shared PostResponse so single-post endpoints don't
    # advertise an approval field they never fill). model_dump(mode="json") stays snake_case for
    # byte-compat with existing list consumers.
    posts_data = []
    for p in items:
        item = PostListItem.model_validate(p).model_dump(mode="json")
        item["approval_status"] = approval_by_post.get(p.id)
        posts_data.append(item)

    # Prepare response with pagination metadata
    response_data = {
        "items": posts_data,
        "metadata": paginated["metadata"].model_dump(mode="json"),
    }

    return JSONResponse(content=response_data)


@router.get("/{post_id}")
@lenient_limiter.limit(READ_LIMIT)  # Bug #301: cheap read tier
async def get_post(
    post_id: str,
    request: Request,
    post: Post = Depends(verify_post_ownership),  # TR-021: Authorization check
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Get post by ID.

    Rate limit: READ_LIMIT (600/minute per user; cheap read)
    Authorization: TR-021 - User must own post's project
    """
    # TR-021: post already verified by dependency
    post_data = _with_visual_url(db, post).model_dump(mode="json")
    return JSONResponse(content=post_data)


def _with_visual_url(db: Session, post: Post) -> PostResponse:
    """PostResponse with a fresh signed URL for the chosen visual (or None)."""
    from backend.models.media import MediaAsset
    from backend.services.media.storage import StorageError, signed_url_for

    out = PostResponse.model_validate(post)
    if post.media_asset_id:
        asset = db.get(MediaAsset, post.media_asset_id)
        if asset is not None:
            try:
                out.visual_url = signed_url_for(cast(str, asset.url))
            except StorageError as e:
                logger.warning(f"Post {post.id}: visual not signed: {e}")
    return out


def _visual_prompt(post: Post, job: Any) -> str:
    """The image prompt behind a post's visual: the post's own, else the render job's."""
    own = cast(Optional[str], post.image_prompt)
    if own:
        return own
    try:
        spec = json.loads(cast(str, job.input_json) or "{}") or {}
    except ValueError:
        return ""
    return str(spec.get("prompt", "")) if isinstance(spec, dict) else ""


@router.put("/{post_id}/visual")
@lenient_limiter.limit("1000/hour")
async def set_post_visual(
    request: Request,
    post_id: str,
    body: PostVisualUpdate,
    post: Post = Depends(verify_post_ownership),  # TR-021: Authorization check
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Set or clear a post's visual (MEDIA-WIZARD-01).

    The asset must be the caller's own (404 otherwise), an image, and generated
    for this post's project (400 otherwise).
    """
    from backend.models.media import MediaAsset, MediaJob

    if body.media_asset_id is None:
        setattr(post, "media_asset_id", None)
    else:
        asset = (
            db.query(MediaAsset)
            .filter(
                MediaAsset.id == body.media_asset_id,
                MediaAsset.user_id == current_user.id,
            )
            .first()
        )
        if asset is None:
            raise HTTPException(status_code=404, detail="Image not found")
        if not (asset.mime or "").lower().startswith("image/"):
            raise HTTPException(status_code=400, detail="That asset is not an image")
        job = db.get(MediaJob, asset.job_id)
        if job is None or job.project_id != post.project_id:
            raise HTTPException(
                status_code=400, detail="That image was made for a different project"
            )
        post.media_asset_id = asset.id
        if not cast(str, post.image_alt_text or "").strip():
            default_alt = alt_text_from_prompt(_visual_prompt(post, job))
            if default_alt:
                post.image_alt_text = default_alt  # type: ignore[assignment]
    db.commit()
    db.refresh(post)
    return JSONResponse(content=_with_visual_url(db, post).model_dump(mode="json"))


@router.patch("/{post_id}")
@lenient_limiter.limit("1000/hour")  # TR-004: Cheap operation (write but infrequent)
async def update_post(
    request: Request,
    post_id: str,
    post_update: PostUpdate,
    post: Post = Depends(verify_post_ownership),  # TR-021: Authorization check
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> PostResponse:
    """
    Update a post's content.

    Rate limit: 1000/hour (cheap operation)
    Authorization: TR-021 - User must own post's project

    Updates the content field and recalculates:
    - word_count
    - readability_score
    - has_cta

    Returns the updated post.
    """
    # TR-021: post already verified by dependency

    if post_update.image_alt_text is not None:
        post.image_alt_text = post_update.image_alt_text  # type: ignore[assignment]

    # Content edits recalculate the quality metrics; an alt-text-only PATCH
    # leaves content, scores and flags exactly as they were.
    if post_update.content is not None:
        # Update content
        # TR-005: Sanitize post content to prevent prompt injection

        # Update content
        try:
            # Update content
            post.content = sanitize_prompt_input(post_update.content, strict=False)

        # Update content
        except ValueError as e:
            # Update content
            logger.warning(f"Prompt injection detected in post update: {e}")

            # Update content
            raise HTTPException(
                # Update content
                status_code=status.HTTP_400_BAD_REQUEST,
                # Update content
                detail="Post content contains potentially unsafe patterns. Please rephrase.",
                # Update content
            )

        # Recalculate word count
        post.word_count = len(post_update.content.split())

        # Recalculate readability score (Flesch Reading Ease)
        words = post.word_count
        sentences = len([s for s in post_update.content.split(".") if s.strip()])
        if sentences == 0:
            sentences = 1

        # Simple syllable estimation
        syllables = sum(max(1, len(word) // 3) for word in post_update.content.split())

        if words > 0:
            avg_words_per_sentence = words / sentences
            avg_syllables_per_word = syllables / words
            readability = 206.835 - 1.015 * avg_words_per_sentence - 84.6 * avg_syllables_per_word
            post.readability_score = max(0, min(100, round(readability, 1)))
        else:
            post.readability_score = 0

        # Recalculate CTA presence — delegate to Post._detect_cta so that backend
        # and validator share the same last-2-lines detection logic.
        from src.models.post import Post as _CLIPost

        post.has_cta = _CLIPost._detect_cta(post_update.content)

        # Bug #248: keep the `no_cta` Quality Gate flag in sync with the edited
        # content. Previously only `has_cta` was recomputed here — `flags` (what the
        # Quality Gate actually displays) was left stale until a full "Regenerate all
        # flagged" re-ran QA, so editing a post to add a CTA never cleared its badge.
        current_flags = list(post.flags) if post.flags else []
        if post.has_cta:
            current_flags = [f for f in current_flags if f != "no_cta"]
        elif "no_cta" not in current_flags:
            current_flags.append("no_cta")
        post.flags = current_flags or None

    # Operator override: clear flags and force approved status so a human
    # judgment call can bypass automatic validation results.
    if post_update.approve_override:
        post.status = "approved"
        post.flags = None
        logger.info(f"Post {post.id} manually approved by {current_user.email} (override)")

    # Commit changes
    db.commit()
    db.refresh(post)

    return PostResponse.model_validate(post)
