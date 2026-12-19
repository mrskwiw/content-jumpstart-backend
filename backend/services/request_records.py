"""MEDIA-FOLLOWUPS C: claim a request before working on it, and refuse duplicates.

A charged request (image posts today, visuals later) first **claims** its
(user, scope, idempotency key) in ``request_records``, in its own short committed
transaction, before any model call. A second request with the same key then
replays the completed result, gets ``InProgress`` while the first is running, or
reclaims a ``failed`` (or stale) claim. So one key is never worked on twice.

``check_duplicate`` then refuses an identical request (same ``request_hash``)
sent under *another* key, as two browser tabs each minting their own key would:
while the earlier one is in progress, or for ``DUPLICATE_WINDOW`` after it
completed. The caller may skip that check when the user asks for a second copy.

Concurrency: ``claim`` takes the same per-user row lock as the image-posts
confirm (a no-op UPDATE on ``users``) before reading or writing, so a user's
claims are serialized and their ``created_at`` order is their commit order.
``check_duplicate`` only looks at records claimed *before* the caller's own, so of
two identical requests racing, the first claimer proceeds and only the second is
refused, never both.

Transactions: ``claim`` and ``fail`` commit on their own; ``complete`` is added to
the caller's transaction so the record turns ``completed`` in the same commit as
the work it records.

Attempt token: a claim's ``created_at`` (set under the user lock) identifies that
attempt. ``claim_attempt`` returns it, and ``complete`` / ``fail`` only change a
record that is still ``in_progress`` *and* still carries that token. So a worker
whose stale claim was taken over can't complete or fail the newer claim, and a
late ``fail`` can never turn a completed (charged) record back into ``failed``,
which would drop it out of the duplicate window.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple, cast

from sqlalchemy import and_, or_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.models import RequestRecord, User

DUPLICATE_WINDOW = timedelta(minutes=10)  # D9
STALE_CLAIM = timedelta(minutes=15)  # a worker that died mid-request

IN_PROGRESS = "in_progress"
COMPLETED = "completed"
FAILED = "failed"


class InProgress(Exception):
    """The same request (or an identical one with no result yet) is still running."""

    def __init__(self) -> None:
        super().__init__("This request is already being processed")


class ClaimLost(InProgress):
    """Our claim is no longer ours (taken over after going stale, or already ended).

    Raised by ``complete`` so the caller's transaction rolls back instead of
    committing work its record doesn't account for. A subclass of ``InProgress``,
    so it is answered like one (409): another request now owns the key.
    """


class Duplicate(Exception):
    """An identical request just ran (or is running); ``result_ref`` is its result."""

    def __init__(self, result_ref: str) -> None:
        super().__init__("An identical batch was just created")
        self.result_ref = result_ref


def request_hash(payload: Dict[str, Any]) -> str:
    """sha256 of the canonical request (key order doesn't matter)."""
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def record_id(user_id: str, scope: str, key: str) -> str:
    """The record id for a (user, scope, key): deterministic, so callers can find it."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"request-record:{user_id}:{scope}:{key}"))


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime) -> datetime:
    """SQLite hands back naive datetimes; every value here is stored in UTC."""
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _lock_user(db: Session, user_id: str) -> None:
    """Serialize this user's claims (a no-op UPDATE locks on SQLite and Postgres)."""
    db.execute(
        update(User)
        .where(User.id == user_id)
        .values(credit_balance=User.credit_balance)
        .execution_options(synchronize_session=False)
    )


def claim(
    db: Session,
    *,
    user_id: str,
    scope: str,
    key: Optional[str],
    req_hash: str,
    result_ref: Optional[str] = None,
) -> Optional[RequestRecord]:
    """Claim (user, scope, key); ``claim_attempt`` without the attempt token."""
    existing, _attempt = claim_attempt(
        db, user_id=user_id, scope=scope, key=key, req_hash=req_hash, result_ref=result_ref
    )
    return existing


def claim_attempt(
    db: Session,
    *,
    user_id: str,
    scope: str,
    key: Optional[str],
    req_hash: str,
    result_ref: Optional[str] = None,
) -> Tuple[Optional[RequestRecord], Optional[datetime]]:
    """Claim (user, scope, key) before any work, committing at once.

    Returns ``(completed_record, None)`` for a replay, or ``(None, attempt)`` when
    the key is newly claimed; ``attempt`` is the claim's ``created_at``, to pass to
    ``complete`` / ``fail`` so they only touch this attempt's claim. The completed
    record is a detached snapshot taken under the lock; pass its ``created_at`` to
    ``release_completed``.

    Returns the existing ``completed`` record for a replay, or ``None`` when the
    key is newly claimed (a ``failed`` record, or an ``in_progress`` one older than
    ``STALE_CLAIM``, is reclaimed). Raises ``InProgress`` while another request
    holds the key. ``result_ref`` is the result the claimer will produce, when it
    is known up front (image posts: the run id), so an identical twin can be told
    where to look. Without a key a fresh one is generated: no replay is possible,
    but the duplicate window still applies.
    """
    key = key or uuid.uuid4().hex
    rid = record_id(user_id, scope, key)
    outcome: Optional[RequestRecord] = None
    busy = False
    try:
        _lock_user(db, user_id)
        now = _now()
        rec = db.get(RequestRecord, rid, populate_existing=True)
        if rec is None:
            db.add(
                RequestRecord(
                    id=rid,
                    user_id=user_id,
                    scope=scope,
                    idempotency_key=key,
                    request_hash=req_hash,
                    status=IN_PROGRESS,
                    result_ref=result_ref,
                    created_at=now,
                    updated_at=now,
                )
            )
        elif rec.status == COMPLETED:
            # Detach it so the commit doesn't expire it: its created_at stays the
            # token observed under the lock (``release_completed``), never a later
            # reclaim's value reloaded on access.
            db.expunge(rec)
            outcome = rec
        elif rec.status == IN_PROGRESS and now - _aware(cast(datetime, rec.created_at)) < (
            STALE_CLAIM
        ):
            busy = True
        else:  # failed, or a stale claim whose worker died: take it over
            setattr(rec, "status", IN_PROGRESS)
            setattr(rec, "request_hash", req_hash)
            setattr(rec, "result_ref", result_ref)
            setattr(rec, "created_at", now)
            setattr(rec, "updated_at", now)
        db.commit()  # releases the user lock
    except IntegrityError:
        # Only reachable if a twin inserted the key without the user lock.
        db.rollback()
        raise InProgress()
    except Exception:
        db.rollback()
        raise
    if busy:
        raise InProgress()
    if outcome is not None:
        return outcome, None
    return None, now


def check_duplicate(
    db: Session,
    *,
    user_id: str,
    scope: str,
    req_hash: str,
    exclude_key: Optional[str],
) -> None:
    """Refuse an identical request made under another key.

    Raises ``Duplicate(result_ref)`` for an earlier record with the same hash that
    is ``in_progress`` (not stale) or ``completed`` within ``DUPLICATE_WINDOW``; an
    ``in_progress`` one with no ``result_ref`` raises ``InProgress``. Only records
    claimed before the caller's own (``exclude_key``) count, so the first of two
    racing twins is never refused because of the second.
    """
    now = _now()
    q = db.query(RequestRecord).filter(
        RequestRecord.user_id == user_id,
        RequestRecord.scope == scope,
        RequestRecord.request_hash == req_hash,
        or_(
            and_(
                RequestRecord.status == COMPLETED,
                RequestRecord.updated_at >= now - DUPLICATE_WINDOW,
            ),
            and_(
                RequestRecord.status == IN_PROGRESS,
                RequestRecord.created_at >= now - STALE_CLAIM,
            ),
        ),
    )
    if exclude_key is not None:
        q = q.filter(
            or_(
                RequestRecord.idempotency_key.is_(None),
                RequestRecord.idempotency_key != exclude_key,
            )
        )
        own = db.get(RequestRecord, record_id(user_id, scope, exclude_key))
        if own is not None:
            q = q.filter(
                or_(
                    RequestRecord.created_at < own.created_at,
                    and_(
                        RequestRecord.created_at == own.created_at,
                        RequestRecord.id < own.id,
                    ),
                )
            )
    for rec in q.order_by(RequestRecord.created_at.desc()).all():
        ref = cast(Optional[str], rec.result_ref)
        if ref:
            raise Duplicate(ref)
        if rec.status == IN_PROGRESS:
            raise InProgress()


def _own_claim(record_id: str, attempt: Optional[datetime]) -> Any:
    """WHERE clause: this record, still in progress, and (given a token) this attempt."""
    cond = and_(RequestRecord.id == record_id, RequestRecord.status == IN_PROGRESS)
    if attempt is not None:
        cond = and_(cond, RequestRecord.created_at == attempt)
    return cond


def complete(
    db: Session, record_id: str, result_ref: str, *, attempt: Optional[datetime] = None
) -> None:
    """Mark our claim completed in the caller's transaction (no commit).

    Raises ``ClaimLost`` when the record is no longer our in-progress claim, so the
    caller rolls back rather than committing a batch its record doesn't cover.
    """
    res = db.execute(
        update(RequestRecord)
        .where(_own_claim(record_id, attempt))
        .values(status=COMPLETED, result_ref=result_ref, updated_at=_now())
        .execution_options(synchronize_session=False)
    )
    if cast(Any, res).rowcount != 1:
        raise ClaimLost()


def fail(db: Session, record_id: str, *, attempt: Optional[datetime] = None) -> None:
    """Mark our claim failed and commit, discarding the caller's pending work.

    A failed record is reclaimed by the next request with its key. A record that
    is no longer our in-progress claim (completed, or taken over) is left alone.
    """
    db.rollback()
    try:
        db.execute(
            update(RequestRecord)
            .where(_own_claim(record_id, attempt))
            .values(status=FAILED, updated_at=_now())
            .execution_options(synchronize_session=False)
        )
        db.commit()
    except Exception:
        db.rollback()
        raise


def release_completed(db: Session, record_id: str, *, observed: datetime) -> None:
    """Free a completed record whose result is gone, so its key can be reclaimed.

    ``observed`` is the ``created_at`` of the completion the caller saw. Only that
    completion is released: if a twin already released, reclaimed and completed
    the key again, its newer (charged) record is left alone.
    """
    db.rollback()
    try:
        db.execute(
            update(RequestRecord)
            .where(
                RequestRecord.id == record_id,
                RequestRecord.status == COMPLETED,
                RequestRecord.created_at == observed,
            )
            .values(status=FAILED, updated_at=_now())
            .execution_options(synchronize_session=False)
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
