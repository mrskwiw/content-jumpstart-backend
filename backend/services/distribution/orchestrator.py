"""
Distribution orchestrator (Phase 10).

Owns the schedule → publish → track lifecycle. Publishing is driven by
`process_due()` (a DB-polling worker meant to be called every minute by a Render
Cron Job hitting the protected /api/distribution/process-due endpoint) — chosen
over an in-process APScheduler because the app runs on ephemeral, potentially
multi-worker Render instances where an in-process scheduler would double-fire.
"""

from __future__ import annotations

import hashlib
import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, List, Optional, cast
from urllib.parse import urlparse

from sqlalchemy.orm import Session

from backend.models.distribution import (
    SUPPORTED_PLATFORMS,
    PlatformCredential,
    PostedContent,
    ScheduledPost,
)
from backend.services.distribution import disclosure
from backend.services.distribution.oauth import ensure_fresh_token
from backend.services.distribution.publishers import (
    dry_run_enabled,
    escape_little_text,
    get_publisher,
)
from backend.services import request_records
from backend.services.notification_events import (
    notify_publish_outcome,
    rollback_quietly,
)
from backend.services.platform_compliance import GENERIC_MAX_CHARS, check_compliance
from backend.services.settings_service import encrypt_value
from backend.services.tracking import tag_urls_in_text
from src.models.client_brief import Platform

logger = logging.getLogger(__name__)

MAX_RETRIES = 3


def _utm_tagging_enabled() -> bool:
    """Whether published links get UTM attribution params (opt-in, default off).

    Off by default so enabling it is an explicit per-instance choice — it rewrites
    the URLs in a user's post, which should never happen silently.
    """
    return os.getenv("DISTRIBUTION_UTM_TAGGING", "").strip().lower() in (
        "1",
        "true",
        "yes",
    )


def _publishable_content(sp: ScheduledPost, *, disclose: bool = False) -> str:
    """The exact text that will be sent to the platform.

    UTM-tagged when enabled, then — when ``disclose`` (COMPLIANCE-01) — the visible
    AI label appended on platforms without a native AI flag. Both the schedule-time
    gate and the publish call use this, so a label that pushes a post over a platform
    limit is rejected at schedule time. The stored ``sp.content`` is never rewritten.
    """
    content = sp.content
    if _utm_tagging_enabled():
        content = tag_urls_in_text(
            content,
            source=sp.platform,
            campaign=(sp.project_id or sp.id),
            medium="social",
        )
    if disclose:
        content = disclosure.with_text_label(content, sp.platform)
    return content


def _accessible_post(db: Session, user_id: str, post_id: Optional[str]):
    """The linked Post if ``user_id`` may access it (team-aware), else None.

    ``post_id`` comes from the scheduling request, so it must never be trusted: judging
    one tenant's text against another tenant's draft would let it pass as "edited" and
    go out undisclosed (COMPLIANCE-01).
    """
    if not post_id:
        return None
    from backend.middleware.authorization import filter_user_posts
    from backend.models import User
    from backend.models.post import Post

    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        return None
    return filter_user_posts(db, user).filter(Post.id == post_id).first()


def disclosure_for_many(db: Session, user_id: str, rows: list[ScheduledPost]) -> dict[str, bool]:
    """``needs_disclosure`` for many of one user's scheduled posts, in O(1) queries.

    Same rule and the same team-aware access check as ``_disclose`` — the user is loaded
    once and every linked post in one ``IN`` query — so a list endpoint doesn't run two
    queries per row.
    """
    from backend.middleware.authorization import filter_user_posts
    from backend.models import User
    from backend.models.post import Post

    post_ids = {sp.post_id for sp in rows if sp.post_id}
    posts: dict = {}
    if post_ids:
        user = db.query(User).filter(User.id == user_id).first()
        if user is not None:
            posts = {
                p.id: p for p in filter_user_posts(db, user).filter(Post.id.in_(post_ids)).all()
            }
    return {sp.id: disclosure.needs_disclosure(sp, posts.get(sp.post_id)) for sp in rows}


def _disclose(db: Session, sp: ScheduledPost) -> bool:
    """COMPLIANCE-01: must this post be disclosed as AI-generated? (disclosure.py rules)

    A linked post is judged against its AI draft snapshot. A link that is missing or no
    longer accessible is always disclosed — never treated as "edited", and the free-text
    checkbox doesn't apply to it.
    """
    return disclosure.needs_disclosure(sp, _accessible_post(db, sp.user_id, sp.post_id))


def _gate_compliance(platform: str, content: str) -> None:
    """Reject content the platform API would hard-reject, at schedule time.

    Uses the API-rejection-only compliance check (char ceiling + hashtag over-cap;
    word counts are advisory), so a deliberately short scheduled post is allowed but
    an oversized one (e.g. an X post past 280 chars) fails fast with a 400 instead of
    a silent worker failure at publish time. Platforms without a compliance spec
    (instagram/tiktok/youtube/stub) are skipped — there is nothing to check.

    Empty content is always rejected: every publisher in this codebase sends a
    text-only request (LinkedIn is a UGC text post; the rest are stub/not-implemented),
    so there is no media-only path a blank caption could be valid for. A per-platform
    media-only exemption belongs with the media-capable publisher that introduces it
    (BUGS.md Decision #205).
    """
    try:
        plat = Platform(platform)
    except ValueError:
        return  # no length/hashtag spec for this platform — nothing to gate
    # LinkedIn receives escaped "little text" commentary, which is longer than the text.
    sent_length = len(escape_little_text(content)) if plat is Platform.LINKEDIN else None
    report = check_compliance(content, plat, api_only=True, sent_length=sent_length)
    if not report.publishable:
        raise ValueError(f"Content fails {platform} limits: {'; '.join(report.hard)}")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _uuid() -> str:
    return str(uuid.uuid4())


# ── Credentials ───────────────────────────────────────────────────────────────


def save_credential(
    db: Session,
    user_id: str,
    platform: str,
    access_token: str,
    *,
    client_id: Optional[str] = None,
    refresh_token: Optional[str] = None,
    account_ref: Optional[str] = None,
    display_name: Optional[str] = None,
    token_expires_at: Optional[datetime] = None,
) -> PlatformCredential:
    """Create/replace a connected account (tokens stored Fernet-encrypted)."""
    if platform not in SUPPORTED_PLATFORMS:
        raise ValueError(f"Unsupported platform: {platform}")

    cred = (
        db.query(PlatformCredential)
        .filter(
            PlatformCredential.user_id == user_id,
            PlatformCredential.client_id == client_id,
            PlatformCredential.platform == platform,
        )
        .first()
    )
    enc_access = encrypt_value(access_token)
    enc_refresh = encrypt_value(refresh_token) if refresh_token else None
    if cred:
        # Refresh/reconnect: rotate tokens + reactivate, but PRESERVE operator-managed
        # metadata unless a new value is explicitly supplied. The OAuth callback carries no
        # account_ref and only a generic display_name, so overwriting here would clear the
        # Facebook/Instagram account_ref publishers need and clobber an operator-set name.
        cred.access_token = enc_access
        # Preserve the existing refresh token when the reconnect response omits one — many
        # providers only issue a refresh token on first consent, so overwriting with None
        # would strand the credential once the access token expires (ensure_fresh_token
        # could no longer renew it).
        if enc_refresh is not None:
            cred.refresh_token = enc_refresh
        if account_ref is not None:
            cred.account_ref = account_ref
        if display_name is not None:
            cred.display_name = display_name
        # The expiry must describe the NEW access token. When the reconnect response omits
        # one we can't know its lifetime, so mark it already-due: ensure_fresh_token then
        # refreshes it on the NEXT use (via the preserved refresh token), learning the real
        # expiry before the token is relied on. This beats every guess — None (treated as
        # non-expiring → stranded), the stale prior deadline (suppressed refresh), and a
        # synthetic future TTL (can outlive a shorter real token). A rare provider that also
        # omits expiry on refresh degrades to a refresh-per-use (an extra call, never a
        # failure). See BUGS.md Decision #228.
        cred.token_expires_at = (
            token_expires_at if token_expires_at is not None else datetime.now(timezone.utc)
        )
        cred.is_active = True
    else:
        cred = PlatformCredential(
            id=_uuid(),
            user_id=user_id,
            client_id=client_id,
            platform=platform,
            access_token=enc_access,
            refresh_token=enc_refresh,
            account_ref=account_ref,
            display_name=display_name or f"{platform} account",
            token_expires_at=token_expires_at,
            is_active=True,
        )
        db.add(cred)
    db.commit()
    db.refresh(cred)
    return cred


def _load_credential(
    db: Session, user_id: str, platform: str, client_id: Optional[str]
) -> Optional[PlatformCredential]:
    """Prefer a client-scoped credential, then fall back to a user-level one."""
    q = db.query(PlatformCredential).filter(
        PlatformCredential.user_id == user_id,
        PlatformCredential.platform == platform,
        PlatformCredential.is_active.is_(True),
    )
    if client_id:
        cred = q.filter(PlatformCredential.client_id == client_id).first()
        if cred:
            return cred
    return q.filter(PlatformCredential.client_id.is_(None)).first()


# ── Scheduling ────────────────────────────────────────────────────────────────


#: ``request_records`` scope for an idempotent queue create.
SCHEDULE_SCOPE = "schedule_post"

#: How far in the past a scheduled time may be before it counts as "in the past". Absorbs
#: clock skew between the browser and the server and the seconds a form takes to submit.
PAST_GRACE = timedelta(seconds=60)

#: Statuses whose post can still be edited, and the ones that can be cancelled.
EDITABLE_STATUSES = frozenset({"pending", "draft"})
CANCELABLE_STATUSES = frozenset({"pending", "draft", "failed"})

_MEDIA_URL_SCHEMES = ("http://", "https://")


class ScheduledInPast(ValueError):
    """The scheduled time has already passed; the caller must confirm to publish it at once
    (routers answer 422, BUGS #309)."""


def as_utc(value: datetime) -> datetime:
    """``value`` as an aware UTC datetime; a zone-less value is taken to be UTC."""
    return (
        value.replace(tzinfo=timezone.utc)
        if value.tzinfo is None
        else value.astimezone(timezone.utc)
    )


def ensure_not_past(scheduled_for: datetime, *, allow_past: bool = False) -> None:
    """Raise :class:`ScheduledInPast` when ``scheduled_for`` is already past (BUGS #309).

    A queued post whose time has passed is published on the scheduler's next tick, so a
    mistyped date would post immediately and without warning. ``allow_past`` is the
    caller's explicit "publish it as soon as possible" confirmation.
    """
    if allow_past:
        return
    if as_utc(scheduled_for) < _now() - PAST_GRACE:
        raise ScheduledInPast(
            "That time is in the past, so the post would publish immediately. "
            "Pick a future time, or confirm to publish it now."
        )


def _validate_media_url(media_url: Optional[str]) -> None:
    """A media reference is an http(s) URL or a ``media-asset://`` id (BUGS #309).

    Anything else (``javascript:``, a bare phrase, other schemes) is refused here instead of
    failing at publish time or reaching a browser as a link.
    """
    if not media_url:
        return
    if len(media_url) > 500:
        raise ValueError("The media URL is too long (500 characters at most)")
    if media_url != media_url.strip() or any(ch.isspace() for ch in media_url):
        raise ValueError("The media URL must be a single http(s) link with no spaces")
    if media_url.startswith(_MEDIA_REF_PREFIX):
        return
    if not media_url.lower().startswith(_MEDIA_URL_SCHEMES) or not urlparse(media_url).hostname:
        raise ValueError("The media URL must be an http:// or https:// link")


def _check_content_size(content: str) -> None:
    """Refuse a caption past the ceiling every platform shares (BUGS #309)."""
    if len(content) > GENERIC_MAX_CHARS:
        raise ValueError(f"Content is {len(content)} characters; the limit is {GENERIC_MAX_CHARS}.")


def schedule_post(
    db: Session,
    user_id: str,
    platform: str,
    content: str,
    scheduled_for: datetime,
    *,
    project_id: Optional[str] = None,
    client_id: Optional[str] = None,
    post_id: Optional[str] = None,
    media_url: Optional[str] = None,
    ai_generated: Optional[bool] = None,
    draft: bool = False,
    idempotency_key: Optional[str] = None,
) -> ScheduledPost:
    """Queue a post (``pending``), or save it as a ``draft`` the scheduler never publishes.

    With an ``idempotency_key`` the create is claimed first (``request_records``): a retry
    or a double click with the same key returns the post the first request made, so one
    key is never queued twice (BUGS #308). Raises ``request_records.InProgress`` while the
    first request is still running.
    """
    if idempotency_key is None:
        return _create_scheduled_post(
            db,
            user_id,
            platform,
            content,
            scheduled_for,
            project_id=project_id,
            client_id=client_id,
            post_id=post_id,
            media_url=media_url,
            ai_generated=ai_generated,
            draft=draft,
        )
    req_hash = request_records.request_hash(
        {
            "platform": platform,
            "content": content,
            # A draft's time is a placeholder the user replaces; a retry that regenerated it
            # must still replay, so it is not part of a draft's identity.
            "scheduled_for": None if draft else as_utc(scheduled_for).isoformat(),
            "project_id": project_id,
            "client_id": client_id,
            "post_id": post_id,
            "media_url": media_url,
            "ai_generated": ai_generated,
            "draft": draft,
        }
    )
    rid = request_records.record_id(user_id, SCHEDULE_SCOPE, idempotency_key)
    for _ in range(2):  # the second pass is after releasing a record whose post is gone
        existing, attempt = request_records.claim_attempt(
            db,
            user_id=user_id,
            scope=SCHEDULE_SCOPE,
            key=idempotency_key,
            req_hash=req_hash,
        )
        if existing is None:
            break
        if existing.request_hash != req_hash:
            raise ValueError("That idempotency key was already used for a different post")
        replay = (
            db.query(ScheduledPost)
            .filter(
                ScheduledPost.id == existing.result_ref,
                ScheduledPost.user_id == user_id,
            )
            .first()
        )
        if replay is not None:
            replay.schedule_warnings = []  # type: ignore[attr-defined]
            return replay
        request_records.release_completed(db, rid, observed=existing.created_at)  # type: ignore[arg-type]
    else:
        raise request_records.InProgress()
    try:
        return _create_scheduled_post(
            db,
            user_id,
            platform,
            content,
            scheduled_for,
            project_id=project_id,
            client_id=client_id,
            post_id=post_id,
            media_url=media_url,
            ai_generated=ai_generated,
            draft=draft,
            claim=(rid, attempt),
        )
    except Exception:
        try:
            request_records.fail(db, rid, attempt=attempt)
        except Exception:  # the original error is re-raised; the claim turns stale on its own
            logger.exception("Could not release schedule claim %s", rid)
        raise


def _create_scheduled_post(
    db: Session,
    user_id: str,
    platform: str,
    content: str,
    scheduled_for: datetime,
    *,
    project_id: Optional[str] = None,
    client_id: Optional[str] = None,
    post_id: Optional[str] = None,
    media_url: Optional[str] = None,
    ai_generated: Optional[bool] = None,
    draft: bool = False,
    claim: Optional[tuple[str, Optional[datetime]]] = None,
) -> ScheduledPost:
    if platform not in SUPPORTED_PLATFORMS:
        raise ValueError(f"Unsupported platform: {platform}")
    _check_content_size(content)
    _validate_media_url(media_url)
    warnings: list[str] = []
    if media_url is None and post_id:
        media_url, dropped = _default_media_from_post(db, user_id, post_id)
        if dropped and platform in IMAGE_PLATFORMS:
            warnings.append(_TEAMMATE_VISUAL_WARNING)
    # Validate a media-asset reference up front so a bad/unowned id fails fast (400)
    # at schedule time, not silently as a delayed worker failure.
    _owned_media_asset(db, user_id, media_url)
    # COMPLIANCE-01: a linked post must be one this user can access (400 otherwise).
    if post_id:
        linked = _accessible_post(db, user_id, post_id)
        if linked is None:
            raise ValueError(f"Post {post_id} not found or not accessible")
        # Record the verdict NOW: regenerating the post later moves its draft snapshot.
        # For linked posts this replaces the request's checkbox (free text only).
        ai_generated = disclosure.is_unedited_draft(content, linked.ai_draft_content)
        _check_image_post(linked, platform, media_url)
    sp = ScheduledPost(
        id=_uuid(),
        user_id=user_id,
        project_id=project_id,
        client_id=client_id,
        post_id=post_id,
        platform=platform,
        content=content,
        media_url=media_url,
        scheduled_for=as_utc(scheduled_for),
        status="draft" if draft else "pending",
        retry_count=0,
        ai_generated=ai_generated,
    )
    # Gate the EXACT payload that will be published — the UTM-tagged content when
    # tagging is enabled — so a post that passes here also passes at publish time.
    # Otherwise tagging could push a borderline post over the char limit and turn a
    # valid scheduled post into a silent publish-time failure.
    _gate_compliance(platform, _publishable_content(sp, disclose=_disclose(db, sp)))
    db.add(sp)
    if claim is not None:
        # The record turns completed in the same commit as the post it covers.
        request_records.complete(db, claim[0], sp.id, attempt=claim[1])  # type: ignore[arg-type]
    db.commit()
    db.refresh(sp)
    # Not a column: told to the scheduling caller once, never stored (BUGS #291).
    sp.schedule_warnings = warnings  # type: ignore[attr-defined]
    return sp


def update_scheduled_post(
    db: Session,
    user_id: str,
    scheduled_post_id: str,
    *,
    content: Optional[str] = None,
    platform: Optional[str] = None,
    scheduled_for: Optional[datetime] = None,
    ai_generated: Optional[bool] = None,
    queue: bool = False,
    allow_past: bool = False,
) -> ScheduledPost:
    """Edit or reschedule a ``pending`` or ``draft`` post; ``queue`` moves a draft to pending.

    Raises LookupError (not the caller's post), PermissionError (no longer editable: posted,
    publishing, failed, cancelled), ScheduledInPast (the resulting time is past and
    ``allow_past`` is unset, only checked for a post that will be pending) and ValueError
    (invalid platform or content). The change is a conditional UPDATE on the status that was
    read, so a scheduler claim that wins the race is never overwritten.
    """
    sp = (
        db.query(ScheduledPost)
        .filter(ScheduledPost.id == scheduled_post_id, ScheduledPost.user_id == user_id)
        .first()
    )
    if sp is None:
        raise LookupError("Scheduled post not found")
    expected = str(sp.status)
    if expected not in EDITABLE_STATUSES:
        raise PermissionError(
            "Already posted"
            if expected == "posted"
            else (
                "Already publishing"
                if expected == "posting"
                else f"A {expected} post can't be edited"
            )
        )
    new_status = "pending" if (expected == "pending" or queue) else "draft"
    new_content = str(sp.content) if content is None else content
    new_platform = str(sp.platform) if platform is None else platform
    new_time = as_utc(cast(datetime, sp.scheduled_for) if scheduled_for is None else scheduled_for)
    if new_platform not in SUPPORTED_PLATFORMS:
        raise ValueError(f"Unsupported platform: {new_platform}")
    _check_content_size(new_content)
    if new_status == "pending" and (scheduled_for is not None or expected == "draft"):
        ensure_not_past(new_time, allow_past=allow_past)
    new_ai = cast(Optional[bool], sp.ai_generated) if ai_generated is None else ai_generated
    if sp.post_id:
        linked = _accessible_post(db, user_id, str(sp.post_id))
        if linked is not None:
            new_ai = disclosure.is_unedited_draft(
                new_content, cast(Optional[str], linked.ai_draft_content)
            )
            _check_image_post(linked, new_platform, sp.media_url)  # type: ignore[arg-type]
    # Gate the payload as it will be sent, on a transient copy (never added to the session).
    probe = ScheduledPost(
        id=sp.id,
        user_id=user_id,
        post_id=sp.post_id,
        platform=new_platform,
        content=new_content,
        media_url=sp.media_url,
        ai_generated=new_ai,
    )
    _gate_compliance(new_platform, _publishable_content(probe, disclose=_disclose(db, probe)))
    changed = (
        db.query(ScheduledPost)
        .filter(ScheduledPost.id == sp.id, ScheduledPost.status == expected)
        .update(
            {
                ScheduledPost.content: new_content,
                ScheduledPost.platform: new_platform,
                ScheduledPost.scheduled_for: new_time,
                ScheduledPost.ai_generated: new_ai,
                ScheduledPost.status: new_status,
                ScheduledPost.error_message: None,
            },
            synchronize_session=False,
        )
    )
    db.commit()
    db.refresh(sp)
    if changed != 1:
        raise PermissionError("This post just changed; reload and try again")
    sp.schedule_warnings = []  # type: ignore[attr-defined]
    return sp


def cancel_scheduled_post(db: Session, user_id: str, scheduled_post_id: str) -> ScheduledPost:
    """Cancel a ``pending``, ``draft`` or ``failed`` post: the scheduler skips it from now on.

    A soft delete: the row stays (``canceled``) so the queue keeps its history. Raises
    LookupError (not the caller's post) or PermissionError (posted, publishing, or already
    cancelled). Conditional on the status read, so a publish that claims the row first wins
    and the caller is told it already went out.
    """
    sp = (
        db.query(ScheduledPost)
        .filter(ScheduledPost.id == scheduled_post_id, ScheduledPost.user_id == user_id)
        .first()
    )
    if sp is None:
        raise LookupError("Scheduled post not found")
    expected = str(sp.status)
    if expected not in CANCELABLE_STATUSES:
        raise PermissionError(
            "Already posted"
            if expected == "posted"
            else (
                "Already publishing"
                if expected == "posting"
                else f"A {expected} post can't be cancelled"
            )
        )
    changed = (
        db.query(ScheduledPost)
        .filter(ScheduledPost.id == sp.id, ScheduledPost.status == expected)
        .update({ScheduledPost.status: "canceled"}, synchronize_session=False)
    )
    db.commit()
    db.refresh(sp)
    if changed != 1:
        raise PermissionError(_lost_claim_message(sp))
    sp.schedule_warnings = []  # type: ignore[attr-defined]
    return sp


# ── Publishing ────────────────────────────────────────────────────────────────


_MEDIA_REF_PREFIX = "media-asset://"

# Platforms whose publisher attaches an image (MEDIA-WIZARD-02, MEDIA-FOLLOWUPS).
# Everything else would drop it and publish the caption alone, or wants a video
# (TikTok, YouTube). LinkedIn, X (twitter) and Bluesky attach images as of
# MEDIA-FOLLOWUPS Tasks 4-6. "stub" is the dry-run publisher.
IMAGE_PLATFORMS = frozenset(
    {
        "facebook",
        "instagram",
        "threads",
        "pinterest",
        "linkedin",
        "twitter",
        "bluesky",
        "stub",
    }
)


def _check_image_post(post: Any, platform: str, media_url: Optional[str]) -> None:
    """MEDIA-WIZARD-02: an image post publishes with its image, or not at all.

    Raises ValueError (a 400 at the router) when the image is missing or the
    platform's publisher can't attach it.
    """
    if getattr(post, "post_format", None) != "image":
        return
    if not media_url:
        raise ValueError("Choose an image for this image post before scheduling it")
    if platform not in IMAGE_PLATFORMS:
        raise ValueError(
            f"{platform.capitalize()} can't publish an image post here yet; "
            "use Facebook, Instagram, Threads, Pinterest, LinkedIn, X or Bluesky"
        )


#: A pending post this close to (or past) its publish time can no longer change its image:
#: the scheduler may claim it at any moment. The Calendar mirrors this as ADD_VISUAL_CUTOFF_MS.
ADD_VISUAL_CUTOFF = timedelta(minutes=30)

#: Platforms whose publisher fails a post that has no media, so the image can't be removed.
MEDIA_REQUIRED_PLATFORMS = frozenset({"instagram", "pinterest", "tiktok", "youtube"})


def _asset_job_kind(db: Session, asset: object) -> Optional[str]:
    """The ``MediaJob.kind`` that produced ``asset`` (None when it has no job)."""
    from backend.models.media import MediaJob

    job_id = getattr(asset, "job_id", None)
    job = db.get(MediaJob, job_id) if job_id else None
    kind = getattr(job, "kind", None)
    return getattr(kind, "value", kind)


def attach_media(
    db: Session, user_id: str, scheduled_post_id: str, media_asset_id: Optional[str]
) -> ScheduledPost:
    """Attach (or, with ``None``, remove) the image on one of the caller's pending posts.

    Rules run in order: ownership (LookupError), still pending (PermissionError), outside the
    30-minute cutoff (PermissionError), image-capable platform (ValueError), owned asset
    (LookupError) that is an image (ValueError), and removal is refused where the platform or an
    image-format linked post needs the media (ValueError). The write is a
    conditional UPDATE on ``status='pending'`` so it loses cleanly to a scheduler claim: zero
    rows updated raises PermissionError and leaves ``media_url`` untouched.
    """
    sp = (
        db.query(ScheduledPost)
        .filter(ScheduledPost.id == scheduled_post_id, ScheduledPost.user_id == user_id)
        .first()
    )
    if sp is None:
        raise LookupError("Scheduled post not found")
    not_waiting = "This post is no longer waiting to publish"
    if sp.status != "pending":
        raise PermissionError(not_waiting)
    when = sp.scheduled_for
    if when.tzinfo is None:  # naive (SQLite) timestamps are UTC
        when = when.replace(tzinfo=timezone.utc)
    if when - _now() <= ADD_VISUAL_CUTOFF:
        raise PermissionError("Too close to publish time to change the image")
    media_url: Optional[str] = None
    if media_asset_id is not None:
        if sp.platform not in IMAGE_PLATFORMS:
            raise ValueError(
                f"{sp.platform.capitalize()} can't publish an image here yet; "
                "use Facebook, Instagram, Threads, Pinterest, LinkedIn, X or Bluesky"
            )
        media_url = f"{_MEDIA_REF_PREFIX}{media_asset_id}"
        try:
            asset = _owned_media_asset(db, user_id, media_url)
        except ValueError:
            raise LookupError("Image not found") from None
        mime = (getattr(asset, "mime", None) or "").lower()
        # Fail closed. MIME is nullable and the pipeline stores outputs as kind "final"/"clip",
        # so a MIME-less asset counts as an image only when its job is an image generation.
        if mime:
            is_image = mime.startswith("image/")
        else:
            from backend.services.media.providers import MediaKind

            is_image = _asset_job_kind(db, asset) == MediaKind.GEN_IMAGE.value
        if not is_image:
            raise ValueError("That file is not an image")
    elif sp.platform in MEDIA_REQUIRED_PLATFORMS:
        raise ValueError(f"{sp.platform.capitalize()} posts need their media")
    elif sp.post_id:
        linked = _accessible_post(db, user_id, sp.post_id)
        if linked is not None and getattr(linked, "post_format", None) == "image":
            raise ValueError("An image post needs its image")
    updated = (
        db.query(ScheduledPost)
        .filter(ScheduledPost.id == sp.id, ScheduledPost.status == "pending")
        .update({ScheduledPost.media_url: media_url}, synchronize_session=False)
    )
    if updated == 0:
        db.rollback()
        raise PermissionError(not_waiting)
    db.commit()
    db.refresh(sp)
    return sp


_TEAMMATE_VISUAL_WARNING = (
    "This post's visual belongs to a teammate and can't be attached, so it will be "
    "published without an image. Add your own visual to the post to include one."
)


def _default_media_from_post(db: Session, user_id: str, post_id: str) -> tuple[Optional[str], bool]:
    """MEDIA-WIZARD-01: a linked post's chosen visual, as a media reference.

    Only when the scheduler owns the asset: publishing signs only the scheduler's
    own assets, so attaching a teammate's would fail later. Access to the post
    itself is still checked by the caller.

    Returns ``(media_ref, dropped)``; ``dropped`` is True when the post has a visual that
    could not be attached, so the caller can say so rather than publish text-only
    silently (BUGS #291).
    """
    from backend.models.media import MediaAsset
    from backend.models.post import Post

    post = db.get(Post, post_id)
    asset_id = getattr(post, "media_asset_id", None)
    if not asset_id:
        return None, False
    owned = (
        db.query(MediaAsset.id)
        .filter(MediaAsset.id == asset_id, MediaAsset.user_id == user_id)
        .first()
    )
    if owned:
        return f"{_MEDIA_REF_PREFIX}{asset_id}", False
    return None, True


def _owned_media_asset(db: Session, user_id: str, media_url: Optional[str]):
    """Look up the owned MediaAsset a `media-asset://<id>` media_url refers to.

    Returns None for a plain (non-reference) media_url. Raises ValueError if the
    reference points at an asset that is missing or not owned by `user_id`."""
    if not media_url or not media_url.startswith(_MEDIA_REF_PREFIX):
        return None
    from backend.models.media import MediaAsset

    asset_id = media_url[len(_MEDIA_REF_PREFIX) :]
    asset = (
        db.query(MediaAsset)
        .filter(MediaAsset.id == asset_id, MediaAsset.user_id == user_id)
        .first()
    )
    if asset is None:
        raise ValueError("The post's image is no longer available; choose another or remove it")
    return asset


def _resolve_media_ref(db: Session, sp: ScheduledPost) -> Optional[str]:
    """Resolve a `media-asset://<id>` media_url to a FRESH signed storage URL at
    publish time (never stale). A plain media_url passes through unchanged; an
    absolute asset URL is passed through, a storage key is signed."""
    asset = _owned_media_asset(db, sp.user_id, sp.media_url)
    if asset is None:
        return sp.media_url
    from backend.services.media.storage import StorageError, signed_url_for

    try:
        return signed_url_for(asset.url)
    except StorageError as e:
        raise ValueError(f"Storage unavailable to sign media asset: {e}")


def _linked_alt_text(db: Session, sp: ScheduledPost) -> Optional[str]:
    """Return the linked post's image alt text, or None when the scheduled post is
    unlinked, has no media, or the post has no (non-blank) alt text."""
    if not sp.post_id or not sp.media_url:
        return None
    from backend.models.post import Post

    post = db.get(Post, sp.post_id)
    alt = getattr(post, "image_alt_text", None) if post is not None else None
    return alt if alt and alt.strip() else None


#: Statuses a publish may claim from: waiting to publish, or a failed post being retried.
_CLAIMABLE_STATUSES = frozenset({"pending", "failed"})


def _fail_before_send(db: Session, sp: ScheduledPost, token: Optional[str], reason: str) -> Any:
    """Record a pre-send failure (nothing was sent) for the current claim, and commit.

    Returns ``None`` (recorded: alert it) or ``_ABORTED`` (superseded: nothing recorded).
    """
    applied = _record_outcome(
        db,
        sp,
        token,
        {ScheduledPost.status: "failed", ScheduledPost.error_message: reason},
    )
    db.commit()
    db.refresh(sp)
    return None if applied else _ABORTED


def _prepare_and_send(db: Session, sp: ScheduledPost, claim_token: Optional[str]) -> Any:
    """Run every pre-send step for a claimed post, then send it.

    ``claim_token`` is this claim's ``claim_id``: a pre-send failure is recorded only while the
    claim is current (``_record_outcome``, BUGS #355).

    Returns the content sent and the publisher's result; ``None`` when a pre-send check
    failed the post (recorded and committed: alert it); or ``_ABORTED`` when this claim was
    superseded (nothing sent, nothing recorded, no alert)."""
    # Resolve the exact payload first (UTM tagging adds characters), then gate THAT —
    # a tweet near 280 chars could tip over once links are tagged, so the gate must
    # see what is actually sent, not the authored text.
    disclose = _disclose(db, sp)  # COMPLIANCE-01, decided on the text actually sent
    content_to_publish = _publishable_content(sp, disclose=disclose)

    # Compliance gate — this is the single choke point every publish path flows
    # through (worker process_due + publish_now), so it catches content that never
    # went through schedule_post's gate. A post the platform API would reject is
    # failed here instead of making a doomed API call.
    try:
        _gate_compliance(sp.platform, content_to_publish)
    except ValueError as e:
        return _fail_before_send(db, sp, claim_token, str(e))

    cred = _load_credential(db, sp.user_id, sp.platform, sp.client_id)
    can_dry_run = sp.platform == "stub" or dry_run_enabled()
    if cred is None and not can_dry_run:
        return _fail_before_send(
            db, sp, claim_token, f"No active credential connected for '{sp.platform}'"
        )

    # Refresh the token first if it's expiring and a refresh path exists; falls
    # back to the current token otherwise (the live call surfaces any auth error).
    token = ensure_fresh_token(db, cred) if cred else ""
    account_ref = cred.account_ref if cred else None
    publisher = get_publisher(sp.platform, token, account_ref)

    # Resolve a durable media reference to a FRESH signed URL at publish time — a
    # scheduled post may fire hours after it was queued, long after any URL captured
    # at schedule time would have expired.
    try:
        media_url = _resolve_media_ref(db, sp)
    except ValueError as e:
        return _fail_before_send(db, sp, claim_token, str(e))

    # The pre-send steps can take a while (token refresh, signing the image): if another
    # worker took the post over meanwhile, send nothing (BUGS #355).
    if not _still_claimed(db, sp.id, claim_token):
        logger.warning("Scheduled post %s was taken over before sending; not sent", sp.id)
        if _reconcile_from_ledger(db, sp.id):  # it is already live: show it as posted
            db.commit()
            db.refresh(sp)
        return _ABORTED
    return content_to_publish, publisher.publish(
        content_to_publish,
        media_url,
        ai_generated=disclose,
        alt_text=_linked_alt_text(db, sp),
    )


class PublishConflict(Exception):
    """A publish was refused: the post is already posted, already being published, or in a
    status that can't be published. The message is user-facing (routers answer 409)."""


def _claim(db: Session, sp: ScheduledPost, *, cron: bool = False) -> bool:
    """Claim ``sp`` for publishing (status -> ``posting``); return whether we got it.

    ``cron=True`` (the scheduler tick) also requires ``scheduled_for <= now`` at claim time,
    so a reschedule committed after the tick selected the row wins; publish-now leaves it
    off and may claim a future post.

    Conditional on the status this caller loaded: ``pending`` (publish-now and the cron
    tick) or ``failed`` (a retry). If another writer moved the row (a scheduler claim, a
    concurrent publish) the UPDATE matches nothing and the caller must publish nothing.
    The refresh then re-reads the row either way, so after a won claim an attach_media that
    committed after this row was loaded is what gets published (the session keeps
    expire_on_commit=False), and after a lost one ``sp`` shows the winner's status.

    This conditional UPDATE is what prevents double-publishing. The cron's
    FOR UPDATE SKIP LOCKED only keeps two concurrent ticks from selecting the same rows;
    its locks end at the first commit, which is this claim.
    """
    expected_status = sp.status
    if expected_status not in _CLAIMABLE_STATUSES:  # already posting/posted: never re-claim
        return False
    q = db.query(ScheduledPost).filter(
        ScheduledPost.id == sp.id,
        ScheduledPost.status == expected_status,
        # retry_count is the row's attempt version: every attempt changes it, so a retry
        # another worker ran (and recorded) since this row was read wins.
        ScheduledPost.retry_count == sp.retry_count,
        ~_of_archived_client(),  # an archive landing after ensure_publishable still wins
        ~_has_published_ledger_row(),  # a late success already put it live (BUGS #355)
    )
    if cron:
        q = q.filter(ScheduledPost.scheduled_for <= _now())
        if expected_status == "failed":
            # Re-check the retry policy in the claim itself: process_due's batch locks end
            # at its first commit, so another publisher may have exhausted this row's budget
            # (e.g. an unknown outcome) after the tick selected it.
            q = q.filter(
                ScheduledPost.retry_count < MAX_RETRIES,
                ScheduledPost.scheduled_for >= _now() - RETRY_WINDOW,
            )
    # BUGS #355: this claim's token; every outcome write requires it. Kept in memory on
    # ``sp`` (like ``schedule_warnings``), never read back from the row: if another worker
    # took the post over before the refresh below, the row would show *its* token.
    token = _uuid()
    claimed = q.update(
        {
            ScheduledPost.status: "posting",
            ScheduledPost.claimed_at: _now(),
            ScheduledPost.claim_id: token,
        },
        synchronize_session=False,
    )
    db.commit()
    db.refresh(sp)
    sp._claim_token = token if claimed == 1 else None  # type: ignore[attr-defined]
    return claimed == 1


def _has_published_ledger_row():
    """SQL clause: a ``posted_content`` row records this scheduled post as published."""
    from sqlalchemy import exists

    return exists().where(PostedContent.scheduled_post_id == ScheduledPost.id)


def _still_claimed(db: Session, sp_id: Any, claim_token: Optional[str]) -> bool:
    """Whether this worker may send: the row is still ``posting`` under ``claim_token`` and
    no success is recorded for it yet (checked right before a send)."""
    row = (
        db.query(ScheduledPost.status, ScheduledPost.claim_id)
        .filter(ScheduledPost.id == sp_id, ~_has_published_ledger_row())
        .first()
    )
    return row is not None and row[0] == "posting" and row[1] == claim_token


def _reconcile_from_ledger(db: Session, sp_id: Any) -> bool:
    """A recorded success wins (BUGS #355): mark the post posted from its ``posted_content``
    row, whatever a later failure or sweep wrote. Returns whether a success is recorded.
    The caller commits."""
    pc = (
        db.query(PostedContent)
        .filter(PostedContent.scheduled_post_id == sp_id)
        .order_by(PostedContent.posted_at.desc())
        .first()
    )
    if pc is None:
        return False
    db.query(ScheduledPost).filter(
        ScheduledPost.id == sp_id, ScheduledPost.status != "posted"
    ).update(
        {
            ScheduledPost.status: "posted",
            ScheduledPost.posted_at: pc.posted_at,
            ScheduledPost.platform_post_id: pc.platform_post_id or None,
            ScheduledPost.platform_url: pc.platform_url,
            ScheduledPost.error_message: None,
        },
        synchronize_session=False,
    )
    return True


#: ``_prepare_and_send`` result: this claim was superseded, so nothing was sent and nothing
#: recorded. No alert.
_ABORTED = object()


#: Statuses a success may replace: a live post is recorded even over a later cancel.
_LIVE_OVER = frozenset({"posting", "failed", "canceled"})


def _record_outcome(
    db: Session,
    sp: ScheduledPost,
    token: Optional[str],
    values: dict[Any, Any],
    *,
    count_attempt: bool = True,
    exhaust_retries: bool = False,
    over: frozenset[str] = frozenset({"posting", "failed"}),
    live: bool = False,
) -> bool:
    """Write a claimed post's outcome, only while ``token`` is still its claim (BUGS #355).

    A worker that outlived its lease may finish after the sweep failed the row and a newer
    claim took it over; that worker's result must not overwrite the newer claim's row. The
    write is one conditional UPDATE on ``claim_id``. A late result whose claim is still the
    current one (only swept) is recorded as before (BUGS #293).

    ``retry_count`` (the row's attempt version) is moved forward in SQL, never written from
    the loaded row, so it only ever goes up: +1 per attempt, and to at least ``MAX_RETRIES``
    when ``exhaust_retries`` (an unknown outcome the cron must never re-send).

    ``over`` is the statuses the write may replace: a failure never undoes a cancel the user
    made after the sweep; a success (the post is live) passes ``_LIVE_OVER`` to record it.
    ``live=True`` (a success) also lands over a ``failed``/``canceled`` row a newer claim
    finished: the post is live, so the row says posted (with its link) and is never re-sent.
    It never replaces a newer claim still ``posting``, nor a ``posted`` row.

    Any unflushed change on ``sp`` is discarded first. Returns whether the write applied;
    ``sp`` is refreshed either way. The caller commits.
    """
    from sqlalchemy import case

    db.expire(sp)  # never let a stale in-memory row be flushed over the claim's row
    update = dict(values)
    if count_attempt:
        bumped = ScheduledPost.retry_count + 1
        update[ScheduledPost.retry_count] = (
            case((bumped < MAX_RETRIES, MAX_RETRIES), else_=bumped) if exhaust_retries else bumped
        )
    from sqlalchemy import and_, or_

    mine = (
        ScheduledPost.claim_id == token if token is not None else ScheduledPost.claim_id.is_(None)
    )
    allowed = and_(mine, ScheduledPost.status.in_(over))
    if live:
        allowed = or_(allowed, ScheduledPost.status.in_(("failed", "canceled")))
    else:
        # A failure never lands on a post whose success is recorded: it is live.
        allowed = and_(allowed, ~_has_published_ledger_row())
    applied = (
        db.query(ScheduledPost)
        .filter(ScheduledPost.id == sp.id, allowed)
        .update(update, synchronize_session=False)
    ) == 1
    if not applied:
        if not live and _reconcile_from_ledger(db, sp.id):
            logger.warning(
                "Failure for scheduled post %s ignored: a success is recorded (BUGS #355)",
                sp.id,
            )
        else:
            logger.warning(
                "Late outcome for scheduled post %s ignored: a newer publish claimed it, or it "
                "was cancelled (BUGS #355)",
                sp.id,
            )
    return applied


def _publish(db: Session, sp: ScheduledPost) -> ScheduledPost:
    """Claim, publish and record one scheduled post; a lost claim publishes nothing."""
    if _claim(db, sp):
        _send_claimed(db, sp)
    return sp


def _send_claimed(db: Session, sp: ScheduledPost, *, automatic: bool = False) -> ScheduledPost:
    """Publish a post this caller has claimed, and record the outcome.

    ``automatic=True`` only from the scheduler (``process_due``): the outcome is then
    alerted after its commit (NOTIFICATIONS spec §7.1). Manual publishes alert nothing.
    """
    # Everything through the send runs with the row already committed as 'posting':
    # an unexpected error must fail it (retryable), never strand it there (final review).
    # Bookkeeping after a send stays outside — failing a post that went out would invite
    # a retry that posts it twice.
    # This claim's token, read before anything can refresh ``sp`` from the database
    # (a refresh after a takeover would hand us the newer claim's token).
    claim_token = getattr(sp, "_claim_token", None) or sp.claim_id
    try:
        sent = _prepare_and_send(db, sp, claim_token)
    except Exception:
        logger.exception("Publishing scheduled post %s failed unexpectedly", sp.id)
        db.rollback()
        applied = _record_outcome(
            db,
            sp,
            claim_token,
            {
                ScheduledPost.status: "failed",
                ScheduledPost.error_message: "Publishing failed unexpectedly. Try again.",
            },
        )
        db.commit()
        db.refresh(sp)
        if applied:
            notify_publish_outcome(db, sp, automatic=automatic, outcome_unknown=False)
        return sp
    if sent is _ABORTED:
        return sp
    if sent is None:
        # A pre-send check failed the post and committed it (_prepare_and_send).
        notify_publish_outcome(db, sp, automatic=automatic, outcome_unknown=False)
        return sp
    content_to_publish, result = sent

    if result.success:
        # Snapshot what the ledger row needs before _record_outcome expires ``sp``.
        user_id, platform = sp.user_id, sp.platform
        applied = _record_outcome(
            db,
            sp,
            claim_token,
            {
                ScheduledPost.status: "posted",
                ScheduledPost.posted_at: _now(),
                ScheduledPost.platform_post_id: result.platform_post_id,
                ScheduledPost.platform_url: result.platform_url,
                ScheduledPost.error_message: None,
            },
            count_attempt=False,
            over=_LIVE_OVER,
            live=True,
        )
        # The post is live either way: record it (the duplicate guard reads this ledger),
        # even when a newer claim owns the row and keeps its own outcome.
        db.add(
            PostedContent(
                id=_uuid(),
                user_id=user_id,
                scheduled_post_id=sp.id,
                platform=platform,
                platform_post_id=result.platform_post_id or "",
                platform_url=result.platform_url,
                content_hash=hashlib.sha256(content_to_publish.encode("utf-8")).hexdigest(),
                posted_at=_now(),
            )
        )
    else:
        error = result.error
        if result.outcome_unknown and not str(error or "").startswith(_OUTCOME_UNKNOWN_LEAD):
            # The queue reads this lead to warn before a manual retry (is_outcome_unknown).
            error = f"{_OUTCOME_UNKNOWN_LEAD}: {error or 'no response'}"
        # An unknown outcome exhausts the retry budget: the create was sent and may have
        # gone live (BUGS #292), so the cron never re-sends it. The user checks the
        # platform first and can still retry by hand (publish-now).
        applied = _record_outcome(
            db,
            sp,
            claim_token,
            {ScheduledPost.status: "failed", ScheduledPost.error_message: error},
            exhaust_retries=bool(result.outcome_unknown),
        )
    db.commit()
    db.refresh(sp)
    if applied:
        notify_publish_outcome(
            db, sp, automatic=automatic, outcome_unknown=bool(result.outcome_unknown)
        )
    return sp


def ensure_publishable(db: Session, sp: ScheduledPost) -> None:
    """Raise :class:`PublishConflict` unless ``sp`` may be published by hand right now.

    The refusal every manual publish path shares (publish-now; reuse it for any other
    user-triggered publish or retry). Only ``pending`` and ``failed`` posts may be
    published. A ``posting`` row past its lease is stranded (BUGS #293): it is failed here,
    not re-published, and the refusal tells the user to check the platform first; the
    next attempt is then a deliberate retry.
    """
    if sp.status == "posting":
        if fail_stale_posting(db, only_id=str(sp.id)):
            db.refresh(sp)
            raise PublishConflict(sp.error_message or "Publishing was interrupted")
        raise PublishConflict("Already publishing")
    if sp.status == "posted":
        raise PublishConflict("Already posted")
    if sp.status not in _CLAIMABLE_STATUSES:
        raise PublishConflict(f"A {sp.status} post can't be published")
    live = (
        db.query(ScheduledPost.id)
        .filter(ScheduledPost.id == sp.id, _has_published_ledger_row())
        .first()
    )
    if live is not None:
        raise PublishConflict("Already posted")
    archived = (
        db.query(ScheduledPost.id).filter(ScheduledPost.id == sp.id, _of_archived_client()).first()
    )
    if archived is not None:
        raise PublishConflict("This post's client is archived. Restore the client to publish it.")


def _lost_claim_message(sp: ScheduledPost) -> str:
    """Why a claim was lost, from the winner's status (``sp`` was refreshed)."""
    if sp.status == "posted":
        return "Already posted"
    if sp.status == "posting":
        return "Already publishing"
    return "This post just changed; reload and try again"


def publish_now(
    db: Session,
    sp: ScheduledPost,
    *,
    acknowledge_unknown: bool = False,
    expected_retry_count: Optional[int] = None,
) -> ScheduledPost:
    """Immediately publish a scheduled post (ownership enforced by the router).

    A failed post whose last create may have gone live (:func:`is_outcome_unknown`) is
    re-sent only with ``acknowledge_unknown=True``: the user said they checked the platform
    (BUGS #354). The check runs on the row as loaded now, so a stale queue tab can't skip it.
    ``expected_retry_count`` is the attempt the caller saw (the queue sends the row's
    ``retry_count``): if another attempt ran since, the request is refused, so a confirmation
    can't be replayed after a later uncertain publish. ``_claim`` re-checks it atomically.

    Raises :class:`PublishConflict` when the post can't be published (see
    :func:`ensure_publishable`), may already be live and wasn't acknowledged, or another
    worker claimed it first (BUGS #290).
    """
    ensure_publishable(db, sp)
    if acknowledge_unknown and expected_retry_count is None:
        # An unversioned acknowledgement can't say which attempt the user checked.
        raise PublishConflict("This post just changed; reload and try again")
    if expected_retry_count is not None and sp.retry_count != expected_retry_count:
        raise PublishConflict("This post just changed; reload and try again")
    if is_outcome_unknown(sp) and not acknowledge_unknown:
        where = _platform_label(sp.platform)
        raise PublishConflict(
            f"This post may already be on {where}. Check {where}, then confirm to publish again."
        )
    if not _claim(db, sp):
        raise PublishConflict(_lost_claim_message(sp))
    return _send_claimed(db, sp)


def _of_archived_client():
    """SQL clause: the post's client, or its project's client, is archived (BUGS #343).

    The scheduler and every manual publish exclude these posts.
    """
    from sqlalchemy import and_, exists, or_

    from backend.models.client import Client
    from backend.models.project import Project

    return or_(
        exists().where(and_(Client.id == ScheduledPost.client_id, Client.is_deleted.is_(True))),
        exists().where(
            and_(
                Project.id == ScheduledPost.project_id,
                Client.id == Project.client_id,
                Client.is_deleted.is_(True),
            )
        ),
    )


def _due_query(db: Session, statuses):
    """Scheduled posts in ``statuses`` that the scheduler may publish.

    Posts of an archived client are skipped (BUGS #343, defense in depth: the archive
    also cancels them), whether the post names the client or only one of its projects.
    """
    q = db.query(ScheduledPost).filter(ScheduledPost.status.in_(statuses), ~_of_archived_client())
    # Row-lock on Postgres so concurrent cron ticks skip each other's rows. The locks end at
    # the first commit (the first claim); _claim's conditional UPDATE is the real guard.
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        q = q.with_for_update(skip_locked=True)
    return q


#: How long after its scheduled time a failed post remains eligible for retry.
RETRY_WINDOW = timedelta(hours=24)

#: Start of the reason ``fail_stale_posting`` writes; marks the rows that sweep failed.
_STALE_REASON_PREFIX = "Publishing was interrupted and its outcome is unknown"

#: Lead of every "the create was sent, the outcome is unknown" failure (publishers.py writes
#: it; ``_send_claimed`` adds it when a publisher didn't).
_OUTCOME_UNKNOWN_LEAD = "Outcome unknown"


def is_outcome_unknown(sp: ScheduledPost) -> bool:
    """Whether a failed post may have gone live anyway (lost response or stranded publish).

    The queue asks the user to check the platform before retrying these, so a manual
    "Try again" doesn't post twice.
    """
    if sp.status != "failed":
        return False
    msg = str(sp.error_message or "")
    return msg.startswith(_OUTCOME_UNKNOWN_LEAD) or msg.startswith(_STALE_REASON_PREFIX)


#: How long a publish may hold its claim before the row counts as stranded (BUGS #293).
#: Far above a real publish (a few 30-60s HTTP calls plus LinkedIn's 14s of image retries),
#: so a slow publish is never swept while it is still running.
POSTING_LEASE = timedelta(minutes=15)


def _platform_label(platform: str) -> str:
    """The platform's user-facing name ("X", not "twitter")."""
    from backend.services.distribution.image_payload import PLATFORM_LABELS

    return PLATFORM_LABELS.get(platform, platform.capitalize())


def _heal_recorded_successes(
    db: Session, *, is_stale: tuple[Any, ...], only_id: Optional[str] = None
) -> int:
    """Mark posted every row whose success is recorded but which still says stranded
    ``posting``, ``failed`` or ``canceled`` (BUGS #355): overlapping outcome transactions,
    or data from before the claim token, can leave a live post looking unpublished. Nothing
    is sent. Commits; returns how many rows were healed."""
    from sqlalchemy import and_, or_

    q = db.query(ScheduledPost.id).filter(
        _has_published_ledger_row(),
        or_(and_(*is_stale), ScheduledPost.status.in_(("failed", "canceled"))),
    )
    if only_id is not None:
        q = q.filter(ScheduledPost.id == only_id)
    ids = [i for (i,) in q.all()]
    for sp_id in ids:
        _reconcile_from_ledger(db, sp_id)
    if ids:
        db.commit()
        logger.warning("Marked %d scheduled post(s) posted from their recorded success", len(ids))
    return len(ids)


def fail_stale_posting(
    db: Session,
    now: Optional[datetime] = None,
    *,
    only_id: Optional[str] = None,
    automatic: bool = False,
) -> int:
    """Fail every post stuck in ``posting`` past its lease; return how many (BUGS #293).

    A worker that died mid-publish, or an error while recording the outcome, leaves the row
    ``posting``, which nothing selects again. The post may have gone out before that, so it
    is never re-published: it becomes ``failed`` with the retry budget exhausted, and the
    user checks the platform before retrying by hand. Rows claimed before the lease column
    existed have no ``claimed_at``; their scheduled time stands in for it. ``only_id``
    limits the sweep to one post (publish-now's check). ``automatic=True`` (the cron)
    alerts each post it failed, after the commit, as ``publish_outcome_unknown``: the
    post may be live (NOTIFICATIONS spec §7.1); publish-now's check alerts nothing.

    Conditional UPDATEs (one per platform, for the reason text), so it is safe against a
    concurrent sweep or a late outcome: a publish that finishes after the sweep still
    records its real result.
    """
    from sqlalchemy import case, func

    cutoff = (now or _now()) - POSTING_LEASE
    is_stale: tuple[Any, ...] = (
        ScheduledPost.status == "posting",
        func.coalesce(ScheduledPost.claimed_at, ScheduledPost.scheduled_for) < cutoff,
    )
    if only_id is not None:
        is_stale += (ScheduledPost.id == only_id,)
    _heal_recorded_successes(db, is_stale=is_stale, only_id=only_id)
    # A success can commit after the heal pass: the failure never lands on one (#355).
    is_stale += (~_has_published_ledger_row(),)
    stale_ids = (
        [str(i) for (i,) in db.query(ScheduledPost.id).filter(*is_stale).all()] if automatic else []
    )
    recovered = 0
    for (platform,) in db.query(ScheduledPost.platform).filter(*is_stale).distinct().all():
        reason = f"{_STALE_REASON_PREFIX} — check {_platform_label(platform)} before retrying."
        recovered += (
            db.query(ScheduledPost)
            .filter(*is_stale, ScheduledPost.platform == platform)
            .update(
                {
                    ScheduledPost.status: "failed",
                    ScheduledPost.error_message: reason,
                    ScheduledPost.retry_count: case(
                        (ScheduledPost.retry_count < MAX_RETRIES, MAX_RETRIES),
                        # Past the cap still counts the attempt: retry_count is the row's
                        # attempt version (publish_now's expected_retry_count).
                        else_=ScheduledPost.retry_count + 1,
                    ),
                },
                synchronize_session=False,
            )
        )
    db.commit()
    if recovered:
        logger.warning("Failed %d scheduled post(s) stuck in 'posting'", recovered)
    for sp_id in stale_ids if recovered else []:
        # The sweep is committed: a failed re-read costs only this post's alert. It is
        # rolled back (nothing is pending), so process_due's tick goes on (Postgres
        # aborts the transaction on a failed read).
        try:
            # populate_existing: the bulk UPDATE bypassed any copy in the identity map.
            swept = (
                db.query(ScheduledPost)
                .populate_existing()
                .filter(ScheduledPost.id == sp_id)
                .first()
            )
            # A success recorded after the failure commit means the post is live: no
            # alert, and the row says posted (BUGS #355).
            if swept is not None and _reconcile_from_ledger(db, sp_id):
                db.commit()
                continue
            # Only a row this sweep failed carries its reason: a late publisher that
            # recorded a real outcome between the read and the UPDATE left its own error.
            if (
                swept is not None
                and swept.status == "failed"
                and (swept.error_message or "").startswith(_STALE_REASON_PREFIX)
            ):
                notify_publish_outcome(db, swept, automatic=True, outcome_unknown=True)
        except Exception:  # noqa: BLE001 - alerts must never break the caller
            logger.exception("Could not re-read swept post %s for its alert", sp_id)
            rollback_quietly(db, f"re-reading swept post {sp_id}")
    return recovered


def scheduled_post_is_active(sp: ScheduledPost, now: Optional[datetime] = None) -> bool:
    """Whether the worker will still act on this scheduled post (Decision #220).

    The single source of truth for the retry policy so the frontend/calendar can distinguish
    "will still be attempted" from "gave up" WITHOUT reimplementing it. Kept exactly in sync
    with ``process_due``'s selection:
      * ``pending``  → active (awaiting its scheduled time)
      * ``posted``   → inactive (terminal success)
      * ``failed``   → active only if still retryable — under the retry cap AND within the
        retry window (``scheduled_for >= now - RETRY_WINDOW``); otherwise exhausted.
      * anything else → inactive (terminal/unknown).

    No ``next_attempt_at`` is exposed: the worker retries on its next tick with no per-post
    backoff schedule, so any such timestamp would be fabricated/misleading.
    """
    if sp.status == "pending":
        return True
    if sp.status == "failed":
        now = now or _now()
        scheduled_for = sp.scheduled_for
        if scheduled_for is None:
            return False
        if scheduled_for.tzinfo is None:  # normalize a naive (e.g. SQLite) timestamp to UTC
            scheduled_for = scheduled_for.replace(tzinfo=timezone.utc)
        within_window = scheduled_for >= now - RETRY_WINDOW
        return sp.retry_count < MAX_RETRIES and within_window
    return False


def process_due(db: Session, limit: int = 25) -> dict:
    """Publish pending posts whose time has come, and retry recent failures.

    Intended to be called ~every minute by a scheduled worker. Returns a summary.
    """
    now = _now()
    # processed/published/failed/retried count only posts this tick claimed; "skipped" is
    # those another worker claimed first (BUGS #290), "recovered" the stranded ones failed.
    summary = {"published": 0, "failed": 0, "retried": 0, "processed": 0, "skipped": 0}
    summary["recovered"] = fail_stale_posting(db, now, automatic=True)

    pending: List[ScheduledPost] = (
        _due_query(db, ["pending"])
        .filter(ScheduledPost.scheduled_for <= now)
        .order_by(ScheduledPost.scheduled_for.asc())
        .limit(limit)
        .all()
    )
    for sp in pending:
        if not _claim(db, sp, cron=True):
            summary["skipped"] += 1
            continue
        _send_claimed(db, sp, automatic=True)
        summary["processed"] += 1
        summary["published" if sp.status == "posted" else "failed"] += 1

    # Retry recent failures under the retry cap (same window as scheduled_post_is_active).
    cutoff = now - RETRY_WINDOW
    failed: List[ScheduledPost] = (
        _due_query(db, ["failed"])
        .filter(
            ScheduledPost.retry_count < MAX_RETRIES,
            ScheduledPost.scheduled_for >= cutoff,
        )
        .order_by(ScheduledPost.scheduled_for.asc())
        .limit(limit)
        .all()
    )
    for sp in failed:
        if not _claim(db, sp, cron=True):
            summary["skipped"] += 1
            continue
        _send_claimed(db, sp, automatic=True)
        summary["processed"] += 1
        summary["retried"] += 1
        if sp.status == "posted":
            summary["published"] += 1
    return summary
