"""MEDIA-WIZARD-01: images for posts (prompts, submit + charge, refund, progress).

Flow: ``write_prompts`` drafts one editable image prompt per post with Claude (no
credits). ``submit_visuals`` creates one ``gen_image`` job per post, charges
``IMAGE_CREDITS`` each in the same commit, then submits them. ``refund_failed_visuals``
returns the credits of any job that can no longer produce an image, exactly once.

Ownership: every post must be visible through ``filter_user_posts`` (the
project/team rule the posts router uses). Anything else is a 404 that names no post.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, cast

from sqlalchemy import and_, or_, update
from sqlalchemy.orm import Session

from backend.middleware.authorization import filter_user_posts
from backend.models import Project
from backend.models.media import MediaAsset, MediaJob
from backend.models.post import Post
from backend.services import credit_service
from backend.services.media import availability, cost, orchestrator
from backend.services.media.providers import MediaKind
from backend.services.media.storage import StorageError, signed_url_for

logger = logging.getLogger(__name__)

PIPELINE = "gen_image"
PROVIDER = "flux"
MAX_BATCH = 30
MAX_PROMPT_CHARS = 1500
REFERENCE_TYPE = "media_visuals"

# Flux wants multiples of 32. Square by default; wide for link-card platforms,
# tall for pin/story-shaped ones. Code decides the size, never the model.
SIZE_BY_PLATFORM: Dict[str, tuple[int, int]] = {
    "linkedin": (1024, 1024),
    "facebook": (1024, 1024),
    "instagram": (1024, 1024),
    "threads": (1024, 1024),
    "twitter": (1344, 768),
    "x": (1344, 768),
    "bluesky": (1344, 768),
    "blog": (1344, 768),
    "pinterest": (768, 1344),
}
DEFAULT_SIZE = (1024, 1024)


class VisualsError(Exception):
    """A request the API should refuse; carries the HTTP status to use."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@dataclass(frozen=True)
class VisualItem:
    """One image to generate: which post, from which prompt."""

    post_id: str
    prompt: str


def size_for(platform: Optional[str]) -> tuple[int, int]:
    """Image size for a post's platform (square when unknown)."""
    return SIZE_BY_PLATFORM.get((platform or "").strip().lower(), DEFAULT_SIZE)


def _require_images_available() -> None:
    if not availability.is_available(PIPELINE):
        raise VisualsError(400, f"Image generation isn't available: {availability.GENERIC_REASON}.")


def owned_posts(db: Session, user: Any, post_ids: Sequence[str]) -> List[Post]:
    """The caller's posts, in request order (duplicates collapsed).

    Raises VisualsError(404) if any id is missing, deleted or not the caller's.
    """
    wanted = list(dict.fromkeys(post_ids))
    if not wanted:
        raise VisualsError(400, "No posts given")
    rows = filter_user_posts(db, user).filter(Post.id.in_(wanted), Post.is_deleted.is_(False)).all()
    by_id = {cast(str, p.id): p for p in rows}
    if len(by_id) != len(wanted):
        raise VisualsError(404, "Post not found")
    return [by_id[i] for i in wanted]


def _client_ids(db: Session, posts: Sequence[Post]) -> Dict[str, Optional[str]]:
    """project_id → client_id for the given posts."""
    project_ids = {cast(str, p.project_id) for p in posts}
    rows = db.query(Project.id, Project.client_id).filter(Project.id.in_(project_ids)).all()
    return {cast(str, pid): cast(Optional[str], cid) for pid, cid in rows}


# ── Step 3: prompts ───────────────────────────────────────────────────────────

_SYSTEM = (
    "You write prompts for an image model that illustrates social media posts. "
    "For each post, write one vivid, concrete prompt (40-90 words) describing a "
    "photograph or illustration that fits the post and the brand. Rules: no text, "
    "no words, no letters, no logos, no watermarks in the image; no real people's "
    "names or likenesses; describe subject, setting, composition, lighting and "
    "style. Answer with JSON only, exactly: "
    '{"prompts": [{"post_id": "...", "prompt": "..."}]} with one entry per post.'
)


def _prompt_client():
    """The Anthropic client for prompt writing (patched in tests)."""
    from src.utils.anthropic_client import get_default_client

    return get_default_client()


def _brand_context(db: Session, client_id: Optional[str]) -> str:
    """Short brand/voice/archetype context for a client (empty when none)."""
    if not client_id:
        return ""
    from backend.services.research_context_builder import (
        build_research_context,
        get_brand_archetype_from_research,
    )

    parts: List[str] = []
    try:
        archetype = get_brand_archetype_from_research(db, client_id)
        if archetype:
            parts.append(f"Brand archetype: {archetype}")
        ctx = build_research_context(db, client_id)
        text = (ctx.get("formatted_text") or "").strip()
        if text:
            parts.append(text[:2000])
    except Exception as e:  # noqa: BLE001 — context is a nice-to-have, never fatal
        logger.warning("visual prompts: brand context unavailable for %s: %s", client_id, e)
    return "\n".join(parts)


def _parse_prompts(raw: str) -> Dict[str, str]:
    """Map post_id → prompt from the model's JSON (tolerates a fenced block)."""
    text = (raw or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text[text.find("{") :]
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise VisualsError(502, "The prompt writer returned an unreadable answer; try again.")
    try:
        data = json.loads(text[start : end + 1])
    except ValueError:
        raise VisualsError(502, "The prompt writer returned an unreadable answer; try again.")
    out: Dict[str, str] = {}
    for entry in data.get("prompts") or []:
        if isinstance(entry, dict) and entry.get("post_id") and entry.get("prompt"):
            out[str(entry["post_id"])] = str(entry["prompt"]).strip()[:MAX_PROMPT_CHARS]
    return out


def _fallback_prompt(post: Post) -> str:
    first = (cast(Optional[str], post.content) or "").strip().split("\n", 1)[0][:200]
    if not first:  # an image post without a caption (MEDIA-WIZARD-02)
        first = "the brand's everyday work"
    return (
        f"A clean, professional editorial photograph that illustrates: {first}. "
        "Natural light, shallow depth of field, no text or logos."
    )


def write_prompts(db: Session, user: Any, post_ids: Sequence[str]) -> List[Dict[str, Any]]:
    """One editable image prompt per post. Spends tokens, never credits.

    One Claude call per client among the posts (normally one). A post the model
    skipped gets a plain fallback prompt rather than failing the batch. An image
    post's prompt was written with it (MEDIA-WIZARD-02) and is returned as is.
    """
    _require_images_available()
    posts = owned_posts(db, user, post_ids)
    prompts: Dict[str, str] = {
        cast(str, p.id): cast(str, p.image_prompt)
        for p in posts
        if (cast(Optional[str], p.image_prompt) or "").strip()
    }
    to_write = [p for p in posts if cast(str, p.id) not in prompts]
    clients = _client_ids(db, to_write) if to_write else {}
    groups: Dict[Optional[str], List[Post]] = {}
    for p in to_write:
        groups.setdefault(clients.get(cast(str, p.project_id)), []).append(p)

    llm = _prompt_client()
    for client_id, group in groups.items():
        payload = [
            {
                "post_id": cast(str, p.id),
                "platform": cast(Optional[str], p.target_platform) or "social",
                "text": (cast(Optional[str], p.content) or "")[:1200],
            }
            for p in group
        ]
        brand = _brand_context(db, client_id)
        content = (
            (f"BRAND CONTEXT:\n{brand}\n\n" if brand else "") + "POSTS_JSON:" + json.dumps(payload)
        )
        raw = llm.create_message(
            messages=[{"role": "user", "content": content}],
            system=_SYSTEM,
            max_tokens=4000,
            temperature=0.7,
            use_cache=False,
            project_id=cast(str, group[0].project_id),
            operation="visual_prompts",
        )
        prompts.update(_parse_prompts(raw))

    out = []
    for p in posts:
        w, h = size_for(cast(Optional[str], p.target_platform))
        out.append(
            {
                "post_id": cast(str, p.id),
                "platform": cast(Optional[str], p.target_platform),
                "prompt": prompts.get(cast(str, p.id)) or _fallback_prompt(p),
                "width": w,
                "height": h,
            }
        )
    return out


# ── Step 4: estimate, submit, refund ──────────────────────────────────────────


def _image_cost_cents() -> int:
    return cost.estimate_cost(MediaKind.GEN_IMAGE, PROVIDER)


def estimate(items: Sequence[VisualItem]) -> Dict[str, int]:
    """What a batch would cost: images, credits, provider cents."""
    n = len(items)
    return {
        "images": n,
        "credits": n * availability.IMAGE_CREDITS,
        "cost_cents": n * _image_cost_cents(),
    }


def _batch_id(user_id: str, idempotency_key: Optional[str]) -> str:
    """A batch id unique per user: derived from the client's key, else random."""
    if not idempotency_key:
        return str(uuid.uuid4())
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"media-visuals:{user_id}:{idempotency_key}"))


def _reserved_cents(db: Session, user_id: str, client_id: Optional[str]) -> int:
    """Estimated spend of the caller's jobs this month that haven't recorded a cost.

    Jobs still queued/rendering carry cost_cents=0 until they finish, so the
    monthly cap must count them as reserved (Codex review of acc5a63).
    """
    month_start = orchestrator._now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    q = db.query(MediaJob.kind, MediaJob.provider, MediaJob.input_json).filter(
        MediaJob.user_id == user_id,
        MediaJob.created_at >= month_start,
        MediaJob.status.notin_(("done", "failed", "canceled")),
    )
    if client_id:
        q = q.filter(MediaJob.client_id == client_id)
    total = 0
    for kind, provider, input_json in q.all():
        try:
            secs = (json.loads(input_json or "{}") or {}).get("seconds")
            total += cost.estimate_cost(MediaKind(kind), provider, seconds=secs)
        except (ValueError, TypeError):
            total += cost.estimate_cost(MediaKind.GEN_CLIP, provider)
    return total


def _existing_batch(
    db: Session, user_id: str, batch_id: str, items: Sequence[VisualItem]
) -> Optional[Dict[str, Any]]:
    """The result of an earlier confirm with the same idempotency key, if any.

    Raises VisualsError(409) when the key comes back with a different request:
    replaying the old batch would silently drop the new prompts (Codex review of
    d41b44a).
    """
    jobs = (
        db.query(MediaJob)
        .filter(MediaJob.user_id == user_id, MediaJob.pipeline_run_id == batch_id)
        .all()
    )
    if not jobs:
        return None

    def _prompt_of(job: MediaJob) -> str:
        try:
            return str((json.loads(cast(str, job.input_json) or "{}") or {}).get("prompt", ""))
        except ValueError:
            return ""

    original = sorted((cast(str, j.post_id), _prompt_of(j)) for j in jobs)
    requested = sorted((i.post_id, i.prompt) for i in items)
    if original != requested:
        raise VisualsError(
            409, "This retry doesn't match the original request; start a new one instead."
        )
    return {
        "batch_id": batch_id,
        "images": len(jobs),
        "credits": sum(availability.IMAGE_CREDITS for _ in jobs),
        "job_ids": [cast(str, j.id) for j in jobs],
        "replayed": True,
    }


def submit_visuals(
    db: Session,
    user: Any,
    items: Sequence[VisualItem],
    idempotency_key: Optional[str] = None,
) -> Dict[str, Any]:
    """Charge and start one image job per item.

    Order matters: the caller's user row is locked first, which serializes this
    user's submissions (and their credit operations); a repeat of an earlier key
    returns that batch unchanged. Ownership and the budget (counting images still
    rendering) are checked under the lock; the jobs are added uncommitted;
    ``deduct_credits`` then commits them with the debit, so both land or neither
    does. Submission happens after the commit, through ``_submit_job``'s claim;
    any job that can't start is failed for good and refunded by the sweep.
    """
    from backend.models import User

    _require_images_available()
    if not items:
        raise VisualsError(400, "No images requested")
    if len(items) > MAX_BATCH:
        raise VisualsError(400, f"At most {MAX_BATCH} images per batch")
    user_id = cast(str, user.id)
    batch_id = _batch_id(user_id, idempotency_key)

    # A real (no-op) UPDATE, not SELECT FOR UPDATE: SQLite ignores FOR UPDATE, but
    # any UPDATE takes its write lock; on Postgres it row-locks the user. Either
    # way this user's confirms serialize until the debit commits (Codex review of
    # 8bcd2e5).
    db.execute(
        update(User)
        .where(User.id == user_id)
        .values(credit_balance=User.credit_balance)
        .execution_options(synchronize_session=False)
    )
    try:
        replay = _existing_batch(db, user_id, batch_id, items)
    except VisualsError:
        db.rollback()
        raise
    if replay is not None:
        db.rollback()
        return replay

    posts = owned_posts(db, user, [i.post_id for i in items])
    by_id = {cast(str, p.id): p for p in posts}
    clients = _client_ids(db, posts)

    per_image = _image_cost_cents()
    per_client: Dict[Optional[str], int] = {}
    for it in items:
        cid = clients.get(cast(str, by_id[it.post_id].project_id))
        per_client[cid] = per_client.get(cid, 0) + per_image
    try:
        for cid, cents in per_client.items():
            cost.enforce_budget(
                db, user_id, cid, cents, reserved_cents=_reserved_cents(db, user_id, cid)
            )
    except cost.BudgetExceededError as e:
        db.rollback()
        raise VisualsError(402, str(e))

    jobs: List[MediaJob] = []
    for it in items:
        post = by_id[it.post_id]
        w, h = size_for(cast(Optional[str], post.target_platform))
        job = MediaJob(
            id=str(uuid.uuid4()),
            user_id=user.id,
            client_id=clients.get(cast(str, post.project_id)),
            project_id=post.project_id,
            post_id=post.id,
            pipeline=PIPELINE,
            # The batch is the run: cancel_job still stops one image (no deps between
            # them); cancel_run stops the batch; the id also makes retries idempotent.
            pipeline_run_id=batch_id,
            stage_index=0,
            kind=MediaKind.GEN_IMAGE.value,
            provider=PROVIDER,
            status="queued",
            input_json=json.dumps({"prompt": it.prompt, "width": w, "height": h}),
            cost_cents=0,
            retry_count=0,
            credits_charged=availability.IMAGE_CREDITS,
        )
        db.add(job)
        jobs.append(job)

    total = len(items) * availability.IMAGE_CREDITS
    try:
        credit_service.deduct_credits(
            db,
            user_id,
            total,
            description=f"Images for {len(items)} post(s)",
            reference_id=batch_id,
            reference_type=REFERENCE_TYPE,
        )
    except credit_service.InsufficientCreditsError as e:
        db.rollback()
        raise VisualsError(402, str(e))
    except credit_service.CreditPoolBusyError as e:
        db.rollback()
        raise VisualsError(503, str(e))
    except Exception:
        db.rollback()
        raise

    for job in jobs:
        try:
            orchestrator._submit_job(db, job)
        except Exception as e:  # noqa: BLE001 — one bad submit must not strand the rest
            db.rollback()
            logger.warning("visual job %s failed to submit: %s", job.id, e)
            fresh = db.get(MediaJob, job.id)
            if fresh is not None and fresh.status in ("queued", "submitting"):
                orchestrator._mark_failed(db, fresh, "Could not start this image.", terminal=True)
    refund_failed_visuals(db)

    return {
        "batch_id": batch_id,
        "images": len(items),
        "credits": total,
        "job_ids": [cast(str, j.id) for j in jobs],
    }


def _refundable_filter():
    """Jobs holding credits that can no longer produce an image.

    Canceled, or failed with no retry left: retries exhausted, or aged past the
    retry horizon. This is exactly the complement of process_due's retry test, so
    the sweep never refunds a job the worker may still retry.
    """
    horizon = orchestrator._now() - orchestrator.RETRY_HORIZON
    return and_(
        MediaJob.credits_charged > 0,
        or_(
            MediaJob.status == "canceled",
            and_(
                MediaJob.status == "failed",
                or_(
                    MediaJob.retry_count >= orchestrator.MAX_RETRIES,
                    MediaJob.created_at < horizon,
                ),
            ),
        ),
    )


def refund_failed_visuals(db: Session, limit: int = 200) -> int:
    """Refund every refundable job once. Returns how many were refunded.

    Per job: a conditional UPDATE zeroes ``credits_charged`` (only one worker can
    win it), then ``refund_credits`` grants the credits back and commits both. If
    the refund fails, the rollback restores ``credits_charged`` for the next sweep.
    On Postgres the UPDATE re-checks its WHERE after any row lock is released, so a
    job the worker re-queued meanwhile is skipped.
    """
    candidates = (
        db.query(MediaJob.id, MediaJob.user_id, MediaJob.credits_charged)
        .filter(_refundable_filter())
        .limit(limit)
        .all()
    )
    refunded = sum(1 for row in candidates if _refund_one(db, *row))
    if refunded:
        db.expire_all()
    return refunded


def _refund_one(db: Session, job_id: str, user_id: str, amount: int) -> bool:
    """Refund one job if this caller wins the conditional UPDATE. True if refunded."""
    try:
        res = db.execute(
            update(MediaJob)
            .where(MediaJob.id == job_id, _refundable_filter())
            .values(credits_charged=0)
            .execution_options(synchronize_session=False)
        )
        if getattr(res, "rowcount", 0) != 1:
            db.rollback()
            return False
        credit_service.refund_credits(
            db,
            user_id,
            int(amount),
            description="Refund: image could not be generated",
            reference_id=job_id,
            reference_type=REFERENCE_TYPE,
        )
        return True
    except Exception as e:  # noqa: BLE001 — retry next sweep
        db.rollback()
        logger.error("visual refund for job %s failed (will retry): %s", job_id, e)
        return False


# ── Step 5 support: progress per post ─────────────────────────────────────────


def _signed(asset: Optional[MediaAsset]) -> Optional[str]:
    if asset is None:
        return None
    try:
        return signed_url_for(cast(str, asset.url))
    except StorageError as e:
        logger.warning("visual thumbnail unsigned for asset %s: %s", asset.id, e)
        return None


def visual_status(db: Session, user: Any, post_ids: Sequence[str]) -> List[Dict[str, Any]]:
    """Per post: its chosen visual and every image job the caller ran for it."""
    posts = owned_posts(db, user, post_ids)
    ids = [cast(str, p.id) for p in posts]
    jobs = (
        db.query(MediaJob)
        .filter(
            MediaJob.user_id == user.id,
            MediaJob.post_id.in_(ids),
            MediaJob.kind == MediaKind.GEN_IMAGE.value,
        )
        .order_by(MediaJob.created_at.desc())
        .all()
    )
    asset_ids = {cast(str, j.output_asset_id) for j in jobs if j.output_asset_id}
    asset_ids |= {cast(str, p.media_asset_id) for p in posts if p.media_asset_id}
    assets = {
        cast(str, a.id): a for a in db.query(MediaAsset).filter(MediaAsset.id.in_(asset_ids)).all()
    }
    out = []
    for p in posts:
        mine = [j for j in jobs if j.post_id == p.id]
        out.append(
            {
                "post_id": cast(str, p.id),
                "media_asset_id": cast(Optional[str], p.media_asset_id),
                "visual_url": _signed(assets.get(cast(str, p.media_asset_id or ""))),
                "jobs": [
                    {
                        "id": cast(str, j.id),
                        "status": cast(str, j.status),
                        "asset_id": cast(Optional[str], j.output_asset_id),
                        "thumbnail_url": _signed(assets.get(cast(str, j.output_asset_id or ""))),
                        "error": cast(Optional[str], j.error_message),
                    }
                    for j in mine
                ],
            }
        )
    return out
