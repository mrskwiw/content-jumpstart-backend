"""MEDIA-WIZARD-02: image posts, a post type whose content is an image.

``create_image_posts`` writes N image posts for a project in one Claude call: an
image prompt each (free, as in MEDIA-WIZARD-01) and, when asked, a microblog-length
caption each, charged at the social-post ("microblog") rate. The images themselves
are made later in the Visuals step, at ``availability.IMAGE_CREDITS`` each.

Atomicity: Claude is called first, before any row or charge exists. The batch
``Run``, its posts and the caption debit are then committed together by
``deduct_credits`` (or one plain commit when nothing is charged), so either all of
them land or none do and there is nothing to refund.

The batch is stored as a ``Run`` with status ``succeeded``. That status is never in
``ACTIVE_RUN_STATUSES``, so the generation reconciler never touches it. Its id is
derived from the caller's idempotency key, which makes a retried confirm replay the
first result instead of writing and charging twice.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, NamedTuple, Optional, Sequence, Union, cast

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.middleware.authorization import filter_user_projects
from backend.models import Project, Run
from backend.models.post import Post
from backend.pricing.credit_pricing import get_content_cost
from backend.services import credit_service, request_records
from backend.services.media import availability, visuals
from backend.services.media.visuals import VisualsError

logger = logging.getLogger(__name__)

POST_FORMAT = "image"
TEMPLATE_NAME = "Image post"
MAX_IMAGE_POSTS = 30
MAX_TOPIC_CHARS = 200
MAX_CAPTION_CHARS = 250
REFERENCE_TYPE = "image_post_captions"
SCOPE = "image_posts"  # request_records scope
_LOG_PREFIX = "Image posts: "


def caption_credits() -> int:
    """Credits per AI caption: the microblog (social post) rate (user decision D3)."""
    return get_content_cost("social_post")


def estimate(count: int, captions: bool) -> Dict[str, int]:
    """What N image posts cost: captions now, images later in the Visuals step."""
    return {
        "image_posts": count,
        "caption_credits": count * caption_credits() if captions else 0,
        "image_credits": count * availability.IMAGE_CREDITS,
    }


def owned_project(db: Session, user: Any, project_id: str) -> Project:
    """The caller's project (team-scoped like the projects router), else 404."""
    project = filter_user_projects(db, user).filter(Project.id == project_id).first()
    if project is None:
        raise VisualsError(404, "Project not found")
    return cast(Project, project)


_SYSTEM = (
    "You plan image posts for social media: posts whose main content is a single "
    "image. For each post, write one vivid, concrete prompt (40-90 words) for an "
    "image model, describing a photograph or illustration that fits the brand; give "
    "the posts variety (subjects, settings, compositions). Image rules: no text, no "
    "words, no letters, no logos, no watermarks; no real people's names or "
    "likenesses. When captions are requested, also write a caption for each image "
    f"in the brand's voice: a microblog caption, at most {MAX_CAPTION_CHARS} "
    "characters, 1-2 hashtags allowed, no links. Answer with JSON only, exactly: "
    '{"posts": [{"prompt": "...", "caption": "..."}]} with one entry per post; '
    'leave "caption" out when captions are not requested.'
)


def _writer_client():
    """The Anthropic client that writes prompts and captions (patched in tests)."""
    from src.utils.anthropic_client import get_default_client

    return get_default_client()


def _parse(raw: str) -> List[Dict[str, str]]:
    """The model's items as ``{prompt, caption?}`` dicts (tolerates a fenced block)."""
    text = (raw or "").strip()
    start, end = text.find("{"), text.rfind("}")
    unreadable = VisualsError(502, "The caption writer returned an unreadable answer; try again.")
    if start < 0 or end < start:
        raise unreadable
    try:
        data = json.loads(text[start : end + 1])
    except ValueError:
        raise unreadable
    items = data.get("posts") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise unreadable
    out: List[Dict[str, str]] = []
    for entry in items:
        if not isinstance(entry, dict):
            continue
        prompt = str(entry.get("prompt") or "").strip()[: visuals.MAX_PROMPT_CHARS]
        caption = str(entry.get("caption") or "").strip()[:MAX_CAPTION_CHARS]
        out.append({"prompt": prompt, "caption": caption})
    return out


def _fallback_prompt(index: int, topics: Sequence[str]) -> str:
    subject = topics[index % len(topics)] if topics else "the brand's everyday work"
    return (
        f"A clean, professional editorial photograph about {subject}. "
        "Natural light, shallow depth of field, no text or logos."
    )


def _write(
    db: Session, project: Project, count: int, captions: bool, topics: Sequence[str]
) -> List[Dict[str, str]]:
    """Exactly ``count`` items: the model's, with fallback prompts for any it skipped."""
    request = {
        "count": count,
        "captions": captions,
        "platform": cast(Optional[str], project.target_platform) or "social",
        "topics": list(topics),
    }
    brand = visuals._brand_context(db, cast(Optional[str], project.client_id))
    content = (
        (f"BRAND CONTEXT:\n{brand}\n\n" if brand else "") + "REQUEST_JSON:" + json.dumps(request)
    )
    raw = _writer_client().create_message(
        messages=[{"role": "user", "content": content}],
        system=_SYSTEM,
        max_tokens=6000,
        temperature=0.8,
        use_cache=False,
        project_id=cast(str, project.id),
        operation="image_posts",
    )
    items = _parse(raw)[:count]
    while len(items) < count:
        items.append({"prompt": "", "caption": ""})
    for i, item in enumerate(items):
        if not item["prompt"]:
            item["prompt"] = _fallback_prompt(i, topics)
        if not captions:
            item["caption"] = ""
    return items


def _run_id(user_id: str, idempotency_key: Optional[str]) -> str:
    if not idempotency_key:
        return str(uuid.uuid4())
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"image-posts:{user_id}:{idempotency_key}"))


def _signature(count: int, captions: bool, topics: Sequence[str]) -> str:
    """The request as stored on the run, to tell a replay from a changed retry."""
    return _LOG_PREFIX + json.dumps(
        {"count": count, "captions": captions, "topics": list(topics)}, sort_keys=True
    )


def _result(run: Run, posts: Sequence[Post], replayed: bool) -> Dict[str, Any]:
    written = sum(1 for p in posts if (cast(Optional[str], p.content) or "").strip())
    charged = 0
    for entry in cast(Optional[list], run.logs) or []:
        msg = entry.get("message", "") if isinstance(entry, dict) else ""
        if msg.startswith("Caption credits: "):
            charged = int(msg.split(": ", 1)[1])
    return {
        "run": {
            "id": cast(str, run.id),
            "project_id": cast(str, run.project_id),
            "status": cast(str, run.status),
        },
        "post_ids": [cast(str, p.id) for p in posts],
        "captions_written": written,
        "credits_charged": charged,
        "replayed": replayed,
    }


def _existing_batch(
    db: Session, user_id: str, run_id: str, project_id: str, signature: str
) -> Optional[Dict[str, Any]]:
    """The first result for this key, or None. 409 when the key comes back changed.

    ``user_id`` is already folded into ``run_id`` (uuid5), so a key never reaches
    another user's batch.
    """
    run = db.get(Run, run_id)
    if run is None:
        return None
    logs = cast(Optional[list], run.logs) or []
    stored = next(
        (
            e.get("message")
            for e in logs
            if isinstance(e, dict) and str(e.get("message", "")).startswith(_LOG_PREFIX)
        ),
        None,
    )
    if cast(str, run.project_id) != project_id or stored != signature:
        raise VisualsError(
            409, "This retry doesn't match the original request; start a new one instead."
        )
    posts = db.query(Post).filter(Post.run_id == run_id).order_by(Post.id).all()
    return _result(run, posts, replayed=True)


def _lock_user(db: Session, user_id: str) -> None:
    """Serialize this user's confirms (a no-op UPDATE locks on SQLite and Postgres)."""
    from backend.models import User

    db.execute(
        update(User)
        .where(User.id == user_id)
        .values(credit_balance=User.credit_balance)
        .execution_options(synchronize_session=False)
    )


def _clean_topics(topics: Optional[Sequence[str]]) -> List[str]:
    from src.validators.prompt_injection_defense import sanitize_prompt_input

    out: List[str] = []
    for t in topics or []:
        t = (t or "").strip()
        if not t:
            continue
        try:
            out.append(sanitize_prompt_input(t, strict=False)[:MAX_TOPIC_CHARS])
        except ValueError:
            raise VisualsError(400, "A topic was refused by the safety check; reword it.")
    return out


def _hash(project_id: str, count: int, captions: bool, topics: Sequence[str]) -> str:
    """The request as ``request_records`` compares it for the duplicate window."""
    return request_records.request_hash(
        {"project_id": project_id, "count": count, "captions": captions, "topics": list(topics)}
    )


def _mark_replayed(db: Session, record_id: str, run_id: str, attempt: datetime) -> None:
    """Our claim ended in another request's batch: record that batch and commit.

    If the claim is no longer ours (taken over after going stale), its new owner's
    record stands; the replay is still the right answer, so nothing is raised.
    """
    try:
        request_records.complete(db, record_id, run_id, attempt=attempt)
    except request_records.ClaimLost:
        db.rollback()
        logger.info("Image-posts claim %s was taken over; replaying without it", record_id)
        return
    db.commit()


class _Committed(NamedTuple):
    """A new batch, committed with its record: only the answer is left to build."""

    run: Run
    posts: List[Post]


def create_image_posts(
    db: Session,
    user: Any,
    project_id: str,
    count: int,
    captions: bool,
    topics: Optional[Sequence[str]] = None,
    idempotency_key: Optional[str] = None,
    allow_duplicate: bool = False,
) -> Dict[str, Any]:
    """Write and save ``count`` image posts for the caller's project.

    Charges ``caption_credits()`` per caption actually written (nothing when
    captions are off). See the module docstring for the ordering. Raises
    ``request_records.InProgress`` while the same key (or an identical request)
    is being processed, and ``request_records.Duplicate`` when an identical batch
    was made under another key in the last ``DUPLICATE_WINDOW``, unless
    ``allow_duplicate``.
    """
    if not availability.is_available(visuals.PIPELINE):
        raise VisualsError(400, f"Image generation isn't available: {availability.GENERIC_REASON}.")
    if not 1 <= count <= MAX_IMAGE_POSTS:
        raise VisualsError(400, f"Between 1 and {MAX_IMAGE_POSTS} image posts per batch")
    user_id = cast(str, user.id)
    project = owned_project(db, user, project_id)
    clean_topics = _clean_topics(topics)
    # No key: a generated one, so the claim and the duplicate window still apply.
    key = idempotency_key or uuid.uuid4().hex
    run_id = _run_id(user_id, key)
    signature = _signature(count, captions, clean_topics)
    req_hash = _hash(project_id, count, captions, clean_topics)
    record_id = request_records.record_id(user_id, SCOPE, key)

    def _claim() -> Any:
        return request_records.claim_attempt(
            db, user_id=user_id, scope=SCOPE, key=key, req_hash=req_hash, result_ref=run_id
        )

    existing, attempt = _claim()
    if existing is not None:  # this key already completed
        replay = _existing_batch(db, user_id, run_id, project_id, signature)
        if replay is not None:
            return replay
        # Completed, but its batch is gone (deleted since): release it, start afresh.
        observed = cast(datetime, existing.created_at)
        request_records.release_completed(db, record_id, observed=observed)
        existing, attempt = _claim()
        if existing is not None:
            raise VisualsError(409, "This request is already being processed")

    # From here the claim is ours: any failure before the batch commit releases it
    # (only this attempt's in-progress claim), so a retry can reclaim it.
    try:
        outcome = _create_claimed(
            db,
            project,
            user_id,
            project_id,
            count,
            captions,
            clean_topics,
            run_id,
            signature,
            req_hash,
            record_id,
            key,
            attempt,
            allow_duplicate,
        )
    except Exception:
        try:
            request_records.fail(db, record_id, attempt=attempt)
        except Exception:
            # Not swallowed: the original error is re-raised below, and the claim
            # turns stale (reclaimable) after STALE_CLAIM.
            logger.exception("Could not release image-posts claim %s", record_id)
        raise
    if not isinstance(outcome, _Committed):
        return outcome  # a replay
    # After the commit: the batch and its completed record are in. An error here
    # must not reach ``fail`` (the record stays completed, inside the window).
    posts = sorted(outcome.posts, key=lambda p: cast(str, p.id))
    return _result(outcome.run, posts, replayed=False)


def _create_claimed(
    db: Session,
    project: Project,
    user_id: str,
    project_id: str,
    count: int,
    captions: bool,
    clean_topics: List[str],
    run_id: str,
    signature: str,
    req_hash: str,
    record_id: str,
    key: str,
    attempt: datetime,
    allow_duplicate: bool,
) -> Union[Dict[str, Any], _Committed]:
    """The work behind a held claim: checks, Claude, then one commit for everything.

    Returns a replay's answer, or ``_Committed`` once the new batch is committed;
    the caller builds that answer outside its fail-on-error block.
    """
    # Second line of defence: a batch made before request_records existed.
    replay = _existing_batch(db, user_id, run_id, project_id, signature)
    if replay is not None:
        _mark_replayed(db, record_id, run_id, attempt)
        return replay

    if not allow_duplicate:
        request_records.check_duplicate(
            db, user_id=user_id, scope=SCOPE, req_hash=req_hash, exclude_key=key
        )

    if captions and credit_service.pool_balance(db) < count * caption_credits():
        raise VisualsError(402, "Insufficient credits for the captions")

    items = _write(db, project, count, captions, clean_topics)  # no rows, no charge yet

    _lock_user(db, user_id)
    try:
        replay = _existing_batch(db, user_id, run_id, project_id, signature)
    except VisualsError:
        db.rollback()
        raise
    if replay is not None:
        db.rollback()
        _mark_replayed(db, record_id, run_id, attempt)
        return replay

    written = sum(1 for it in items if it["caption"])
    charge = written * caption_credits()
    now = datetime.now(timezone.utc)
    logs = [{"timestamp": now.isoformat(), "message": signature}]
    if charge:
        logs.append({"timestamp": now.isoformat(), "message": f"Caption credits: {charge}"})
    run = Run(
        id=run_id,
        project_id=project_id,
        is_batch=False,
        status="succeeded",
        completed_at=now,
        logs=logs,
    )
    db.add(run)
    platform = cast(Optional[str], project.target_platform)
    posts: List[Post] = []
    for it in items:
        caption = it["caption"]
        post = Post(
            id=str(uuid.uuid4()),
            project_id=project_id,
            run_id=run_id,
            content=caption,
            ai_draft_content=caption or None,
            template_name=TEMPLATE_NAME,
            word_count=len(caption.split()),
            has_cta=False,
            status="approved",
            flags=[],
            target_platform=platform,
            post_format=POST_FORMAT,
            image_prompt=it["prompt"],
        )
        db.add(post)
        posts.append(post)
    # Content Review opens once a project has posts (as after a generation run).
    if cast(Optional[str], project.status) in (None, "draft"):
        setattr(project, "status", "qa")

    # Lands in the same commit. ClaimLost (our claim was taken over) propagates
    # before anything is committed: the batch rolls back, nothing is charged.
    request_records.complete(db, record_id, run_id, attempt=attempt)

    try:
        if charge:
            credit_service.deduct_credits(
                db,
                user_id,
                charge,
                description=f"Captions for {written} image post(s)",
                reference_id=run_id,
                reference_type=REFERENCE_TYPE,
            )  # commits the run, posts and debit together
        else:
            db.commit()
    except credit_service.InsufficientCreditsError as e:
        db.rollback()
        raise VisualsError(402, str(e))
    except credit_service.CreditPoolBusyError as e:
        db.rollback()
        raise VisualsError(503, str(e))
    except IntegrityError:
        # A twin request with the same key committed first: answer with its result.
        db.rollback()
        replay = _existing_batch(db, user_id, run_id, project_id, signature)
        if replay is None:
            raise
        _mark_replayed(db, record_id, run_id, attempt)
        return replay
    except Exception:
        db.rollback()
        raise
    return _Committed(run, posts)
