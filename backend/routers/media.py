"""
Phase 12 — Media Generation API (P12.1 backbone).

Start a media pipeline (talking-head / cinematic / audio), track async jobs and
their produced assets, and run the poll worker. All read/write endpoints are
scoped to the authenticated user; `process-due` is superuser-gated (called by a
scheduled worker with an admin token). Webhooks are HMAC-verified, not tied to a
user session.

Everything runs in `MEDIA_DRY_RUN` for the backbone: no real provider spend.
"""

import json
import logging
from datetime import datetime
from typing import List, Optional, Tuple, Union

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth_dependency import get_current_user, require_superuser
from backend.models.media import MediaAsset, MediaJob
from backend.services import request_records
from backend.services.media import availability, cost, image_posts, orchestrator, visuals
from backend.services.media.providers import dry_run_enabled
from backend.services.media.storage import StorageError, StubStorage, get_storage, signed_url_for

logger = logging.getLogger(__name__)

_STORAGE_UNAVAILABLE = "This file is temporarily unavailable. Please try again shortly."

router = APIRouter(prefix="/api/media", tags=["Media Generation"])

#: Shown instead of a link when storage is the dry-run stub (nothing was ever stored).
DRY_RUN_NO_FILE = (
    "Dry run: no file was produced. Real, downloadable files are created once the media "
    "providers are configured on this workspace."
)


def _servable_url(key: str) -> str:
    """A signed URL for ``key``, or HTTP 409 when storage is the dry-run stub (no file exists)."""
    if isinstance(get_storage(), StubStorage):
        raise HTTPException(status_code=409, detail=DRY_RUN_NO_FILE)
    return signed_url_for(key)


# ── Schemas ───────────────────────────────────────────────────────────────────


class GenerateRequest(BaseModel):
    pipeline: Optional[str] = Field(
        None,
        description="talking_head | cinematic | audio_only (or use `kind` for a standalone op)",
    )
    # Standalone audio op alias: audio_clean | audio_master | dub. Maps to the
    # single-op pipeline of the same name; spec carries source_asset_id / source_url.
    kind: Optional[str] = None
    spec: dict = Field(
        default_factory=dict, description="Provider inputs (script, prompt, source_asset_id…)"
    )
    project_id: Optional[str] = None
    client_id: Optional[str] = None
    # A pipeline is only submitted (spend committed) when confirm=true; otherwise
    # the endpoint returns the cost estimate for the caller to approve.
    confirm: bool = False
    # BUGS #308: reuse the same key when retrying (or double-clicking) one confirm; the
    # first run comes back and nothing is started or billed twice. Scoped per user.
    idempotency_key: Optional[str] = Field(
        None, min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$"
    )
    model_config = ConfigDict(extra="forbid")


class AssetOut(BaseModel):
    id: str
    kind: str
    url: str
    duration_s: Optional[int] = None
    mime: Optional[str] = None
    model_config = ConfigDict(from_attributes=True)


class JobOut(BaseModel):
    id: str
    pipeline: Optional[str] = None
    pipeline_run_id: Optional[str] = None
    stage_index: int
    parent_job_id: Optional[str] = None
    kind: str
    provider: str
    status: str
    external_id: Optional[str] = None
    output_asset_id: Optional[str] = None
    cost_cents: int
    error_message: Optional[str] = None
    retry_count: int
    created_at: Optional[datetime] = None
    model_config = ConfigDict(from_attributes=True)


class JobDetail(JobOut):
    assets: List[AssetOut] = []


class AssembleRequest(BaseModel):
    asset_ids: List[str] = Field(..., min_length=1)
    mux_audio: Optional[str] = None
    model_config = ConfigDict(extra="forbid")


class VisualPromptsRequest(BaseModel):
    post_ids: List[str] = Field(..., min_length=1, max_length=visuals.MAX_BATCH)
    model_config = ConfigDict(extra="forbid")


class VisualItemIn(BaseModel):
    post_id: str = Field(..., min_length=1)
    prompt: str = Field(..., max_length=visuals.MAX_PROMPT_CHARS)
    model_config = ConfigDict(extra="forbid")

    @field_validator("prompt")
    @classmethod
    def _prompt_not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("prompt must not be empty")
        return v


class VisualsRequest(BaseModel):
    items: List[VisualItemIn] = Field(..., min_length=1, max_length=visuals.MAX_BATCH)
    # Estimate first (confirm=false); credits are only charged on confirm=true.
    confirm: bool = False
    # Reuse the same key when retrying a confirm: the original batch comes back and
    # nothing is charged twice. Scoped per user.
    idempotency_key: Optional[str] = Field(
        None, min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$"
    )
    model_config = ConfigDict(extra="forbid")


# ── Pipelines & estimation ────────────────────────────────────────────────────


@router.get("/pipelines")
def list_pipelines(current_user=Depends(get_current_user)):
    """The pipelines this subsystem knows, their provider chains, and availability.

    Cinematic is a fan-in DAG built per request; a representative 1-clip shape is
    shown here for discovery. ``availability`` says, per pipeline, whether this
    instance can run it (MEDIA-WIZARD-01). Superusers also see which environment
    variable is missing; everyone else gets a generic reason.
    """
    pipelines = {
        name: [{"kind": kind.value, "provider": provider} for kind, provider in stages]
        for name, stages in orchestrator.PIPELINES.items()
    }
    sample = orchestrator._build_cinematic({"scenes": ["scene"], "script": "voiceover"})
    pipelines["cinematic"] = [{"kind": s.kind.value, "provider": s.provider} for s in sample]
    return {
        "pipelines": pipelines,
        "availability": availability.availability_for(bool(current_user.is_superuser)),
        "image_credits": availability.IMAGE_CREDITS,
        # True when MEDIA_DRY_RUN stubs every provider: nothing real is rendered or billed.
        "dry_run": dry_run_enabled(),
        # Longest voiceover/talking-head script accepted (characters).
        "max_script_chars": orchestrator.MAX_SCRIPT_CHARS,
    }


# ── Generate ──────────────────────────────────────────────────────────────────


@router.post("/generate")
def generate(
    body: GenerateRequest,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """Estimate (confirm=false) or start (confirm=true) a media pipeline.

    Returns the cost estimate first; the caller must resend with `confirm=true`
    to actually spend. Over-budget submissions fail closed with HTTP 402.
    """
    pipeline = body.pipeline or body.kind
    if not pipeline:
        raise HTTPException(status_code=400, detail="Provide a 'pipeline' or a standalone 'kind'")

    # Strip reserved internal orchestration fields from untrusted input. `_`-prefixed
    # keys (`_source_key`, `_source_url`, `_depends_on`, …) are set by the orchestrator
    # itself; letting a caller inject them would bypass ownership checks and the SSRF
    # guard (e.g. a hand-set `_source_url`). Callers only supply real inputs.
    inbound = {k: v for k, v in (body.spec or {}).items() if not k.startswith("_")}

    # Resolve the source first (validates ownership + derives real duration) so the
    # estimate a caller confirms against reflects the actual source length, not a
    # fixed default. Idempotent — submit re-runs it harmlessly.
    try:
        orchestrator.validate_script_length(inbound)
        spec = orchestrator.resolve_source(db, current_user.id, pipeline, inbound)
        est = orchestrator.estimate_pipeline(pipeline, spec)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    if not body.confirm:
        return {"estimate": est, "confirmed": False}

    # Images cost credits and are charged only by POST /visuals (MEDIA-WIZARD-01);
    # this endpoint charges none, so it must not start image jobs.
    if pipeline == visuals.PIPELINE:
        raise HTTPException(
            status_code=400,
            detail=(
                "Images are made from a post: use Add visual in Content Review, or the "
                "Visuals step of the content wizard."
            ),
        )

    # Refuse before any job exists when a stage this request would run can't run
    # here: the provider would only fail later, after earlier stages spent.
    if not availability.is_available(pipeline, spec):
        raise HTTPException(
            status_code=400,
            detail=f"This media type isn't available: {availability.GENERIC_REASON}.",
        )

    key = body.idempotency_key
    record_id: Optional[str] = None
    attempt: Optional[datetime] = None
    if key:
        replay = _claim_generate(db, current_user.id, key, pipeline, inbound, body)
        if isinstance(replay, MediaJob):
            return {
                "estimate": est,
                "confirmed": True,
                "replayed": True,
                "root_job": JobOut.model_validate(replay),
            }
        record_id, attempt = replay

    # The claim is completed in the same commit that creates the jobs (submit_pipeline).
    # Releasing it below only affects a still-in-progress claim, i.e. a failure before
    # that commit; once jobs exist the record is completed and a release is a no-op, so
    # a same-key retry replays the run instead of starting (and billing) a second one.
    claim = (record_id, attempt) if record_id is not None else None
    try:
        root = orchestrator.submit_pipeline(
            db,
            current_user.id,
            pipeline=pipeline,
            spec=spec,
            client_id=body.client_id,
            project_id=body.project_id,
            claim=claim,
        )
    except request_records.ClaimLost as e:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(e))
    except cost.BudgetExceededError as e:
        _release_generate(db, record_id, attempt)
        raise HTTPException(status_code=402, detail=str(e))
    except ValueError as e:
        _release_generate(db, record_id, attempt)
        raise HTTPException(status_code=400, detail=str(e))
    except Exception:
        _release_generate(db, record_id, attempt)
        raise
    return {"estimate": est, "confirmed": True, "root_job": JobOut.model_validate(root)}


#: ``request_records`` scope for an idempotent media generate.
GENERATE_SCOPE = "media_generate"


def _claim_generate(
    db: Session, user_id: str, key: str, pipeline: str, inbound: dict, body: GenerateRequest
) -> Union[MediaJob, Tuple[str, Optional[datetime]]]:
    """Claim the confirm's key before any job exists (BUGS #308).

    Returns the earlier run's root ``MediaJob`` when this key already started one (a retry
    or a second click), else ``(record_id, attempt)`` for the caller to complete or release.
    409 while the first request is still being processed.
    """
    req_hash = request_records.request_hash(
        {
            "pipeline": pipeline,
            "spec": inbound,
            "client_id": body.client_id,
            "project_id": body.project_id,
        }
    )
    rid = request_records.record_id(user_id, GENERATE_SCOPE, key)
    for _ in range(2):  # the second pass follows releasing a run that no longer exists
        try:
            existing, attempt = request_records.claim_attempt(
                db, user_id=user_id, scope=GENERATE_SCOPE, key=key, req_hash=req_hash
            )
        except request_records.InProgress as e:
            raise HTTPException(status_code=409, detail=str(e))
        if existing is None:
            return rid, attempt
        if existing.request_hash != req_hash:
            raise HTTPException(
                status_code=409, detail="That idempotency key was already used for another request"
            )
        root = (
            db.query(MediaJob)
            .filter(MediaJob.id == existing.result_ref, MediaJob.user_id == user_id)
            .first()
        )
        if root is not None:
            return root
        request_records.release_completed(db, rid, observed=existing.created_at)  # type: ignore[arg-type]
    raise HTTPException(status_code=409, detail="This request is already being processed")


def _release_generate(db: Session, record_id: Optional[str], attempt: Optional[datetime]) -> None:
    """Mark a refused/failed start's claim failed so the key can be retried."""
    if record_id is None:
        return
    try:
        request_records.fail(db, record_id, attempt=attempt)
    except Exception:  # the original error is re-raised; the claim goes stale on its own
        logger.exception("Could not release media generate claim %s", record_id)


# ── Visuals for posts (MEDIA-WIZARD-01) ───────────────────────────────────────


@router.post("/visuals/prompts")
def visual_prompts(
    body: VisualPromptsRequest,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """Draft one editable image prompt per post. Spends tokens, never credits."""
    try:
        return {"prompts": visuals.write_prompts(db, current_user, body.post_ids)}
    except visuals.VisualsError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)


@router.post("/visuals")
def create_visuals(
    body: VisualsRequest,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """Estimate (confirm=false) or charge and start (confirm=true) one image per post.

    402 when credits or the media budget fall short; nothing is created then.
    """
    items = [visuals.VisualItem(post_id=i.post_id, prompt=i.prompt) for i in body.items]
    try:
        if not body.confirm:
            visuals.owned_posts(db, current_user, [i.post_id for i in items])
            return {**visuals.estimate(items), "confirmed": False}
        result = visuals.submit_visuals(
            db, current_user, items, idempotency_key=body.idempotency_key
        )
    except visuals.VisualsError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)
    return {**result, "confirmed": True}


class ImagePostsRequest(BaseModel):
    """MEDIA-WIZARD-02: N image posts for a project, captions optional."""

    project_id: str = Field(..., min_length=1)
    count: int = Field(..., ge=1, le=image_posts.MAX_IMAGE_POSTS)
    captions: bool = False
    topics: List[str] = Field(default_factory=list, max_length=image_posts.MAX_IMAGE_POSTS)
    confirm: bool = False
    idempotency_key: Optional[str] = Field(
        None, min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$"
    )
    # "Create it again": skip the 10-minute duplicate window (MEDIA-FOLLOWUPS C).
    allow_duplicate: bool = False

    @field_validator("topics")
    @classmethod
    def _topic_length(cls, v: List[str]) -> List[str]:
        if any(len(t) > image_posts.MAX_TOPIC_CHARS for t in v):
            raise ValueError(f"Topics are at most {image_posts.MAX_TOPIC_CHARS} characters")
        return v


@router.post("/image-posts")
def create_image_posts(
    body: ImagePostsRequest,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """Estimate (confirm=false) or write and save (confirm=true) image posts.

    Captions, when asked for, are charged at the microblog rate; the images are
    made (and charged) later in the Visuals step. 402 when credits fall short;
    nothing is created then. 409 while the same request is being processed, and
    409 with ``duplicate_of`` (the earlier run id) when an identical batch was
    just made under another key, unless ``allow_duplicate``.
    """
    try:
        if not body.confirm:
            image_posts.owned_project(db, current_user, body.project_id)
            return image_posts.estimate(body.count, body.captions)
        return image_posts.create_image_posts(
            db,
            current_user,
            body.project_id,
            body.count,
            body.captions,
            body.topics,
            idempotency_key=body.idempotency_key,
            allow_duplicate=body.allow_duplicate,
        )
    except request_records.InProgress as e:
        raise HTTPException(status_code=409, detail=str(e))
    except request_records.Duplicate as e:
        return JSONResponse(
            status_code=409, content={"detail": str(e), "duplicate_of": e.result_ref}
        )
    except visuals.VisualsError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)


@router.get("/visuals")
def get_visuals(
    post_ids: str,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """Per post: the chosen visual and the caller's image jobs with thumbnails.

    ``post_ids`` is comma-separated (at most MAX_BATCH).
    """
    ids = [p for p in (x.strip() for x in post_ids.split(",")) if p]
    if not ids or len(ids) > visuals.MAX_BATCH:
        raise HTTPException(status_code=422, detail=f"Give 1-{visuals.MAX_BATCH} post ids")
    try:
        return {"posts": visuals.visual_status(db, current_user, ids)}
    except visuals.VisualsError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)


# ── Jobs ──────────────────────────────────────────────────────────────────────


@router.get("/jobs", response_model=List[JobOut])
def list_jobs(
    status: Optional[str] = None,
    pipeline: Optional[str] = None,
    run_id: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    q = db.query(MediaJob).filter(MediaJob.user_id == current_user.id)
    if status:
        q = q.filter(MediaJob.status == status)
    if pipeline:
        q = q.filter(MediaJob.pipeline == pipeline)
    if run_id:
        q = q.filter(MediaJob.pipeline_run_id == run_id)
    # Ascending by stage so a run reads in pipeline order.
    return q.order_by(MediaJob.stage_index.asc(), MediaJob.created_at.asc()).limit(200).all()


def _owned_job(db: Session, job_id: str, user_id: str) -> MediaJob:
    job = db.query(MediaJob).filter(MediaJob.id == job_id, MediaJob.user_id == user_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Media job not found")
    return job


@router.get("/jobs/{job_id}", response_model=JobDetail)
def get_job(
    job_id: str,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    job = _owned_job(db, job_id, current_user.id)
    assets = db.query(MediaAsset).filter(MediaAsset.job_id == job.id).all()
    detail = JobDetail.model_validate(job)
    detail.assets = [AssetOut.model_validate(a) for a in assets]
    return detail


@router.post("/jobs/{job_id}/cancel", response_model=JobOut)
def cancel_job(
    job_id: str,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """Cancel one stage + its downstream dependents. To stop a whole cinematic run
    (its parallel clip/VO roots), use POST /runs/{run_id}/cancel."""
    job = _owned_job(db, job_id, current_user.id)
    if job.status in ("done", "failed", "canceled"):
        raise HTTPException(status_code=409, detail=f"Job already {job.status}")
    return orchestrator.cancel_job(db, job)


@router.post("/runs/{run_id}/cancel")
def cancel_run(
    run_id: str,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """Cancel every non-terminal stage of a pipeline run (the explicit stop-the-run
    action). Owner-scoped; 404 if the run has no jobs owned by the caller."""
    owns = (
        db.query(MediaJob)
        .filter(MediaJob.pipeline_run_id == run_id, MediaJob.user_id == current_user.id)
        .first()
    )
    if not owns:
        raise HTTPException(status_code=404, detail="Run not found")
    canceled = orchestrator.cancel_run(db, run_id, current_user.id)
    return {"run_id": run_id, "canceled": canceled}


@router.post("/runs/{run_id}/retry")
def retry_run(
    run_id: str,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """Re-run the failed or canceled stages of a pipeline run (owner only).

    Stages that finished are kept. 404 for an unknown/foreign run, 409 while any stage is
    still active (so a double click can't start a second copy), 400 for runs that charged
    credits (images) or have nothing to retry, 402 when over budget.
    """
    try:
        retried = orchestrator.retry_run(db, run_id, current_user.id)
    except LookupError:
        raise HTTPException(status_code=404, detail="Run not found")
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except cost.BudgetExceededError as e:
        raise HTTPException(status_code=402, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"run_id": run_id, "retried": retried}


# ── Asset download ────────────────────────────────────────────────────────────


@router.get("/assets/{asset_id}/download")
def download_asset(
    asset_id: str,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """Redirect to a short-lived signed URL for a produced asset (owner only).

    Assets live in object storage under a durable key; we never expose a permanent
    public link — each download mints a fresh time-limited signed URL.
    """
    asset = (
        db.query(MediaAsset)
        .filter(MediaAsset.id == asset_id, MediaAsset.user_id == current_user.id)
        .first()
    )
    if not asset:
        raise HTTPException(status_code=404, detail="Asset not found")
    try:
        url = _servable_url(asset.url)
    except StorageError:
        logger.exception("Media asset %s could not be served", asset_id)
        raise HTTPException(status_code=502, detail=_STORAGE_UNAVAILABLE)
    return RedirectResponse(url)


@router.get("/assets/{asset_id}/url")
def asset_signed_url(
    asset_id: str,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """Return a fresh signed URL as JSON (owner only). For SPA/browser use, where an
    `<a href>` to the 302 /download endpoint can't carry the auth header."""
    asset = (
        db.query(MediaAsset)
        .filter(MediaAsset.id == asset_id, MediaAsset.user_id == current_user.id)
        .first()
    )
    if not asset:
        raise HTTPException(status_code=404, detail="Asset not found")
    try:
        return {"url": _servable_url(asset.url)}
    except StorageError:
        logger.exception("Media asset %s could not be served", asset_id)
        raise HTTPException(status_code=502, detail=_STORAGE_UNAVAILABLE)


# ── Assemble ──────────────────────────────────────────────────────────────────


@router.post("/assemble", response_model=AssetOut, status_code=201)
def assemble(
    body: AssembleRequest,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    try:
        asset = orchestrator.assemble(db, current_user.id, body.asset_ids, mux_audio=body.mux_audio)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except NotImplementedError:
        logger.exception("Media assemble: not implemented for this configuration")
        raise HTTPException(status_code=501, detail="This media type isn't supported yet.")
    return asset


# ── Webhooks (async provider callbacks) ───────────────────────────────────────


@router.post("/webhooks/{provider}")
async def webhook(
    provider: str,
    request: Request,
    db: Session = Depends(get_db),
):
    """Ingest a signed provider completion callback (HMAC-verified)."""
    raw = await request.body()
    signature = request.headers.get("X-Media-Signature")
    if not orchestrator.verify_webhook_signature(raw, signature):
        raise HTTPException(status_code=401, detail="Invalid webhook signature")
    try:
        payload = json.loads(raw or b"{}")
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail="Invalid JSON payload")
    job = orchestrator.ingest_webhook(db, provider, payload, dict(request.headers))
    return {"accepted": job is not None, "job_id": job.id if job else None}


# ── Worker ────────────────────────────────────────────────────────────────────


@router.post("/process-due")
def process_due(
    limit: int = 25,
    db: Session = Depends(get_db),
    current_user=Depends(require_superuser),
):
    """Advance in-flight media jobs + retry recent failures. Call ~every minute
    from a scheduled worker (Render Cron Job) authenticated as an admin."""
    return orchestrator.process_due(db, limit=min(limit, 100))
