"""
Generator API endpoints.

Handles content generation, regeneration, and export operations.
"""

import asyncio
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional, Union, cast

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from pydantic import BaseModel, field_validator
from sqlalchemy import String, and_, cast as sql_cast, func, or_, text
from sqlalchemy.orm import Session

from backend.database import get_db, SessionLocal
from backend.middleware.auth_dependency import get_current_user
from backend.models import User
from backend.models.project import Project
from backend.models.credit import CreditTransaction
from backend.models.post import Post
from backend.models.run import Run
from backend.models.research_result import ResearchResult
from backend.schemas.run import RunResponse, LogEntry, RUN_OUTCOME_PENDING_MESSAGE
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from backend.schemas.deliverable import DeliverableResponse
from backend.services import crud
from backend.services.generator_service import _regeneration_platform, generator_service
from backend.utils.logger import logger
from backend.services.project_status import advance_project_status, status_after_generation
from backend.utils.query_cache import invalidate_related_caches
from backend.utils.http_rate_limiter import strict_limiter, standard_limiter, READ_LIMIT
from src.validators.prompt_injection_defense import sanitize_prompt_input
from src.utils.template_parser import template_parser
from backend.services import credit_service
from backend.services.notification_events import notify_generation, rollback_quietly
from backend.services.account_state import AccountSuspendedError
from backend.services.credit_service import CreditPoolBusyError, InsufficientCreditsError
from backend.services.run_guard import (
    ACTIVE_RUN_STATUSES,
    DELIVERED_LOG_PREFIX,
    delivered_from_logs,
)
from backend.pricing.credit_pricing import get_content_cost
from backend.services.template_prerequisites import (
    check_template_prerequisites,
    TEMPLATE_IDS,
)

router = APIRouter()


def _generation_credit_cost(num_posts: int, target_platform: Optional[str]) -> int:
    """Credits for generating/regenerating ``num_posts`` posts on ``target_platform``.

    Bug #246: this used to hardcode ``get_content_cost("blog_post")`` (20 cr/post)
    for every run regardless of platform, so the default social-post flow (e.g.
    LinkedIn) was charged 4x the intended ``social_post`` rate (5 cr/post). Blog
    is the only long-form content type; everything else is the flagship
    short-form social post.
    """
    content_type = "blog_post" if (target_platform or "").lower() == "blog" else "social_post"
    return num_posts * get_content_cost(content_type)


# BUGS #273: generation moves the project generating → qa (ready for content review,
# the step after "generating" in the dashboard's StatusProgressBar), and restores the
# prior status when the run fails.
PROJECT_STATUS_GENERATING = "generating"
PROJECT_STATUS_AFTER_GENERATION = "qa"
_TERMINAL_RUN_STATUSES = ("succeeded", "partial", "failed")


def _restorable_status(prior_status: Optional[str]) -> str:
    """The status to restore after a failed run.

    A project already left at ``generating`` (by a crashed earlier run) has no
    meaningful prior state, so it falls back to ``draft``.
    """
    if not prior_status or prior_status == PROJECT_STATUS_GENERATING:
        return "draft"
    return prior_status


# A pending/running run younger than this blocks a new generation of the same
# project. Older ones are treated as stuck (a crashed or hung worker): the next
# generation marks them superseded and takes over, so a project can't be locked
# forever. A normal 30-post run takes about a minute.
GENERATION_LOCK_MINUTES = 60
SUPERSEDED_MESSAGE = "Superseded: no result after {minutes} minutes; a new generation started"
# BUGS #286: runs the reconciler closed. Like a superseded run, a reconciled run no
# longer owns its project's status.
RECONCILED_PREFIX = "Reconciled:"
# Older stuck runs are left for a person to settle, except marked regenerations,
# which settle exactly at any age (Codex review of aef500b).
RECONCILE_LOOKBACK_DAYS = 7
# A settlement claim older than this (its reconciler died mid-way) can be taken
# over and resumed; every step is idempotent (Codex review of 9138460).
RECONCILE_LEASE_MINUTES = 10
SETTLING_MESSAGE = RECONCILED_PREFIX + " settlement in progress ({reason})"
# Generation is cut off well before GENERATION_LOCK_MINUTES, so a live worker can't
# still be publishing posts when the reconciler treats its run as dead.
GENERATION_TIMEOUT_MINUTES = 45
PRIOR_STATUS_LOG_PREFIX = "Project status before generation: "
_RUN_REFUND_TYPES = ("run_refund", "run_partial_refund", "run_reconcile_refund")
_GENERATION_DEBIT = re.compile(r"^Post generation: (\d+) posts$")
_REGENERATION_DEBIT = re.compile(r"^Post regeneration: (\d+) posts$")
# Written when a regeneration run starts. Its replacements commit together with
# their delivered count (``record_delivery``), so a marked run with no count
# delivered nothing; the posts listed are guarded against a second paid attempt
# while the run is unresolved (Codex review of ff9c1d2).
REGENERATION_LOG_PREFIX = "Regenerating posts: "


def _set_project_status(
    db: Session,
    project_id: str,
    new_status: str,
    *,
    only_if: Optional[str] = None,
    owner_run_id: Optional[str] = None,
    unless_active_run: bool = False,
) -> bool:
    """Write a project's status (and ``updated_at``) without failing the caller.

    Updates the row in the caller's session, not through ``crud.update_project``:
    that mutates the object from the cross-session project cache, which can fail
    on refresh from a different session and silently drop the write (Codex review
    of ef62b85). With ``only_if`` the write is a single conditional UPDATE, so a
    status someone changed in the meantime is never overwritten (Codex review of
    011fdf0). Errors are logged, not raised: a status write must never fail a
    finished run or block a refund.

    Ownership guards (Codex review of 891d214) are checked under the project row
    lock that ``_start_generation_run`` takes to claim, so a takeover can't land
    between the check and the write:

    - ``owner_run_id``: skip if that run was superseded or reconciled, because a
      newer generation or the reconciler owns the status now.
    - ``unless_active_run``: skip if any run of the project is pending or running.

    Returns:
        True when a row was updated.
    """
    try:
        if owner_run_id is not None or unless_active_run:
            db.query(Project).filter(
                Project.id == project_id
            ).populate_existing().with_for_update().first()
            if owner_run_id is not None:
                error = db.query(Run.error_message).filter(Run.id == owner_run_id).scalar()
                if (error or "").startswith(("Superseded:", RECONCILED_PREFIX)):
                    db.rollback()
                    return False
            if unless_active_run and (
                db.query(Run.id)
                .filter(Run.project_id == project_id, Run.status.in_(["pending", "running"]))
                .first()
                is not None
            ):
                db.rollback()
                return False
        query = db.query(Project).filter(Project.id == project_id)
        if only_if is not None:
            query = query.filter(Project.status == only_if)
        updated = query.update(
            {Project.status: new_status, Project.updated_at: func.now()},
            synchronize_session=False,
        )
        db.commit()
        invalidate_related_caches("project", "projects", "client")
        return bool(updated)
    except Exception as err:
        logger.error(f"Failed to set project {project_id} status to {new_status}: {err}")
        db.rollback()
        return False


def _start_generation_run(
    db: Session, project_id: str, is_batch: bool
) -> Optional[tuple[Run, str]]:
    """Claim the project (-> ``generating``) and create its pending run, atomically.

    One generation per project at a time (BUGS #273; Codex reviews of 011fdf0 and
    35923d3). The project row is locked (``SELECT ... FOR UPDATE``) for the whole
    check-claim-insert transaction, so a concurrent request waits, then sees this
    request's run and is refused. A pending/running run younger than
    ``GENERATION_LOCK_MINUTES`` blocks the claim; older ones are marked superseded
    in the same transaction, and their worker then leaves the project status
    alone (``_run_owns_project_status``).

    Returns:
        ``(run, prior_status)``, or None when another generation owns the project.
    """
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=GENERATION_LOCK_MINUTES)
    try:
        locked = (
            db.query(Project)
            .filter(Project.id == project_id)
            .populate_existing()
            .with_for_update()
            .first()
        )
        if locked is None:
            db.rollback()
            return None
        prior_status = cast(str, locked.status)
        unfinished = db.query(Run).filter(
            Run.project_id == project_id, Run.status.in_(["pending", "running"])
        )
        if unfinished.filter(Run.started_at >= cutoff).first():
            db.rollback()
            return None
        if prior_status == PROJECT_STATUS_GENERATING:
            # ``generating`` is an earlier run's claim, not the project's real status:
            # a stalled run being taken over, or one already closed whose settlement
            # hasn't restored the project yet. Carry forward the status that run
            # would restore: ``qa`` if it recorded delivered posts, else the status
            # it recorded before it ran. Regenerations record neither and are skipped
            # with no limit, so newer ones can't hide the claim's run (Codex reviews
            # of f3014e6, 5f1096d and 2ec05c1).
            carried_status = _claimed_run_status(db, project_id)
            if carried_status:
                prior_status = carried_status
        unfinished.filter(Run.started_at < cutoff).update(
            {
                Run.status: "failed",
                Run.error_message: SUPERSEDED_MESSAGE.format(minutes=GENERATION_LOCK_MINUTES),
            },
            synchronize_session=False,
        )
        db.query(Project).filter(Project.id == project_id).update(
            {Project.status: PROJECT_STATUS_GENERATING, Project.updated_at: func.now()},
            synchronize_session=False,
        )
        run = Run(
            id=f"run-{uuid.uuid4().hex[:12]}",
            project_id=project_id,
            is_batch=is_batch,
            status="pending",
            # The reconciler restores this if the worker dies (Codex review of 9138460).
            logs=[
                {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "message": f"{PRIOR_STATUS_LOG_PREFIX}{prior_status}",
                }
            ],
        )
        db.add(run)
        db.commit()
    except Exception:
        db.rollback()
        raise
    invalidate_related_caches("project", "projects", "client")
    db.refresh(run)
    return run, prior_status


_TAKEOVER_SCAN_PAGE = 25


def _claimed_run_status(db: Session, project_id: str) -> Optional[str]:
    """The status the project's latest generation claim would restore, if any.

    Runs inside the caller's claim transaction, so it never rolls back (that
    would release the project lock). Reads the project's runs newest first, a
    page at a time, and stops at the first generation (the first run with a
    prior-status record): regenerations record none, and there is no total
    cutoff, so newer regenerations can't hide the claim (Codex reviews of
    2ec05c1 and 03e06a8).

    Returns:
        ``qa`` when that generation delivered posts, else the status it recorded.
        A legacy run with no delivered count is judged by its saved posts, as the
        reconciler does (Codex review of 03e06a8).
    """
    offset = 0
    while True:
        page = (
            db.query(Run.id, Run.logs)
            .filter(Run.project_id == project_id)
            .order_by(Run.started_at.desc(), Run.id.desc())
            .offset(offset)
            .limit(_TAKEOVER_SCAN_PAGE)
            .all()
        )
        for stale_id, stale_logs in page:
            carried = _prior_status_from_logs(stale_logs)
            if not carried:
                continue
            delivered = delivered_from_logs(stale_logs)
            if delivered is None:
                delivered = (
                    db.query(func.count(Post.id))
                    .filter(Post.run_id == stale_id, Post.is_placeholder.isnot(True))
                    .scalar()
                )
            return status_after_generation(carried) if delivered else carried
        if len(page) < _TAKEOVER_SCAN_PAGE:
            return None
        offset += _TAKEOVER_SCAN_PAGE


def _debit_recorded(db: Session, run_id: str) -> Optional[bool]:
    """Whether the generation debit for this run is in the credit ledger (None: unknown)."""
    try:
        return (
            db.query(CreditTransaction.id)
            .filter(
                CreditTransaction.reference_id == run_id,
                CreditTransaction.reference_type == "run",
            )
            .first()
            is not None
        )
    except Exception as err:
        logger.error(f"Could not check the ledger for run {run_id}'s debit: {err}")
        db.rollback()
        return None


def _release_unpaid_run(
    db: Session, run_id: str, project_id: str, prior_status: str, reason: Exception
) -> None:
    """Delete a run that was never paid for and release its project claim.

    One transaction under the project row lock: while the run exists it blocks
    new claims, so deleting it and restoring the status together means a retry
    can't claim in between and have its ``generating`` overwritten (Codex review
    of 891d214).
    """
    logger.info(f"Run {run_id} not charged ({reason.__class__.__name__}); releasing the claim")
    try:
        db.query(Project).filter(
            Project.id == project_id
        ).populate_existing().with_for_update().first()
        db.query(Run).filter(Run.id == run_id).delete(synchronize_session=False)
        db.query(Project).filter(
            Project.id == project_id, Project.status == PROJECT_STATUS_GENERATING
        ).update(
            {Project.status: _restorable_status(prior_status), Project.updated_at: func.now()},
            synchronize_session=False,
        )
        db.commit()
        invalidate_related_caches("project", "projects", "client")
    except Exception as err:
        logger.error(f"Could not release unpaid run {run_id}: {err}")
        db.rollback()


def _run_owns_project_status(db: Session, run_id: str) -> bool:
    """False once a newer generation superseded this run (it may still finish)."""
    try:
        error = db.query(Run.error_message).filter(Run.id == run_id).scalar()
    except Exception as err:
        logger.error(f"Could not read run {run_id} ownership: {err}")
        db.rollback()
        return True
    return not (error or "").startswith(("Superseded:", RECONCILED_PREFIX))


def _recorded_delivery(db: Session, run_id: str) -> tuple[bool, Optional[int]]:
    """The delivered count the service recorded with the posts.

    Returns:
        ``(readable, count)``: ``(True, None)`` means no count was recorded (a
        legacy run or nothing saved), so counting posts is safe; ``(False,
        None)`` means the read failed and delivery is unknown. A failed read
        must not fall back to counting posts, which a later paid regeneration
        may have repaired (Codex review of 2ec05c1).
    """
    try:
        db.rollback()  # a fresh read, after the service's failed transaction
        # Locked read: a commit whose acknowledgement was lost can still be finishing
        # on the server, holding this row's lock. Waiting for it means the read sees
        # its outcome, not the logs from before it (Codex review of 03e06a8). A lock
        # timeout is a failed read: delivery unknown.
        _bound_lock_wait(db)
        logs = db.query(Run.logs).filter(Run.id == run_id).with_for_update().scalar()
        return True, delivered_from_logs(logs)
    except Exception as err:
        logger.error(f"Could not read run {run_id}'s recorded delivery: {err}")
        db.rollback()
        return False, None


SETTLEMENT_LOCK_TIMEOUT = "5s"


def _bound_lock_wait(db: Session) -> None:
    """Cap how long this transaction waits for a row lock (Postgres only).

    Settlement runs on the API's event loop, so an unbounded ``FOR UPDATE``
    behind a stuck transaction would stall unrelated requests. ``SET LOCAL``
    lasts until the transaction ends, so the settlement writes that follow are
    bounded too. A timeout raises, which callers treat as "unknown": flagged
    or retried, never refunded (Codex review of 50569f8).
    """
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text(f"SET LOCAL lock_timeout = '{SETTLEMENT_LOCK_TIMEOUT}'"))


def _count_saved_posts(db: Session, run_id: str, *, include_deleted: bool = False) -> Optional[int]:
    """Usable posts this run committed, read fresh (None if the read fails).

    The service commits posts and then runs more queries that can raise; a
    failure after the commit must not be refunded as if nothing was delivered
    (Codex review of 35923d3). The reconciler passes ``include_deleted``: a post
    the customer deleted afterwards was still delivered, so deleting posts can't
    turn a run into a refund (Codex review of 9138460).
    """
    try:
        db.rollback()
        query = db.query(func.count(Post.id)).filter(
            Post.run_id == run_id, Post.is_placeholder.isnot(True)
        )
        if not include_deleted:
            query = query.filter(Post.is_deleted.is_(False))
        return query.scalar()
    except Exception as err:
        logger.error(f"Could not count saved posts for run {run_id}: {err}")
        db.rollback()
        return None


def _restore_after_failed_run(
    db: Session, project_id: str, prior_status: Optional[str], run_id: Optional[str] = None
) -> None:
    """Undo ``generating`` after a failed run, unless the status changed since.

    The write is conditional on the project still being ``generating``, so a
    status a user set mid-run is kept.
    """
    _set_project_status(
        db,
        project_id,
        _restorable_status(prior_status),
        only_if=PROJECT_STATUS_GENERATING,
        owner_run_id=run_id,
    )


def _refund_undelivered_posts(
    db: Session,
    *,
    user_id: str,
    run_id: str,
    charged_posts: int,
    delivered_posts: int,
    target_platform: Optional[str],
    action: str,
) -> tuple[int, int]:
    """Refund the posts that were paid for but not delivered (partial-failure refund).

    Refunds ``charged_posts - delivered_posts`` posts at the rate they were charged,
    never more than was charged and never a negative amount. Errors are logged, not
    raised, so a refund problem cannot flip a finished run to failed.

    Returns:
        ``(refunded, owed_but_failed)``: credits refunded, and credits that were
        owed but whose refund write failed (for the run log, so it can be settled
        by hand).
    """
    undelivered = max(0, min(charged_posts, charged_posts - delivered_posts))
    amount = _generation_credit_cost(undelivered, target_platform) if undelivered else 0
    if amount <= 0:
        return 0, 0
    if not _lock_run_for_settlement(db, run_id):
        return 0, -amount  # can't serialize with other settlers: don't credit blindly
    already = _refund_recorded(db, run_id)
    if already is True:  # the reconciler settled it (BUGS #286)
        db.rollback()
        logger.info(f"Run {run_id} already refunded; skipping the partial refund")
        return 0, 0
    if already is None:
        return 0, -amount  # ledger unreadable (Codex review of f3014e6)
    try:
        credit_service.refund_credits(
            db=db,
            user_id=user_id,
            amount=amount,
            description=f"Refund for {undelivered} {action} post(s) that failed (run {run_id})",
            reference_id=run_id,
            reference_type="run_partial_refund",
        )
        logger.info(f"Refunded {amount} credits to user {user_id} for {undelivered} failed posts")
        return amount, 0
    except Exception as refund_err:
        logger.error(f"Failed partial refund of {amount} credits for run {run_id}: {refund_err}")
        db.rollback()
        # refund_credits commits before it re-reads the row, so an error can come
        # after the credit landed. Check the ledger before calling it owed, or the
        # run log would ask an operator to credit the user twice.
        recorded = _partial_refund_recorded(db, run_id)
        if recorded is True:
            return amount, 0
        if recorded is None:
            return 0, -amount  # outcome unknown: reconcile, don't credit blindly
        other = _refund_recorded(db, run_id)
        if other is True:
            return 0, 0  # another settler refunded it (the unique index rejected ours)
        if other is None:
            return 0, -amount
        return 0, amount


def _lock_run_for_settlement(db: Session, run_id: str) -> bool:
    """Lock the run row until the next commit (``SELECT ... FOR UPDATE``).

    Every refund path (worker partial, worker failure, reconciler) takes this
    lock, then checks the ledger, then refunds; ``refund_credits`` commits, which
    releases it. A second path waits, then sees the first refund, so one charge
    is never refunded twice (Codex review of 9138460). The caller must not
    commit or roll back between the lock and the refund.

    Returns:
        False when the lock failed (e.g. a lock timeout while another settler
        holds it). The caller must not refund then: the other settler's refund
        may be uncommitted (Codex review of f3014e6). The ledger's unique index
        on run refunds is the backstop.
    """
    try:
        _bound_lock_wait(db)
        db.query(Run.id).filter(Run.id == run_id).with_for_update().first()
        return True
    except Exception as err:
        logger.error(f"Could not lock run {run_id} for settlement: {err}")
        db.rollback()
        return False


def _refund_recorded(db: Session, run_id: str) -> Optional[bool]:
    """Whether any refund for this run is in the credit ledger (None: unknown).

    A run is refunded at most once, whichever path gets there first: the worker's
    own settlement or the reconciler (BUGS #286).
    """
    try:
        return (
            db.query(CreditTransaction.id)
            .filter(
                CreditTransaction.reference_id == run_id,
                CreditTransaction.reference_type.in_(_RUN_REFUND_TYPES),
            )
            .first()
            is not None
        )
    except Exception as err:
        logger.error(f"Could not check the ledger for run {run_id}'s refunds: {err}")
        db.rollback()
        return None


def _partial_refund_recorded(db: Session, run_id: str) -> Optional[bool]:
    """Whether a partial refund for this run is in the credit ledger (None: unknown)."""
    try:
        return (
            db.query(CreditTransaction.id)
            .filter(
                CreditTransaction.reference_id == run_id,
                CreditTransaction.reference_type == "run_partial_refund",
            )
            .first()
            is not None
        )
    except Exception as err:
        logger.error(f"Could not check the ledger for run {run_id}: {err}")
        db.rollback()
        return None


#: Service marker appended to a failed run's error text when its refund landed;
#: ``backend.schemas.run.public_run_error`` maps it to curated copy (final review I1).
REFUNDED_MARKER = "REFUNDED: {amount} credits"
REFUNDED_UNDELIVERED_MARKER = "REFUNDED: {amount} credits for undelivered posts"


def _failed_run_error_text(error: Exception, warning: Optional[str], note: Optional[str]) -> str:
    """The stored error text for a failed run: the exception plus any settlement marker.

    Args:
        error: The exception the run raised (kept for logs; never shown to users).
        warning: A refund-failed/uncertain marker from the settlement, if any.
        note: A refund-succeeded marker from the settlement, if any.

    Returns:
        ``str(error)`` followed by the warning, else the note, when present.
    """
    marker = warning or note
    return str(error) + (f" {marker}" if marker else "")


def _settle_failed_run(
    db: Session,
    *,
    user_id: str,
    run_id: str,
    charged_posts: int,
    delivered_posts: Optional[int],
    partial_settled: bool,
    target_platform: Optional[str],
    action: str,
) -> Optional[str]:
    """Refund a run that raised; return only the warning (see ``_settle_failed_run_outcome``).

    Returns:
        A warning for the run's error message when the refund failed or its
        outcome is unknown, else None.
    """
    warning, _note = _settle_failed_run_outcome(
        db,
        user_id=user_id,
        run_id=run_id,
        charged_posts=charged_posts,
        delivered_posts=delivered_posts,
        partial_settled=partial_settled,
        target_platform=target_platform,
        action=action,
    )
    return warning


def _settle_failed_run_outcome(
    db: Session,
    *,
    user_id: str,
    run_id: str,
    charged_posts: int,
    delivered_posts: Optional[int],
    partial_settled: bool,
    target_platform: Optional[str],
    action: str,
) -> tuple[Optional[str], Optional[str]]:
    """Refund a run that raised.

    Nothing delivered (``delivered_posts is None``): refund the whole charge.
    Posts already saved: settle only the undelivered ones, once. A late error
    (logging, a final read) must not refund posts the customer received
    (Codex review of 011fdf0).

    Returns:
        ``(warning, note)``. ``warning`` is set when the refund failed or its
        outcome is unknown (an operator settles it). ``note`` is a
        ``REFUNDED_MARKER`` when the refund is in the ledger, so the user is
        told the credits came back (final review I1). A refund is never issued
        without the run lock and a readable ledger (Codex review of f3014e6).
    """
    if delivered_posts is not None:
        if partial_settled:
            return None, None
        refunded, owed = _refund_undelivered_posts(
            db,
            user_id=user_id,
            run_id=run_id,
            charged_posts=charged_posts,
            delivered_posts=delivered_posts,
            target_platform=target_platform,
            action=action,
        )
        if owed:
            return _partial_refund_log(0, owed), None
        if refunded > 0:
            return None, REFUNDED_UNDELIVERED_MARKER.format(amount=refunded)
        return None, None
    amount = _generation_credit_cost(charged_posts, target_platform)
    refunded_note = REFUNDED_MARKER.format(amount=amount)
    uncertain = (
        f"⚠️ REFUND UNCERTAIN: a refund of {amount} credits may be owed; check the "
        f"ledger for this run before crediting the user"
    )
    if not _lock_run_for_settlement(db, run_id):
        return uncertain, None
    already = _refund_recorded(db, run_id)
    if already is True:  # the reconciler settled it (BUGS #286)
        db.rollback()
        logger.info(f"Run {run_id} already refunded; skipping the failure refund")
        return None, refunded_note
    if already is None:
        return uncertain, None
    try:
        credit_service.refund_credits(
            db=db,
            user_id=user_id,
            amount=amount,
            description=f"Refund for failed run {run_id} ({action} posts)",
            reference_id=run_id,
            reference_type="run_refund",
        )
        logger.info(f"Refunded {amount} credits to user {user_id}")
        return None, refunded_note
    except Exception as refund_err:
        logger.error(f"Failed to refund credits for run {run_id}: {refund_err}")
        db.rollback()  # release the settlement lock
        recorded = _refund_recorded(db, run_id)
        if recorded is True:
            return None, refunded_note  # it landed (or another settler's did)
        if recorded is None:
            return uncertain, None
        return (
            f"⚠️ REFUND FAILED: {amount} credits are owed for this failed run; "
            f"credit the user manually"
        ), None


def _finish_run(db: Session, run_id: str, **fields: Any) -> bool:
    """Write a worker's terminal run update, only while the run is still active.

    Once the reconciler or a newer generation closed the run, its record (status,
    settlement note) is theirs; a late worker must not flip it back to
    ``succeeded`` or overwrite the note (Codex review of f3014e6). ``None``
    values are skipped, as in ``crud.update_run``. A database error is retried
    once, so a transient failure doesn't leave a delivered run ``running`` for
    the reconciler to fail as dead (Codex review of 5f1096d). Errors are logged,
    not raised.

    Returns:
        True when the run was updated.
    """
    for attempt in (1, 2):
        try:
            _bound_lock_wait(db)  # a lock timeout is retried, then left active
            values = {
                getattr(Run, key): value for key, value in fields.items() if value is not None
            }
            if fields.get("status") in _TERMINAL_RUN_STATUSES and "completed_at" not in fields:
                # BUGS #302: "Last successful run" reads completed_at, which no worker wrote.
                values[Run.completed_at] = func.now()
            if fields.get("logs") is not None:
                values[Run.logs] = _with_run_markers(
                    db.query(Run.logs).filter(Run.id == run_id).scalar(), fields["logs"]
                )
            updated = (
                db.query(Run)
                .filter(Run.id == run_id, Run.status.in_(ACTIVE_RUN_STATUSES))
                .update(values, synchronize_session=False)
            )
            db.commit()
        except Exception as err:
            db.rollback()
            if attempt == 1:
                logger.warning(f"Finishing run {run_id} failed ({err}); retrying once")
                continue
            logger.error(
                f"Could not finish run {run_id} after a retry: {err}. It stays active; "
                f"the reconciler will settle it"
            )
            return False
        if not updated:
            logger.warning(f"Run {run_id} was closed before its worker finished; leaving it")
        return bool(updated)
    return False


def _with_run_markers(current_logs: Any, new_logs: list[Any]) -> list[Any]:
    """``new_logs`` with the run's settlement markers carried over from ``current_logs``.

    The prior-status and delivered-count entries are what takeover and the
    reconciler read; a terminal update that replaces the logs must not drop
    them (Codex review of 03e06a8).
    """
    kept = [
        entry
        for entry in current_logs or []
        if isinstance(entry, dict)
        and str(entry.get("message", "")).startswith(
            (PRIOR_STATUS_LOG_PREFIX, DELIVERED_LOG_PREFIX, REGENERATION_LOG_PREFIX)
        )
        and entry not in new_logs
    ]
    return kept + list(new_logs)


def _partial_refund_log(refunded: int, owed_but_failed: int) -> Optional[str]:
    """The run-log line for a partial refund, or None when nothing was owed.

    ``owed_but_failed`` < 0 means the refund's outcome is unknown.
    """
    if refunded:
        return f"Refunded {refunded} credits for posts that failed"
    if owed_but_failed < 0:
        return (
            f"⚠️ REFUND UNCERTAIN: a refund of {-owed_but_failed} credits may not have "
            f"been recorded; check the ledger for this run before crediting the user"
        )
    if owed_but_failed:
        return (
            f"⚠️ REFUND FAILED: {owed_but_failed} credits are owed for posts that "
            f"failed; credit the user manually"
        )
    return None


def _reconcile_note(db: Session, run_id: str) -> Optional[tuple[str, Optional[int], bool, bool]]:
    """Settle one claimed run against the ledger.

    Returns:
        ``(note, delivered_posts, refunded, needs_review)``, or None when the
        settlement can't be decided safely right now (a lock, ledger or post
        read failed, or the refund write failed). The claim's lease is then left
        to expire so a later pass retries; nothing is credited on a guess
        (Codex review of f3014e6).
    """
    try:
        debit = (
            db.query(CreditTransaction)
            .filter(
                CreditTransaction.reference_id == run_id,
                CreditTransaction.reference_type == "run",
            )
            .first()
        )
        logs = db.query(Run.logs).filter(Run.id == run_id).scalar()
    except Exception as err:
        logger.error(f"Reconcile: could not read run {run_id}'s debit: {err}")
        db.rollback()
        return None
    debit_amount = cast(int, debit.amount) if debit is not None else 0
    debit_description = cast(str, debit.description or "") if debit is not None else ""
    debit_user_id = cast(str, debit.user_id) if debit is not None else ""
    # The count recorded in the same commit as the posts: a later paid regeneration
    # rewrites placeholders under this run_id and can't change it (Codex review of
    # f3014e6). Runs saved before that record existed fall back to counting posts.
    delivered = delivered_from_logs(logs)
    marked_regeneration = _regenerated_post_ids(logs) is not None
    if delivered is None and marked_regeneration:
        # Its replacements commit with their count: no count, nothing delivered
        # (Codex review of ff9c1d2).
        delivered = 0
    elif delivered is None:
        # Count before locking: the count starts a fresh transaction.
        delivered = _count_saved_posts(db, run_id, include_deleted=True)
    if debit is None:
        return "No charge was recorded, so nothing was refunded", delivered, False, False
    charged_credits = abs(debit_amount)
    match = _GENERATION_DEBIT.match(debit_description)
    if match is None and marked_regeneration:
        match = _REGENERATION_DEBIT.match(debit_description)
    if match is None:
        # A regeneration from before the start marker replaces existing posts, so
        # its deliveries can't be counted by run; an unrecognised debit can't be
        # settled automatically either.
        return (
            f"⚠️ REFUND NEEDS REVIEW: {charged_credits} credits were charged and the "
            f"delivered posts can't be counted; check this run before crediting the user",
            delivered,
            False,
            True,
        )
    if delivered is None:
        return None
    if not _lock_run_for_settlement(db, run_id):
        return None
    already = _refund_recorded(db, run_id)
    if already is True:
        db.rollback()
        return "Already refunded", delivered, False, False
    if already is None:
        return None
    charged_posts = int(match.group(1))
    per_post = charged_credits // charged_posts if charged_posts else 0
    amount = max(0, min(charged_credits, charged_credits - delivered * per_post))
    if amount == 0:
        db.rollback()
        return "Every charged post was delivered; nothing to refund", delivered, False, False
    undelivered = max(0, charged_posts - delivered)
    try:
        credit_service.refund_credits(
            db=db,
            user_id=debit_user_id,
            amount=amount,
            description=(
                f"Refund for {undelivered} post(s) not delivered: run {run_id} stopped "
                f"without a result"
            ),
            reference_id=run_id,
            reference_type="run_reconcile_refund",
        )
    except Exception as err:
        logger.error(f"Reconcile: refund of {amount} credits for run {run_id} failed: {err}")
        db.rollback()
        # refund_credits commits before it re-reads, so the credit may have landed;
        # if not, a later pass retries (the unique index stops a double refund).
        if _refund_recorded(db, run_id) is not True:
            return None
    logger.info(f"Reconcile: refunded {amount} credits for run {run_id}")
    return (
        f"Refunded {amount} credits for {undelivered} undelivered post(s)",
        delivered,
        True,
        False,
    )


def _notify_run(db: Session, run_id: str, **kwargs: Any) -> None:
    """Alert on a closed run (``notify_generation``); never raises.

    The run is re-read here, inside the guard, so a failed read can't send a
    finished run into the worker's failure path. A failed read is rolled back: every
    caller runs this right after its terminal commit, with nothing pending, and on
    Postgres the aborted transaction would fail the caller's next statement.

    Args:
        db: Session to read and write through.
        run_id: The run that just reached its terminal state.
        **kwargs: Passed to ``notify_generation`` (``ok``, ``refunded``, ``count``,
            ``user_id``).
    """
    try:
        run = db.get(Run, run_id)
    except Exception:  # noqa: BLE001 - alerts must never break the caller
        logger.exception(f"Could not read run {run_id} for its alert")
        rollback_quietly(db, f"reading run {run_id} for its alert")
        return
    if run is not None:
        notify_generation(db, run, **kwargs)


def _reconcilable(cutoff: datetime, now: datetime) -> Any:
    """SQL predicate for runs the reconciler may claim.

    - pending/running and started before ``cutoff`` (the worker is dead);
    - superseded by a newer generation;
    - a settlement claim whose lease expired (its reconciler died mid-way).
    """
    lease_cutoff = now - timedelta(minutes=RECONCILE_LEASE_MINUTES)
    return or_(
        and_(Run.status.in_(["pending", "running"]), Run.started_at < cutoff),
        and_(Run.status == "failed", Run.error_message.like("Superseded:%")),
        and_(
            Run.status == "failed",
            Run.error_message.like(f"{RECONCILED_PREFIX} settlement in progress%"),
            Run.completed_at < lease_cutoff,
        ),
    )


def _regenerated_post_ids(logs: Any) -> Optional[list[str]]:
    """The post ids a regeneration run recorded at its start (None: not recorded)."""
    for entry in logs or []:
        message = entry.get("message", "") if isinstance(entry, dict) else ""
        if message.startswith(REGENERATION_LOG_PREFIX):
            listed = message[len(REGENERATION_LOG_PREFIX) :]
            return [post_id for post_id in listed.split(",") if post_id]
    return None


def _unresolved_regeneration_overlap(db: Session, project_id: str, post_ids: list[str]) -> bool:
    """Whether an active regeneration of this project already covers any of these posts.

    A regeneration whose outcome couldn't be confirmed stays active until the
    reconciler settles it; charging again for the same posts meanwhile would
    bill twice and could overwrite what the first one delivered (Codex review
    of ff9c1d2). There is no age cutoff: an active run can still save, so its
    posts stay claimed until the run is closed, which also fences its saves
    (``lock_active_run``) (Codex review of a4df8f8). The reconciler settles
    marked regenerations of any age, so a dead one can't block its posts
    forever (Codex review of aef500b).
    """
    wanted = set(post_ids)
    active = db.query(Run.logs).filter(
        Run.project_id == project_id,
        Run.status.in_(ACTIVE_RUN_STATUSES),
    )
    return any(wanted.intersection(_regenerated_post_ids(logs) or []) for (logs,) in active)


def _claim_regeneration_run(db: Session, project_id: str, post_ids: list[str]) -> Optional[Run]:
    """Create a regeneration run that claims ``post_ids``, or None if one already does.

    The overlap check and the run (with its post marker) commit in one
    transaction under the project row lock, so two simultaneous requests for
    the same posts can't both pass; and the marker exists before any charge, so
    a crash after the debit still leaves a run the reconciler can settle
    automatically (Codex review of a4df8f8).

    Raises:
        HTTPException: 503 when the project lock can't be taken in time.
    """
    try:
        _bound_lock_wait(db)
        if db.get_bind().dialect.name == "sqlite":
            # SQLite ignores FOR UPDATE; a write takes its database write lock,
            # held until commit, so claims serialize there too (Codex review of
            # d759011).
            db.execute(
                text("UPDATE projects SET id = id WHERE id = :project_id"),
                {"project_id": project_id},
            )
        else:
            db.query(Project.id).filter(Project.id == project_id).with_for_update().first()
        if _unresolved_regeneration_overlap(db, project_id, post_ids):
            db.rollback()
            return None
        run = Run(
            id=f"run-{uuid.uuid4().hex[:12]}",
            project_id=project_id,
            is_batch=False,
            status="pending",
            logs=[
                {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "message": f"{REGENERATION_LOG_PREFIX}{','.join(post_ids)}",
                }
            ],
        )
        db.add(run)
        db.commit()
    except Exception as err:
        db.rollback()
        logger.error(f"Could not claim posts for regeneration in project {project_id}: {err}")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The project is busy. Please try again in a moment.",
        ) from err
    db.refresh(run)
    return run


def _prior_status_from_logs(logs: Any) -> Optional[str]:
    """The project status recorded when the run claimed the project, if any."""
    for entry in logs or []:
        message = entry.get("message", "") if isinstance(entry, dict) else ""
        if message.startswith(PRIOR_STATUS_LOG_PREFIX):
            return message[len(PRIOR_STATUS_LOG_PREFIX) :] or None
    return None


def _finish_reconciliation(
    db: Session, run_id: str, project_id: str, message: str, restore: Optional[str]
) -> bool:
    """Record a reconciled run's outcome and release its project, in one transaction.

    Committing the outcome first would end the settlement lease; a crash before
    the project restore would then leave the project at ``generating`` with no
    pass left to fix it (Codex review of f3014e6). On failure nothing commits and
    the lease expires, so a later pass retries.

    ``restore``: the status to put back if the project is still ``generating``;
    None leaves the project alone. While another run of the project is active
    this returns False, so the pass is retried once that run ends.
    """
    try:
        if restore is not None:
            db.query(Project).filter(
                Project.id == project_id
            ).populate_existing().with_for_update().first()
            active = (
                db.query(Run.id)
                .filter(Run.project_id == project_id, Run.status.in_(ACTIVE_RUN_STATUSES))
                .first()
            )
            if active is not None:
                # Another run is in flight (a new generation that owns the status, or
                # a regeneration that never restores it). Retry after the lease
                # instead of skipping the restore for good (Codex review of 5f1096d).
                db.rollback()
                return False
            db.query(Project).filter(
                Project.id == project_id, Project.status == PROJECT_STATUS_GENERATING
            ).update(
                {Project.status: restore, Project.updated_at: func.now()},
                synchronize_session=False,
            )
        db.query(Run).filter(Run.id == run_id).update(
            {Run.error_message: message}, synchronize_session=False
        )
        db.commit()
    except Exception as err:
        logger.error(f"Reconcile: could not record the outcome for run {run_id}: {err}")
        db.rollback()
        return False
    invalidate_related_caches("project", "projects", "client")
    return True


def _reconcile_run(
    db: Session, run_id: str, cutoff: datetime, now: datetime
) -> Optional[tuple[bool, bool, bool]]:
    """Claim, settle and close one stale run.

    The claim is a conditional UPDATE, so of several reconcilers (or app
    instances) only one settles a given run.

    Returns:
        ``(settled, refunded, needs_review)``, or None when another reconciler
        claimed it. ``settled`` is False when the settlement was deferred: the
        claim's lease expires and a later pass retries.
    """
    row = (
        db.query(Run.project_id, Run.status, Run.error_message, Run.logs)
        .filter(Run.id == run_id)
        .first()
    )
    if row is None:
        return None
    project_id = cast(str, row[0])
    error = cast(Optional[str], row[2]) or ""
    # A run a newer generation superseded doesn't own the project status. A resumed
    # settlement carries the original reason in its in-progress message.
    superseded = error.startswith("Superseded:") or error == SETTLING_MESSAGE.format(
        reason="superseded"
    )
    prior_status = _prior_status_from_logs(row[3])
    try:
        claimed = (
            db.query(Run)
            .filter(Run.id == run_id, _reconcilable(cutoff, now))
            .update(
                {
                    Run.status: "failed",
                    Run.completed_at: now,  # starts (or renews) the settlement lease
                    Run.error_message: SETTLING_MESSAGE.format(
                        reason="superseded" if superseded else "stalled"
                    ),
                },
                synchronize_session=False,
            )
        )
        db.commit()
    except Exception as err:
        logger.error(f"Reconcile: could not claim run {run_id}: {err}")
        db.rollback()
        return None
    if not claimed:
        return None

    settlement = _reconcile_note(db, run_id)
    if settlement is None:
        logger.warning(f"Reconcile: run {run_id} deferred; a later pass retries it")
        return False, False, False
    note, delivered, refunded, needs_review = settlement
    reason = (
        "superseded by a newer generation"
        if superseded
        else f"no result after {GENERATION_LOCK_MINUTES} minutes (the worker stopped)"
    )
    # The dead run still holds the project at ``generating`` unless a newer
    # generation took over. Review opens only for posts known to exist.
    restore = (
        None
        if superseded
        else (
            status_after_generation(prior_status) if delivered else _restorable_status(prior_status)
        )
    )
    if not _finish_reconciliation(
        db, run_id, project_id, f"{RECONCILED_PREFIX} {reason}. {note}", restore
    ):
        return False, refunded, needs_review
    if not superseded:
        # NOTIFICATIONS: the reaper failed a stranded run (after its final commit). A
        # superseded run was replaced by the user's newer generation: no alert. The
        # refund clause holds only when this pass refunded the whole charge: the
        # ``refund_credits`` call in ``_reconcile_note`` (reference_type
        # "run_reconcile_refund") returned refunded=True with nothing delivered.
        _notify_run(db, run_id, ok=False, refunded=bool(refunded and delivered == 0))
    return True, refunded, needs_review


def _within_lookback(started_at: Optional[datetime], floor: datetime) -> bool:
    """Whether a run started on or after ``floor`` (SQLite returns naive UTC)."""
    if started_at is None:
        return False
    if started_at.tzinfo is None:
        started_at = started_at.replace(tzinfo=timezone.utc)
    return started_at >= floor


def reconcile_stale_runs(db: Session, now: Optional[datetime] = None) -> dict[str, int]:
    """Close and settle generation runs whose worker died (BUGS #286).

    A run still pending or running after ``GENERATION_LOCK_MINUTES``, or one a
    newer generation superseded, never reached its worker's own settlement (a
    deploy, restart or crash killed it). Each is closed and refunded for the
    posts it charged for but didn't deliver, at most once across every path:
    runs already refunded are only closed. Regeneration runs are flagged
    ``REFUND NEEDS REVIEW`` instead. A run whose settlement can't be decided
    safely (a lock or read failed) is deferred to a later pass. Runs older than
    ``RECONCILE_LOOKBACK_DAYS`` are left alone, except marked regenerations: they
    settle exactly at any age, and until they close they block a paid retry of
    their posts (Codex review of aef500b).

    Returns:
        Counts: ``closed``, ``refunded``, ``manual`` (needs review) and
        ``deferred`` (retried on a later pass).
    """
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(minutes=GENERATION_LOCK_MINUTES)
    floor = now - timedelta(days=RECONCILE_LOOKBACK_DAYS)
    summary = {"closed": 0, "refunded": 0, "manual": 0, "deferred": 0}
    try:
        # The lookback stays in SQL; older runs are fetched only when their logs
        # carry the regeneration marker, so old unmarked runs aren't re-read every
        # pass (Codex review of 84da558). The Python check confirms the marker.
        marked = sql_cast(Run.logs, String).like(f"%{REGENERATION_LOG_PREFIX}%")
        run_ids = [
            cast(str, run_id)
            for run_id, started_at, logs in db.query(Run.id, Run.started_at, Run.logs)
            .filter(_reconcilable(cutoff, now), or_(Run.started_at >= floor, marked))
            .all()
            if _within_lookback(started_at, floor) or _regenerated_post_ids(logs) is not None
        ]
    except Exception as err:
        logger.error(f"Reconcile: could not list stale runs: {err}")
        db.rollback()
        return summary
    for run_id in run_ids:
        outcome = _reconcile_run(db, run_id, cutoff, now)
        if outcome is None:
            continue
        settled, refunded, needs_review = outcome
        summary["refunded"] += int(refunded)
        if not settled:
            summary["deferred"] += 1
            continue
        summary["closed"] += 1
        summary["manual"] += int(needs_review)
    return summary


class GenerateAllInput(BaseModel):
    """Input for generate-all endpoint"""

    project_id: str
    client_id: str
    is_batch: bool = True
    num_posts: Optional[int] = (
        None  # Number of posts to generate (defaults to project setting or 30)
    )
    template_quantities: Optional[dict[str, int]] = (
        None  # Optional template quantities from frontend
    )
    custom_topics: Optional[list[str]] = None  # NEW: topic override for content generation
    target_platform: Optional[str] = (
        None  # Bug #106: was "blog" (truthy), blocked project.target_platform fallback
    )

    @field_validator("num_posts")
    @classmethod
    def validate_num_posts(cls, v):
        """Validate num_posts is positive if provided"""
        if v is not None and v <= 0:
            raise ValueError("num_posts must be greater than 0")
        return v

    @field_validator("template_quantities")
    @classmethod
    def validate_template_quantities(cls, v):
        """Reject empty dicts and quantities < 1 at the API layer so the background
        task never starts a run that is guaranteed to produce zero posts."""
        if v is None:
            return v
        if not v:
            raise ValueError("template_quantities must not be empty")
        bad = {tid: qty for tid, qty in v.items() if qty < 1}
        if bad:
            raise ValueError(f"template_quantities values must be >= 1; invalid entries: {bad}")
        return v


class ValidateTemplatesInput(BaseModel):
    """Input for template validation endpoint"""

    client_id: str
    project_id: Optional[str] = None  # For querying completed research tools
    template_quantities: dict[str, int]  # Template ID -> quantity mapping


class RegenerateInput(BaseModel):
    """Input for regenerate endpoint"""

    project_id: str
    post_ids: list[str]


class ExportInput(BaseModel):
    """Input for export endpoint"""

    project_id: str
    format: str = "txt"  # txt, md, docx, csv
    include_audit_log: bool = False
    include_research: bool = False  # NEW: Include research results appendix


async def run_generation_background(
    run_id: str,
    project_id: str,
    client_id: str,
    user_id: str,  # NEW: for credit refund on failure
    num_posts: int = 30,
    template_quantities: Optional[dict[str, int]] = None,
    custom_topics: Optional[list[str]] = None,  # NEW: topic override for generation
    target_platform: Optional[
        str
    ] = "linkedin",  # Target platform; defaults to linkedin if not resolved
    prior_status: Optional[str] = None,  # BUGS #273: restored when the run fails
):
    """
    Background task to run content generation.

    This prevents HTTP timeouts by running generation asynchronously.
    Updates the Run record with progress and results.
    """
    # Create new DB session for background task
    db = SessionLocal()
    delivered_posts: Optional[int] = None  # set once generated posts are saved
    partial_settled = False  # the partial refund has run

    try:
        logger.info(f"Background generation started for run {run_id}")
        if template_quantities:
            logger.info(f"Using template quantities from request: {template_quantities}")

        # SECURITY (TR-020): Sanitize custom_topics before passing to LLM
        sanitized_topics = None
        if custom_topics:
            try:
                sanitized_topics = [
                    sanitize_prompt_input(topic, strict=False) for topic in custom_topics
                ]
                logger.info(f"Sanitized {len(custom_topics)} custom topics for generation")
            except ValueError as e:
                logger.error(f"Prompt injection detected in custom_topics: {e}")
                # Raise into the shared failure path: it marks the run failed AND
                # refunds. The old early return kept the credits for a run that
                # never generated anything.
                raise ValueError(f"Security validation failed: {str(e)}") from e

        # Execute content generation via service, with an overall deadline well
        # inside GENERATION_LOCK_MINUTES: a worker must never still be publishing
        # posts when the reconciler treats its run as dead (Codex review of 9138460).
        try:
            result = await asyncio.wait_for(
                generator_service.generate_all_posts(
                    db=db,
                    project_id=project_id,
                    client_id=client_id,
                    num_posts=num_posts,
                    template_quantities=template_quantities,
                    custom_topics=sanitized_topics,  # Use sanitized topics
                    platform=target_platform,  # platform-specific generation
                    run_id=run_id,  # Pass run_id so posts can reference the run
                ),
                timeout=GENERATION_TIMEOUT_MINUTES * 60,
            )
        except asyncio.TimeoutError as timeout_err:
            raise RuntimeError(
                f"Generation timed out after {GENERATION_TIMEOUT_MINUTES} minutes"
            ) from timeout_err

        # Update run status to succeeded (use LogEntry format)
        from backend.schemas.run import LogEntry
        from src.utils.cost_tracker import get_default_tracker

        posts_created = result["posts_created"]
        posts_failed = result.get("posts_failed", 0)
        placeholder_count = result.get("placeholder_count", 0)
        skipped_tasks = result.get("skipped_tasks", 0)
        succeeded_count = posts_created - placeholder_count
        delivered_posts = succeeded_count  # saved: a later error settles against these
        owns_status = _run_owns_project_status(db, run_id)
        expected_count = sum(template_quantities.values()) if template_quantities else num_posts

        timestamp = datetime.now().isoformat()
        logs = [
            LogEntry(timestamp=timestamp, message="Generation started"),
            LogEntry(timestamp=timestamp, message="Generation completed"),
            LogEntry(
                timestamp=timestamp,
                message=f"Created {posts_created} post records",
            ),
            LogEntry(timestamp=timestamp, message=f"Output directory: {result['output_dir']}"),
        ]

        # Bug #110: surface unsupported platform substitution to operator
        platform_warning = result.get("platform_warning")
        if platform_warning:
            logs.append(LogEntry(timestamp=timestamp, message=platform_warning))

        # Surface count shortfall — covers both generator-level skips (unknown template
        # IDs) and DB-save failures, with distinct reasons so operators know what to fix.
        if posts_created < expected_count:
            shortfall = expected_count - posts_created
            reasons = []
            if skipped_tasks:
                reasons.append(f"{skipped_tasks} skipped — template ID(s) not found in library")
            if posts_failed:
                reasons.append(f"{posts_failed} failed to save to DB")
            reason_str = "; ".join(reasons) if reasons else "cause unknown"
            warning_msg = (
                f"⚠️ WARNING: {posts_created} of {expected_count} posts were saved. "
                f"{shortfall} posts missing ({reason_str})."
            )
            logger.warning(warning_msg)
            logs.append(LogEntry(timestamp=timestamp, message=warning_msg))

        # Bug #145 — surface low-readability posts to the operator run log
        try:
            run_posts = crud.get_posts(db, run_id=run_id, limit=500)
            low_readability = [
                p for p in run_posts if p.readability_score is not None and p.readability_score < 60
            ]
            if low_readability:
                scores = ", ".join(f"{p.readability_score:.1f}" for p in low_readability)
                readability_warning = (
                    f"⚠️ READABILITY: {len(low_readability)} post(s) scored below 60 "
                    f"(Flesch Reading Ease — 'Fairly Difficult'). Scores: {scores}. "
                    f"Consider simplifying language before publishing."
                )
                logger.warning(readability_warning)
                logs.append(LogEntry(timestamp=timestamp, message=readability_warning))
        except Exception as _re:
            logger.warning(f"Readability check failed for run {run_id}: {_re}")

        # Surface placeholder posts (generation failures after all QA retries)
        if placeholder_count > 0:
            placeholder_msg = (
                f"⚠️ PARTIAL RESULTS: {succeeded_count} of {posts_created} posts generated "
                f"successfully. {placeholder_count} post(s) failed after all retry attempts "
                f"and were saved as placeholders — they are flagged for review and will not "
                f"appear in exports. Check the Posts tab to regenerate individual posts."
            )
            logger.warning(placeholder_msg)
            logs.append(LogEntry(timestamp=timestamp, message=placeholder_msg))

        # BUGS #273: the posts are ready for content review. Written BEFORE the run
        # goes terminal: while this run is still running, no new generation can
        # claim the project, so ``only_if=generating`` can only match this run's
        # claim (Codex review of aa33813).
        if owns_status:
            _set_project_status(
                db,
                project_id,
                status_after_generation(prior_status),
                only_if=PROJECT_STATUS_GENERATING,
                owner_run_id=run_id,
            )

        # Partial-failure refund: credits were charged for ``num_posts``; refund the
        # ones that failed (placeholders) or were never saved. It runs BEFORE the run
        # goes terminal: if the process dies in between, the run is still running,
        # so the reconciler settles any shortfall (Codex review of 9138460). It never
        # raises, so the full refund in the except branch can't also fire.
        partial_settled = True  # set first: even a failed attempt is logged as owed
        partially_refunded, refund_owed = _refund_undelivered_posts(
            db,
            user_id=user_id,
            run_id=run_id,
            charged_posts=num_posts,
            delivered_posts=succeeded_count,
            target_platform=target_platform,
            action="generated",
        )
        refund_message = _partial_refund_log(partially_refunded, refund_owed)
        if refund_message:
            logs.append(LogEntry(timestamp=timestamp, message=refund_message))

        # Capture token usage and cost (Task #32)
        finished = False
        try:
            cost_tracker = get_default_tracker()
            project_cost = cost_tracker.get_project_cost(project_id)

            # Add token usage log entry
            logs.append(
                LogEntry(
                    timestamp=timestamp,
                    message=f"Token usage: {project_cost.total_input_tokens:,} input, "
                    f"{project_cost.total_output_tokens:,} output "
                    f"(${project_cost.total_cost:.2f})",
                )
            )

            # Mark partial when posts are missing for ANY reason — placeholder failures
            # OR generation-level skips (unknown template ID). Both result in an
            # incomplete deliverable, so "succeeded" would be misleading to operators.
            run_status = (
                "partial"
                if (placeholder_count > 0 or posts_created < expected_count)
                else "succeeded"
            )
            # Token fields are already set per-run by sync_run_token_usage inside
            # _generate_with_template_quantities.  get_project_cost returns all-time
            # project totals, not per-run, so we must not overwrite them here.
            finished = _finish_run(
                db,
                run_id,
                status=run_status,
                logs=[log.model_dump() for log in logs],
            )
        except Exception as cost_err:
            # If cost tracking fails, still update run status (Bug #59 diagnostic)
            logger.error(
                f"Failed to track costs for run {run_id}: {cost_err.__class__.__name__}: {cost_err}",
                exc_info=True,
            )
            logs.append(
                LogEntry(
                    timestamp=timestamp,
                    message=f"WARNING: Cost tracking failed - {str(cost_err)[:100]}",
                )
            )
            run_status = (
                "partial"
                if (placeholder_count > 0 or posts_created < expected_count)
                else "succeeded"
            )
            finished = _finish_run(
                db, run_id, status=run_status, logs=[log.model_dump() for log in logs]
            )

        if finished:  # NOTIFICATIONS: after the run's terminal commit, only if we closed it
            _notify_run(db, run_id, ok=True, count=succeeded_count, user_id=user_id)

        logger.info(f"Background generation completed successfully for run {run_id}")

    except Exception as e:
        logger.error(f"Background generation failed for run {run_id}: {str(e)}", exc_info=True)

        owns_status = _run_owns_project_status(db, run_id)
        delivery_unknown = False
        if delivered_posts is None:
            # The service may have committed posts before raising. Prefer the count
            # recorded in that commit: a paid regeneration of a placeholder since
            # then must not erase its refund (Codex review of 5f1096d).
            readable, recorded = _recorded_delivery(db, run_id)
            if not readable:
                saved = None  # unknown: flagged below, never refunded blindly
            elif recorded is not None:
                saved = recorded
            else:
                saved = _count_saved_posts(db, run_id)
            if saved is None:
                delivery_unknown = True  # can't tell: never refund blindly
            elif saved:
                delivered_posts = saved

        error_message = str(e)
        if delivery_unknown:
            # Leave the run active: a commit still finishing (the delivery read's lock
            # timed out behind it) may have delivered posts, and closing the run now
            # would record a failure over them. The reconciler settles it from the
            # recorded count and restores the project (Codex review of 647c4bb).
            logger.error(f"Run {run_id}: delivery unknown; left active for the reconciler")
            return
        else:
            # CREDIT REFUND. Must mirror the charge in /generate exactly (same
            # target_platform); settles only undelivered posts if posts were saved.
            refund_warning, refund_note = _settle_failed_run_outcome(
                db,
                user_id=user_id,
                run_id=run_id,
                charged_posts=num_posts,
                delivered_posts=delivered_posts,
                partial_settled=partial_settled,
                target_platform=target_platform,
                action="generated",
            )
            error_message = _failed_run_error_text(e, refund_warning, refund_note)

        # Project status first, while this run still blocks new claims (see above).
        # An unknown delivery restores the prior status: content review only opens
        # for posts we know exist (Codex review of 891d214).
        if not owns_status:
            pass  # a newer generation owns the project status now
        elif delivered_posts:
            _set_project_status(
                db,
                project_id,
                status_after_generation(prior_status),
                only_if=PROJECT_STATUS_GENERATING,
                owner_run_id=run_id,
            )
        else:
            _restore_after_failed_run(db, project_id, prior_status, run_id)

        # Update run status to failed
        if _finish_run(db, run_id, status="failed", error_message=error_message):
            # NOTIFICATIONS: after the terminal commit, only if this worker closed the run
            # (a reaper that closed it first alerts instead; the key is per run). The
            # refund clause holds only for a whole-charge refund in this path:
            # ``_settle_failed_run_outcome`` returns a ``REFUNDED_MARKER`` note (its
            # ``refund_credits(..., reference_type="run_refund")`` call, or that refund
            # already in the ledger) only when nothing was delivered.
            _notify_run(
                db,
                run_id,
                ok=False,
                refunded=delivered_posts is None and refund_note is not None,
                user_id=user_id,
            )

    finally:
        db.close()


@router.get("/template-dependencies/{template_number}")
@standard_limiter.limit(READ_LIMIT)  # Bug #301: cheap read tier
async def get_template_dependencies(
    request: Request,
    template_number: int,
    current_user: User = Depends(get_current_user),
):
    """
    Get research dependencies for a specific template.

    Returns the required and recommended research tools for a given template,
    helping users understand what research to run before generating content.

    Args:
        template_number: Template number (1-15)

    Returns:
        Dict with template info and research dependencies:
        {
            "template_number": 1,
            "template_title": "The Problem-Recognition Post",
            "research_dependencies": {
                "required": ["audience_research"],
                "recommended": ["icp_workshop", "seo_keyword_research"]
            }
        }

    Raises:
        HTTPException 404: Template not found
    """
    if not 1 <= template_number <= 15:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Template {template_number} not found. Valid range: 1-15",
        )

    try:
        templates = template_parser.parse_all_templates()
        template = templates.get(template_number)

        if not template:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Template {template_number} not found",
            )

        return {
            "template_number": template["number"],
            "template_title": template["title"],
            "research_dependencies": template["research_dependencies"],
        }

    except FileNotFoundError as e:
        logger.error(f"Template library file not found: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Template library file not found",
        )
    except Exception:
        logger.exception("Failed to parse template dependencies")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Couldn't load the template dependencies. Please try again.",
        )


@router.get("/templates")
async def list_templates():
    """
    Get all templates with their research prerequisites.

    Returns list of templates with updated P0/P1/P2 prerequisites from
    template_prerequisites.py configuration (Bug #42 fix).

    Returns:
        List of template objects with:
        - id: Template number (1-15)
        - name: Template name
        - description: Template format/structure
        - bestFor: What the template is best used for
        - difficulty: Difficulty level (fast/medium/slow)
        - required: P0 (Critical) research tools list
        - recommended: P1 (Recommended) research tools list
        - optional: P2 (Optional) research tools list

    Raises:
        HTTPException 404: Template library file not found
        HTTPException 500: Failed to parse templates
    """
    try:
        # Import here to avoid circular dependency
        from src.config.template_prerequisites import get_template_prerequisites

        # Parse all templates from library file
        templates = template_parser.parse_all_templates()

        # Build response with updated prerequisites
        result = []
        for template_id, template_data in sorted(templates.items()):
            # Get updated prerequisites from Bug #42 fix
            prereqs = get_template_prerequisites(template_id)

            result.append(
                {
                    "id": template_id,
                    "name": template_data["title"],
                    "description": template_data.get("format", ""),
                    "bestFor": template_data.get("best_for", ""),
                    "difficulty": _infer_difficulty(template_data),
                    "required": prereqs.get("required", []),  # P0 - Critical
                    "recommended": prereqs.get("recommended", []),  # P1 - Recommended
                    "optional": prereqs.get("optional", []),  # P2 - Optional
                    "requiresWebSearch": prereqs.get("requires_web_search", False),
                }
            )

        return result

    except FileNotFoundError as e:
        logger.error(f"Template library file not found: {e}")
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Template library file not found",
        )
    except Exception:
        logger.exception("Failed to list templates")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Couldn't load the templates. Please try again.",
        )


def _infer_difficulty(template_data: dict) -> str:
    """Infer template difficulty from template data.

    Fast: Simple structure, no story required, no complex data
    Medium: Moderate complexity, may require specific data
    Slow: Complex structure, story required, needs significant thought

    Args:
        template_data: Template metadata dict

    Returns:
        Difficulty level: 'fast', 'medium', or 'slow'
    """
    name = template_data.get("title", "").lower()

    # Slow templates (require stories, vulnerability, deep thought)
    if any(word in name for word in ["story", "personal", "vulnerability", "wrong", "changed"]):
        return "slow"

    # Fast templates (simple structure, quick to write)
    if any(word in name for word in ["question", "how-to", "problem", "statistic"]):
        return "fast"

    # Everything else is medium
    return "medium"


def validate_template_prerequisites(
    template_quantities: dict[str, int],
    client_data: dict,
    completed_research_tools: list[str] | None = None,
) -> dict:
    """
    Validate that all templates have required data.

    Args:
        template_quantities: Dict of {template_id: quantity}
        client_data: Client data dict
        completed_research_tools: List of research tool names already run for this project

    Returns:
        dict with:
        - can_generate (bool): Whether generation should proceed
        - blocked_templates (list): Templates that are blocked
        - warnings (list): Warning messages for HIGH risk templates
        - errors (list): Error messages for CRITICAL templates
    """
    if completed_research_tools is None:
        completed_research_tools = []

    blocked_templates = []
    warnings = []
    errors = []

    if not template_quantities:
        return {
            "can_generate": True,
            "blocked_templates": [],
            "warnings": [],
            "errors": [],
        }

    for template_id_str, quantity in template_quantities.items():
        if quantity <= 0:
            continue

        # Convert template ID to template name
        template_id_num = int(template_id_str)
        template_name = TEMPLATE_IDS.get(template_id_num)

        if not template_name:
            logger.warning(f"Unknown template ID: {template_id_str}")
            continue

        # Check prerequisites
        result = check_template_prerequisites(template_name, client_data, completed_research_tools)

        # Handle CRITICAL templates that are blocked
        if result.get("should_block"):
            blocked_templates.append(
                {
                    "template_id": template_id_str,
                    "template_name": template_name,
                    "error_message": result.get("error_message"),
                    "missing_fields": result.get("missing_required_fields", []),
                    "missing_tools": result.get("missing_required_tools", []),
                }
            )
            errors.append(f"Template '{template_name}': {result.get('error_message')}")

        # Handle HIGH risk templates with warnings
        elif result.get("warning_message"):
            warnings.append(
                {
                    "template_id": template_id_str,
                    "template_name": template_name,
                    "warning_message": result.get("warning_message"),
                    "missing_recommended_fields": result.get("missing_recommended_fields", []),
                    "missing_research_tools": result.get("missing_research_tools", []),
                }
            )

    can_generate = len(blocked_templates) == 0

    return {
        "can_generate": can_generate,
        "blocked_templates": blocked_templates,
        "warnings": warnings,
        "errors": errors,
    }


@router.post("/validate-templates")
@standard_limiter.limit("100/hour")  # Lightweight validation endpoint
async def validate_templates(
    request: Request,
    input: ValidateTemplatesInput,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Validate template prerequisites before generation.

    Returns validation results including:
    - Whether generation can proceed
    - Blocked templates (CRITICAL risk missing data)
    - Warnings (HIGH risk templates)
    - Missing fields for each template

    Frontend can use this to show prerequisites UI before generation starts.
    """
    # Verify client exists and user has access
    client = crud.get_client(db, input.client_id)
    if not client:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Client {input.client_id} not found",
        )

    # TR-021: Verify user owns the client
    if (
        hasattr(client, "user_id")
        and client.user_id != current_user.id
        and not current_user.is_superuser
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: You don't own this client",
        )

    # Convert client to dict for validation
    client_data = {
        "industry": client.industry,
        "business_description": client.business_description,
        "founder_name": getattr(client, "founder_name", None),
        "customer_pain_points": client.customer_pain_points or [],
        "ideal_customer": client.ideal_customer,
        "main_problem_solved": client.main_problem_solved,
        "customer_questions": client.customer_questions or [],
    }

    # Query completed research tools for this client/project
    research_query = db.query(ResearchResult.tool_name).filter(
        ResearchResult.client_id == input.client_id,
        ResearchResult.status == "completed",
        ResearchResult.is_deleted.is_(False),
    )
    if input.project_id:
        research_query = research_query.filter(ResearchResult.project_id == input.project_id)
    completed_research_tools = [row[0] for row in research_query.distinct().all()]

    # Validate templates
    validation = validate_template_prerequisites(
        input.template_quantities, client_data, completed_research_tools
    )

    # Add available story counts for story-based templates (6, 8, 12, 15)
    story_counts: dict = {}
    _STORY_TEMPLATE_MAP = {
        6: "personal_story",
        8: "things_i_got_wrong",
        12: "inside_look",
        15: "milestone",
    }
    try:
        from backend.services.story_service import story_service as _ss

        for _tid, _tname in _STORY_TEMPLATE_MAP.items():
            if str(_tid) in (input.template_quantities or {}):
                _avail = _ss.get_available_stories_for_template(
                    db, input.client_id, _tname, input.project_id or "", limit=10
                )
                story_counts[_tname] = len(_avail)
    except Exception as _sce:
        logger.warning(f"Could not fetch story counts: {_sce}")

    return {
        "can_generate": validation["can_generate"],
        "blocked_templates": validation["blocked_templates"],
        "warnings": validation["warnings"],
        "errors": validation["errors"],
        "story_counts": story_counts,
    }


@router.post("/generate-all", response_model=RunResponse)
@strict_limiter.limit("10/hour")  # TR-004: Expensive AI generation (composite key: IP+user)
async def generate_all(
    request: Request,
    background_tasks: BackgroundTasks,
    input: GenerateAllInput,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Generate all posts for a project.

    Authorization: TR-021 - User must own project

    This endpoint:
    1. Creates a Run record with status="pending"
    2. Queues background task to run generation
    3. Returns immediately with run_id
    4. Client polls GET /api/runs/{run_id} for status updates

    Prevents HTTP timeouts by running generation asynchronously.
    """
    # TR-021: Manual authorization check (project_id comes from request body)
    # Read directly, not via the cached crud.get_project + db.merge: merging a stale
    # cached snapshot (with its eagerly loaded posts and delete-orphan cascade) into
    # a session that later commits can revert the project and delete newer posts
    # (Codex review of 35923d3; the same hazard regenerate() already avoids).
    project = (
        db.query(Project)
        .filter(Project.id == input.project_id, Project.is_deleted.is_(False))
        .first()
    )
    if not project:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {input.project_id} not found",
        )

    # TR-021: Verify user owns the project
    if project.user_id != current_user.id and not current_user.is_superuser:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: You don't own this project",
        )

    # Verify client exists and belongs to the current user (TR-021: IDOR prevention)
    client = crud.get_client(db, input.client_id)
    if not client:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Client {input.client_id} not found",
        )
    if client.user_id != current_user.id and not current_user.is_superuser:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: You don't own this client",
        )

    # TEMPLATE PREREQUISITES: Validate templates have required data
    if input.template_quantities:
        # Convert client SQLAlchemy model to dict for validation
        client_data = {
            "industry": client.industry,
            "business_description": client.business_description,
            "founder_name": getattr(client, "founder_name", None),
            "customer_pain_points": client.customer_pain_points or [],
            "ideal_customer": client.ideal_customer,
            "main_problem_solved": client.main_problem_solved,
            "customer_questions": client.customer_questions or [],
        }

        # Query completed research tools for this project
        completed_research_tools = [
            row[0]
            for row in db.query(ResearchResult.tool_name)
            .filter(
                ResearchResult.client_id == input.client_id,
                ResearchResult.project_id == input.project_id,
                ResearchResult.status == "completed",
                ResearchResult.is_deleted.is_(False),
            )
            .distinct()
            .all()
        ]

        validation = validate_template_prerequisites(
            input.template_quantities, client_data, completed_research_tools
        )

        # Block generation if CRITICAL templates are missing data
        if not validation["can_generate"]:
            error_details = {
                "message": "Cannot generate: Required data missing for selected templates",
                "blocked_templates": validation["blocked_templates"],
                "errors": validation["errors"],
            }
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=error_details,
            )

        # Log warnings for HIGH risk templates (but allow generation)
        if validation["warnings"]:
            logger.warning(
                f"Template warnings for project {input.project_id}: {validation['warnings']}"
            )

    # SECURITY (TR-020): reject unsafe custom topics before anything is charged.
    # The background task sanitizes again; checking only there charged first and
    # then refunded, which turned expiring credit lots into non-expiring ones.
    for topic in input.custom_topics or []:
        try:
            sanitize_prompt_input(topic, strict=False)
        except ValueError as err:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Custom topic rejected: {err}",
            ) from err

    # BUGS #273: claim the project (-> generating) and create its pending run in one
    # transaction, before charging.
    started = _start_generation_run(db, input.project_id, input.is_batch)
    if started is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A generation is already running for this project. "
            "Wait for it to finish, then try again.",
        )
    db_run, prior_status = started
    run_id = cast(str, db_run.id)

    logger.info(f"Created run {run_id} for project {input.project_id}")

    # BUG FIX #54: Calculate num_posts from template_quantities if provided, else use defaults
    if input.template_quantities and not input.num_posts:
        num_posts = sum(input.template_quantities.values())
        logger.info(
            f"Calculated num_posts={num_posts} from template_quantities: {input.template_quantities}"
        )
    else:
        num_posts = input.num_posts or cast(Optional[int], project.num_posts) or 30

    # Determine target_platform: input > project setting > default 'blog'
    target_platform = (
        input.target_platform or cast(Optional[str], project.target_platform) or "blog"
    )

    # CREDIT DEDUCTION: Calculate and deduct credits before generation
    credit_cost = _generation_credit_cost(num_posts, target_platform)
    try:
        credit_service.deduct_credits(
            db=db,
            user_id=cast(str, current_user.id),
            amount=credit_cost,
            description=f"Post generation: {num_posts} posts",
            reference_id=run_id,
            reference_type="run",
        )
        logger.info(
            f"Deducted {credit_cost} credits from user {current_user.id} for {num_posts} posts"
        )
    except Exception as charge_err:
        db.rollback()
        # deduct_credits commits before re-reading its row, so an unexpected error
        # can come after the debit landed. If it did, the run is paid for: run it
        # (Codex review of aa33813). Known rejections raise before any write.
        rejected = isinstance(
            charge_err, (InsufficientCreditsError, AccountSuspendedError, CreditPoolBusyError)
        )
        recorded = None if rejected else _debit_recorded(db, run_id)
        if recorded is True:
            logger.warning(f"Run {run_id}: debit committed despite {charge_err!r}; proceeding")
        elif not rejected and recorded is None:
            # Can't tell whether the charge landed (Codex review of 891d214). Keep
            # the run: the reconciler (BUGS #286) closes it after
            # GENERATION_LOCK_MINUTES and refunds any charge it finds, exactly once.
            logger.error(
                f"Run {run_id}: charge outcome unknown after {charge_err!r}; "
                "left for the reconciler"
            )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=(
                    "We couldn't confirm the charge for this generation, so it wasn't "
                    "started. Any charge will be refunded automatically within about "
                    f"{GENERATION_LOCK_MINUTES + 15} minutes (run {run_id})."
                ),
            )
        else:
            _release_unpaid_run(db, run_id, input.project_id, prior_status, charge_err)
            if not isinstance(charge_err, InsufficientCreditsError):
                raise
            raise HTTPException(
                status_code=status.HTTP_402_PAYMENT_REQUIRED,
                detail=f"Insufficient credits. Required: {credit_cost} credits for {num_posts} "
                f"posts. Your balance: "
                f"{credit_service.pool_balance(db)} credits. "
                "Please purchase more credits.",
            )

    # Queue background task (returns immediately)
    background_tasks.add_task(
        run_generation_background,
        run_id=run_id,
        project_id=input.project_id,
        client_id=input.client_id,
        user_id=cast(str, current_user.id),  # NEW: pass user_id for refund on failure
        num_posts=num_posts,
        template_quantities=input.template_quantities,  # Pass template quantities from frontend
        custom_topics=input.custom_topics,  # NEW: pass topic override for generation
        target_platform=target_platform,  # NEW: pass target platform for platform-specific generation
        prior_status=prior_status,
    )

    # Update run status to running (background task will update to succeeded/failed)
    db_run = crud.update_run(db, run_id, status="running")

    logger.info(f"Queued background generation task for run {run_id}")

    return db_run


def _recover_delivered_regeneration(
    db: Session,
    *,
    user_id: str,
    run_id: str,
    charged_posts: int,
    delivered_posts: int,
    partial_settled: bool,
    target_platform: Optional[str],
    error: Exception,
    project_id: str,
    started_at: Any,
) -> Union[Run, dict[str, Any]]:
    """Close a regeneration whose replacements were committed before an error.

    Settles any shortfall (once), records the run as succeeded with a note of the
    late error, and returns the run for the API response (Codex review of
    03e06a8). Delivery is confirmed, so this never reports a failure: a 500
    would invite a retry that charges again (Codex review of 50569f8).

    Returns:
        The stored run, as written by whoever closed it. When it can't be read
        back, the run as this worker knows it: ``succeeded`` if the terminal
        write committed, else ``running`` (the reconciler settles it from the
        recorded count; the ledger check stops a second refund).
    """
    timestamp = datetime.now().isoformat()
    logs = [
        LogEntry(timestamp=timestamp, message=f"Regenerated {delivered_posts} posts"),
        LogEntry(
            timestamp=timestamp,
            message=f"The posts were saved, then an error followed: {str(error)[:200]}",
        ),
    ]
    if not partial_settled:
        refunded, owed = _refund_undelivered_posts(
            db,
            user_id=user_id,
            run_id=run_id,
            charged_posts=charged_posts,
            delivered_posts=delivered_posts,
            target_platform=target_platform,
            action="regenerated",
        )
        refund_message = _partial_refund_log(refunded, owed)
        if refund_message:
            logs.append(LogEntry(timestamp=timestamp, message=refund_message))
    log_dicts = [log.model_dump() for log in logs]
    finished = _finish_run(db, run_id, status="succeeded", logs=log_dicts)
    try:
        db.rollback()
        stored = db.query(Run).filter(Run.id == run_id).populate_existing().first()
        if stored is not None:
            return stored
    except Exception as err:
        logger.error(f"Could not read back regeneration run {run_id}: {err}")
        db.rollback()
    return {
        "id": run_id,
        "project_id": project_id,
        "is_batch": False,
        "started_at": started_at,
        "status": "succeeded" if finished else "running",
        "logs": log_dicts,
    }


def _pending_regeneration_response(run_id: str, project_id: str, started_at: Any) -> JSONResponse:
    """HTTP 202 for a regeneration whose outcome can't be determined yet.

    The run stays ``running``; the reconciler settles it. 202 tells the client
    the request was taken, not that it failed, so it doesn't invite a retry that
    charges again (Codex review of 647c4bb).
    """
    body = RunResponse(
        id=run_id,
        project_id=project_id,
        is_batch=False,
        started_at=started_at or datetime.now(timezone.utc),
        status="running",
        error_message=RUN_OUTCOME_PENDING_MESSAGE,
    )
    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED,
        content=jsonable_encoder(body.model_dump(by_alias=True)),
    )


@router.post("/regenerate", response_model=RunResponse)
@strict_limiter.limit("20/hour")  # TR-004: Expensive AI regeneration (composite key: IP+user)
async def regenerate(
    request: Request,
    input: RegenerateInput,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Regenerate specific posts.

    Authorization: TR-021 - User must own project

    Used for quality gate - regenerate flagged posts.
    """
    # Verify project exists — query directly so the session never holds a stale
    # posts collection from the cache.  db.merge(cached_project) would import an
    # old Project.posts list that, combined with cascade="all, delete-orphan",
    # causes SQLAlchemy to DELETE freshly-generated posts on the next commit.
    project = (
        db.query(Project)
        .filter(Project.id == input.project_id, Project.is_deleted.is_(False))
        .first()
    )
    if not project:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {input.project_id} not found",
        )

    # TR-021: Verify user owns the project
    if project.user_id != current_user.id and not current_user.is_superuser:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: You don't own this project",
        )

    # Bill only posts that exist in this project: billing len(input.post_ids) charged
    # for stale, foreign or duplicate ids that regenerate_posts then skips.
    selected_posts = (
        db.query(Post)
        .filter(
            Post.id.in_(input.post_ids),
            Post.project_id == input.project_id,
            Post.is_deleted.is_(False),  # never bill for / regenerate a deleted post
        )
        .all()
    )
    if not selected_posts:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="None of the selected posts belong to this project",
        )
    # MEDIA-WIZARD-02: the text pipeline would turn an image post into a text post.
    if any(getattr(p, "post_format", None) == "image" for p in selected_posts):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Image posts can't be regenerated as text. Edit the caption in Content "
                "Review, or make a new image in the Visuals step."
            ),
        )
    valid_post_ids = [str(p.id) for p in selected_posts]

    # Create the run, claiming its posts, before any charge (Codex review of a4df8f8)
    claimed_run = _claim_regeneration_run(db, input.project_id, valid_post_ids)
    if claimed_run is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Some of these posts are still being regenerated, or a regeneration's "
                "outcome is being confirmed. Check the posts again in a few minutes "
                "before regenerating them."
            ),
        )

    db_run = claimed_run
    # Plain values: a rollback expires ``db_run`` and ``current_user``, and reading
    # an expired attribute queries the database, which can fail inside the failure
    # handler before it records anything (Codex review of 03e06a8).
    run_id = cast(str, db_run.id)
    user_id = cast(str, current_user.id)
    run_started_at = db_run.started_at

    # CREDIT DEDUCTION: Calculate and deduct credits for regeneration
    # Bill the platform regenerate_posts will actually generate on (the selected posts',
    # not project.target_platform, which is NULL on legacy projects).
    num_posts_to_regenerate = len(valid_post_ids)
    regenerate_target_platform = _regeneration_platform(selected_posts)
    credit_cost = _generation_credit_cost(num_posts_to_regenerate, regenerate_target_platform)
    try:
        credit_service.deduct_credits(
            db=db,
            user_id=user_id,
            amount=credit_cost,
            description=f"Post regeneration: {num_posts_to_regenerate} posts",
            reference_id=run_id,
            reference_type="run",
        )
        logger.info(
            f"Deducted {credit_cost} credits from user {user_id} "
            f"for regenerating {num_posts_to_regenerate} posts"
        )
    except InsufficientCreditsError:
        # Delete the run record since we're not proceeding
        crud.delete_run(db, run_id)
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail=f"Insufficient credits. Required: {credit_cost} credits for {num_posts_to_regenerate} posts. "
            f"Your balance: {credit_service.pool_balance(db)} credits. "
            "Please purchase more credits.",
        )

    # Update run status to running
    crud.update_run(db, run_id, status="running")
    regenerated: Optional[int] = None  # set once replacements are committed
    partial_settled = False  # the partial refund has run

    try:
        logger.info(
            f"Starting regeneration for {num_posts_to_regenerate} posts in project {input.project_id}"
        )

        result = await generator_service.regenerate_posts(
            db=db,
            project_id=input.project_id,
            post_ids=valid_post_ids,
            run_id=run_id,
        )
        regenerated = int(result.get("posts_regenerated", 0))  # committed by the service

        # Update run status to succeeded (use LogEntry format)
        timestamp = datetime.now().isoformat()
        logs = [
            LogEntry(timestamp=timestamp, message="Regeneration started"),
            LogEntry(
                timestamp=timestamp,
                message=f"Regenerated {result.get('posts_regenerated', 0)} posts",
            ),
            LogEntry(
                timestamp=timestamp,
                message=f"Status: {result.get('status', 'completed')}",
            ),
        ]
        if result.get("posts_failed"):
            # BUGS #281: failed posts kept their original content
            logs.append(
                LogEntry(
                    timestamp=timestamp,
                    message=f"{result['posts_failed']} post(s) failed to regenerate; "
                    f"their original content was kept",
                )
            )

        # Sync per-run token usage from cost_tracker.db (same approach as generation).
        # get_project_cost returns all-time project totals, not per-run, so we use
        # sync_run_token_usage with a time window to get accurate per-run figures.
        from backend.services.token_sync_service import token_sync_service

        try:
            usage_data = token_sync_service.sync_run_token_usage(
                db=db, run_id=run_id, project_id=input.project_id
            )
            if usage_data:
                logs.append(
                    LogEntry(
                        timestamp=timestamp,
                        message=f"Token usage: {usage_data.get('total_input_tokens', 0):,} input, "
                        f"{usage_data.get('total_output_tokens', 0):,} output "
                        f"(${usage_data.get('total_cost', 0):.2f})",
                    )
                )
        except Exception as cost_err:
            logger.warning(f"Failed to sync token usage for run {run_id}: {cost_err}")

        # Partial-failure refund: bill only the posts that were regenerated. Before
        # the run goes terminal, as in generation (Codex review of 9138460).
        partial_settled = True  # set first: even a failed attempt is logged as owed
        partially_refunded, refund_owed = _refund_undelivered_posts(
            db,
            user_id=user_id,
            run_id=run_id,
            charged_posts=num_posts_to_regenerate,
            delivered_posts=regenerated,
            target_platform=regenerate_target_platform,
            action="regenerated",
        )
        refund_message = _partial_refund_log(partially_refunded, refund_owed)
        if refund_message:
            logs.append(LogEntry(timestamp=timestamp, message=refund_message))

        _finish_run(
            db,
            run_id,
            status="succeeded",
            logs=[log.model_dump() for log in logs],
        )

        db.refresh(db_run)
        logger.info(f"Regeneration completed successfully for run {run_id}")
        return db_run

    except Exception as e:
        logger.error(f"Regeneration failed: {str(e)}", exc_info=True)

        refund_warning: Optional[str] = None
        if regenerated is None:
            # The service may have committed before raising (e.g. a lost commit
            # acknowledgement): its recorded count says what was delivered. An
            # unreadable count is never refunded blindly (Codex review of 2ec05c1).
            readable, recorded = _recorded_delivery(db, run_id)
            if not readable:
                # Unknown, e.g. the lock timed out behind a commit still finishing.
                # Marking the run failed could land after that commit delivered the
                # posts and invite a paid retry, so leave it active: the reconciler
                # settles it once its worker is stale (Codex review of 647c4bb).
                logger.error(
                    f"Regeneration run {run_id}: delivery unknown; left for the reconciler"
                )
                return _pending_regeneration_response(run_id, input.project_id, run_started_at)
            if recorded:
                regenerated = recorded

        if refund_warning is None and regenerated:
            # The replacements were committed: this is a delivered regeneration,
            # not a failure. Returning 500 would invite a retry that charges again
            # and overwrites what the customer bought (Codex review of 03e06a8).
            recovered = _recover_delivered_regeneration(
                db,
                user_id=user_id,
                run_id=run_id,
                charged_posts=num_posts_to_regenerate,
                delivered_posts=regenerated,
                partial_settled=partial_settled,
                target_platform=regenerate_target_platform,
                error=e,
                project_id=input.project_id,
                started_at=run_started_at,
            )
            return recovered

        # CREDIT REFUND: the whole charge if nothing was regenerated, otherwise
        # only the posts that failed, once.
        refund_note: Optional[str] = None
        if refund_warning is None:
            refund_warning, refund_note = _settle_failed_run_outcome(
                db,
                user_id=user_id,
                run_id=run_id,
                charged_posts=num_posts_to_regenerate,
                delivered_posts=regenerated,
                partial_settled=partial_settled,
                target_platform=regenerate_target_platform,
                action="regenerated",
            )

        error_message = _failed_run_error_text(e, refund_warning, refund_note)
        _finish_run(db, run_id, status="failed", error_message=error_message)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Regeneration failed. Please try again.",
        )


@router.post("/export", response_model=DeliverableResponse)
@standard_limiter.limit("100/hour")  # TR-004: Standard operation (file generation)
async def export_package(
    request: Request,
    input: ExportInput,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Export deliverable package.

    Authorization: TR-021 - User must own project

    Creates a deliverable file (TXT/DOCX) from generated posts.
    Supports format selection and optional audit log inclusion.
    """
    exported_file = None  # BUGS #344: discarded if the deliverable row is not recorded
    try:
        # CSV is a flat post table and cannot carry the audit-log or research
        # appendix that TXT/MD/DOCX do. Reject the combination explicitly rather
        # than returning a 200 with those sections silently omitted (a contract
        # break flagged in adversarial review).
        if input.format == "csv" and (input.include_audit_log or input.include_research):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "CSV export does not support include_audit_log or include_research. "
                    "Use txt, md, or docx to include those sections."
                ),
            )

        # Verify project exists — query directly rather than crud.get_project(),
        # which is wrapped in a 10-minute cache (Bug #252). A cached Project
        # instance's eager-loaded `runs` collection reflects whatever existed at
        # cache-population time; db.merge()-ing that stale collection back into
        # this session, combined with Project.runs' cascade="all, delete-orphan",
        # makes SQLAlchemy treat any run created AFTER the cache was populated
        # (i.e. the run this very export is trying to package — the common case
        # for a project just generated and immediately exported) as removed from
        # the collection and schedules a DELETE for it at flush time. That DELETE
        # then violates deliverables_run_id_fkey against the Deliverable row this
        # same request just inserted, turning every export into a 500:
        #   psycopg2.errors.ForeignKeyViolation: update or delete on table "runs"
        #   violates foreign key constraint "deliverables_run_id_fkey"
        # /regenerate already avoids crud.get_project()+db.merge() for the same
        # reason (see its comment above) — this mirrors that fix.
        project = (
            db.query(Project)
            .filter(Project.id == input.project_id, Project.is_deleted.is_(False))
            .first()
        )
        if not project:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Project {input.project_id} not found",
            )

        # TR-021: Verify user owns the project
        if project.user_id != current_user.id and not current_user.is_superuser:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied: You don't own this project",
            )

        client = project.client  # lazy-loaded — see the cache/cascade note above
        if not client:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Client {project.client_id} not found",
            )

        # Get posts scoped to the latest run that actually contains posts.
        # Regeneration runs update existing posts in-place (preserving their
        # original run_id) rather than creating new Post rows, so the most
        # recent RunModel entry may have zero associated posts.  Falling back
        # to the latest run WITH posts ensures:
        #   - full-batch exports include all 30 posts (not just the N regenerated)
        #   - the Celery regen path (which also preserves original run_id) works
        #   - the original "latest run" scoping still prevents stale prior-run posts
        from backend.models import Post as PostModel, Run as RunModel
        from sqlalchemy import exists as sa_exists

        latest_run_with_posts = (
            db.query(RunModel)
            .filter(RunModel.project_id == input.project_id)
            .filter(
                sa_exists().where(
                    (PostModel.run_id == RunModel.id) & PostModel.is_placeholder.isnot(True)
                )
            )
            .order_by(RunModel.started_at.desc())
            .first()
        )

        if latest_run_with_posts:
            posts = (
                db.query(PostModel)
                .filter(
                    PostModel.project_id == input.project_id,
                    PostModel.run_id == latest_run_with_posts.id,
                    PostModel.is_placeholder.isnot(True),
                )
                .all()
            )
        else:
            # No run with posts — fall back to all project posts (backward compat)
            posts = (
                db.query(PostModel)
                .filter(
                    PostModel.project_id == input.project_id,
                    PostModel.is_placeholder.isnot(True),
                )
                .all()
            )

        if not posts:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No posts found for this project. Generate content first.",
            )

        logger.info(
            f"Creating deliverable export for project {input.project_id} in format {input.format} "
            f"with {len(posts)} posts from run {latest_run_with_posts.id if latest_run_with_posts else 'N/A'} "
            f"(audit_log={input.include_audit_log})"
        )

        from pathlib import Path
        from backend.models import Deliverable
        from backend.services.export_service import generate_export_file
        import uuid
        from datetime import datetime

        # Generate actual file
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"{project.name}_{timestamp}_deliverable.{input.format}"
        relative_path = f"{project.name}/{filename}"

        # Generate the file using export service
        file_path, file_size = await generate_export_file(
            posts=posts,
            client=client,
            project=project,
            format=input.format,
            relative_path=relative_path,
            include_audit_log=input.include_audit_log,
            include_research=input.include_research,  # NEW
            db=db,
        )
        exported_file = file_path

        # Store the ACTUAL file path and format, not the requested ones.
        # export_service may fall back (e.g. python-docx absent → .txt) and return a
        # different path/extension than what was requested.
        base_path = Path("data/outputs")
        actual_path = file_path.relative_to(base_path).as_posix()
        actual_format = file_path.suffix.lstrip(".")  # "docx", "txt", "md", …

        # Create deliverable record
        db_deliverable = Deliverable(
            id=f"del-{uuid.uuid4().hex[:12]}",
            project_id=input.project_id,
            client_id=project.client_id,
            run_id=latest_run_with_posts.id if latest_run_with_posts else None,
            format=actual_format,
            path=actual_path,
            status="ready",
            created_at=datetime.utcnow(),
            file_size_bytes=file_size,
        )

        db.add(db_deliverable)
        db.commit()
        exported_file = None  # recorded: never discard it now
        db.refresh(db_deliverable)

        logger.info(f"Deliverable created successfully: {db_deliverable.id} at {file_path}")
        advance_project_status(db, input.project_id, "exported")  # BUGS #302
        return db_deliverable

    except HTTPException:
        raise
    except Exception:
        logger.exception("Export failed")
        from backend.services.deliverable_files import discard

        db.rollback()
        discard(exported_file, db)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Export failed. Please try again.",
        )
