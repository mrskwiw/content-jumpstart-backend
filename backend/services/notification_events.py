"""Event helpers that turn a domain event into personal notifications (NOTIFICATIONS spec §7).

Each helper never raises: a notification problem must not break the caller. Each runs
right after the caller's own commit, with nothing pending, so on any error it rolls the
session back (``rollback_quietly``): on Postgres a failed read aborts the transaction,
and the caller's next statement would otherwise raise ``InFailedSqlTransaction``.
"""

import logging
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy.orm import Session

from backend.models import Client, CreditLot, CreditTransaction, Project, User
from backend.services.notification_copy import render
from backend.services.notifications import notify

logger = logging.getLogger(__name__)

#: Where an expiring-credit alert opens (Settings → Credits tab).
CREDITS_LINK = "/dashboard/settings?tab=credits"


def rollback_quietly(db: Session, what: str) -> None:
    """Roll back after an alert error so the caller's session stays usable; never raises.

    Only for a session with nothing pending: every helper here runs right after the
    caller's commit, so the rollback discards only the failed alert's own work.

    Args:
        db: The session to roll back.
        what: Names the failed step in the log.
    """
    try:
        db.rollback()
    except Exception:  # noqa: BLE001 - alerts must never break the caller
        logger.exception("Rollback after %s failed", what)


def _ident(obj: Any) -> str:
    """The object's id for a log line, without loading anything; never raises.

    A mapped object may be expired (after a rollback); reading ``obj.id`` would then
    issue a SELECT, which fails again in an aborted transaction. The identity key is
    read from the instance state instead.
    """
    try:
        from sqlalchemy import inspect as sa_inspect

        state = sa_inspect(obj, raiseerr=False)
        if state is not None and getattr(state, "identity", None):
            return ",".join(str(part) for part in state.identity)
        if state is not None:
            return "?"
        return str(getattr(obj, "id", "?"))
    except Exception:  # noqa: BLE001 - logging must never break the caller
        return "?"


def _utc_day() -> str:
    """Today's UTC date as ``YYYY-MM-DD`` (the ``credits_low`` dedupe window)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _active_admin_ids(db: Session) -> list[str]:
    """Ids of every active, non-deleted superuser (the recipients of credit alerts)."""
    return [
        uid
        for (uid,) in db.query(User.id)
        .filter(
            User.is_superuser.is_(True),
            User.is_active.is_(True),
            User.is_deleted.is_(False),
        )
        .all()
    ]


def _client_name(db: Session, client_id: Optional[str], user_id: str) -> Optional[str]:
    """The client's name if ``user_id`` may see that client, else None.

    Scheduled posts and media jobs carry ids from the request, so a name is only put in
    an alert through the recipient's own team scope (``filter_user_clients``). None makes
    the copy say ``your client``.
    """
    if not client_id:
        return None
    from backend.middleware.authorization import filter_user_clients

    user = db.get(User, user_id)
    if user is None:
        return None
    return (
        filter_user_clients(db, user).filter(Client.id == client_id).with_entities(Client.name)
    ).scalar()


def _project(db: Session, project_id: Optional[str], user_id: str) -> Optional[tuple[str, str]]:
    """``(name, client_id)`` of a project ``user_id`` may see (``filter_user_projects``),
    else None (the copy then says ``your project``)."""
    if not project_id:
        return None
    from backend.middleware.authorization import filter_user_projects

    user = db.get(User, user_id)
    if user is None:
        return None
    row = (
        filter_user_projects(db, user)
        .filter(Project.id == project_id)
        .with_entities(Project.name, Project.client_id)
        .first()
    )
    return (row[0], row[1]) if row else None


def notify_publish_outcome(db: Session, sp: Any, *, automatic: bool, outcome_unknown: bool) -> None:
    """Alert a scheduled post's owner about the outcome of an automatic publish attempt.

    Call only after the attempt's own commit. Manual attempts (publish-now, a clicked
    retry) alert nothing (spec §7.1). For an automatic attempt:

    - ``outcome_unknown`` → ``publish_outcome_unknown`` (never ``publish_failed``);
    - ``posted`` → ``publish_succeeded``;
    - ``failed`` that the scheduler will not retry (``scheduled_post_is_active`` is
      False: the retry budget is spent, or the post is past ``RETRY_WINDOW``) →
      ``publish_failed``; failures it will still retry alert nothing.

    The dedupe key is ``publish_<kind>:<scheduled_post_id>:<retry_count>``.

    Args:
        db: Session to write through.
        sp: The ``ScheduledPost``, refreshed after the commit.
        automatic: True only for the scheduler (``process_due`` and its stale sweep).
        outcome_unknown: The send may have gone live but wasn't confirmed (BUGS #292).
    """
    if not automatic:
        return
    try:
        from backend.services.distribution.orchestrator import scheduled_post_is_active

        retry_count = int(sp.retry_count or 0)
        if outcome_unknown:
            event_type = "publish_outcome_unknown"
        elif sp.status == "posted":
            event_type = "publish_succeeded"
        elif sp.status == "failed" and not scheduled_post_is_active(sp):
            # Final: the retry budget is spent OR the post is past RETRY_WINDOW, so
            # process_due won't retry it (allow_past / scheduler downtime).
            event_type = "publish_failed"
        else:
            return
        client_id = sp.client_id
        if not client_id:
            project = _project(db, sp.project_id, sp.user_id)
            client_id = project[1] if project else None
        title, body = render(
            event_type,
            platform=sp.platform,
            client=_client_name(db, client_id, sp.user_id),
            n=retry_count,
        )
        notify(
            db,
            user_id=sp.user_id,
            event_type=event_type,
            dedupe_key=f"{event_type}:{sp.id}:{retry_count}",
            title=title,
            body=body,
            link=f"/dashboard/distribution/queue?post={sp.id}",
        )
    except Exception:  # noqa: BLE001 - alerts must never break the caller
        logger.exception("notify_publish_outcome failed for post %s", _ident(sp))
        rollback_quietly(db, "notify_publish_outcome")


def _run_starter(db: Session, run: Any) -> Optional[str]:
    """Who started a run: the user its first generation debit was charged to, else the
    project's owner (a run row carries no user). The earliest debit wins, so a run with
    two "run" debits still has one starter."""
    debit = (
        db.query(CreditTransaction.user_id)
        .filter(
            CreditTransaction.reference_id == run.id,
            CreditTransaction.reference_type == "run",
        )
        .order_by(CreditTransaction.created_at.asc(), CreditTransaction.id.asc())
        .first()
    )
    if debit and debit[0]:
        return str(debit[0])
    owner = db.query(Project.user_id).filter(Project.id == run.project_id).scalar()
    return str(owner) if owner else None


def notify_generation(
    db: Session,
    run: Any,
    *,
    ok: bool,
    refunded: bool = False,
    count: Optional[int] = None,
    user_id: Optional[str] = None,
) -> None:
    """Alert the user who started a background generation run that it finished or failed.

    Call only after the run's terminal commit. One alert per run whichever path
    closes it (the worker or the stranded-run reaper): the key is
    ``generation_<kind>:<run_id>``.

    Args:
        db: Session to write through.
        run: The ``Run``.
        ok: True for ``generation_finished``, False for ``generation_failed``.
        refunded: True only when this path refunded the run's whole charge, so the
            "credits were refunded" sentence is true (spec §8.5).
        count: Posts delivered, for the finished copy.
        user_id: The starter, when the caller knows it; else it is looked up.
    """
    try:
        event_type = "generation_finished" if ok else "generation_failed"
        recipient = user_id or _run_starter(db, run)
        if not recipient:
            logger.warning("notify_generation: no recipient for run %s", run.id)
            return
        project = _project(db, run.project_id, recipient)
        fields: dict[str, Any] = {"project": project[0] if project else None}
        if ok and count is not None:
            fields["count"] = count
        title, body = render(event_type, refunded=refunded, **fields)
        notify(
            db,
            user_id=recipient,
            event_type=event_type,
            dedupe_key=f"{event_type}:{run.id}",
            title=title,
            body=body,
            link=f"/dashboard/projects/{run.project_id}",
        )
    except Exception:  # noqa: BLE001 - alerts must never break the caller
        logger.exception("notify_generation failed for run %s", _ident(run))
        rollback_quietly(db, "notify_generation")


def notify_media(db: Session, job: Any, *, ok: bool, refunded: bool = False) -> None:
    """Alert a media job's owner that it finished (final stage) or failed for good.

    Call only after the job's own commit. The key is ``media_<kind>:<job_id>``. The
    link is the project page, else the client page.

    Args:
        db: Session to write through.
        job: The ``MediaJob``.
        ok: True for ``media_finished``, False for ``media_failed``.
        refunded: True only when this path refunded the job in the same transaction.
    """
    try:
        event_type = "media_finished" if ok else "media_failed"
        project = _project(db, job.project_id, job.user_id)
        client_id = job.client_id or (project[1] if project else None)
        if job.project_id:
            link = f"/dashboard/projects/{job.project_id}"
        elif client_id:
            link = f"/dashboard/clients/{client_id}"
        else:
            link = "/dashboard"
        title, body = render(
            event_type,
            kind=job.kind,
            project=project[0] if project else None,
            client=_client_name(db, client_id, job.user_id),
            refunded=refunded,
        )
        notify(
            db,
            user_id=job.user_id,
            event_type=event_type,
            dedupe_key=f"{event_type}:{job.id}",
            title=title,
            body=body,
            link=link,
        )
    except Exception:  # noqa: BLE001 - alerts must never break the caller
        logger.exception("notify_media failed for job %s", _ident(job))
        rollback_quietly(db, "notify_media")


def check_credits_low(
    db: Session, balance_before: Optional[int] = None, *, spent: Optional[int] = None
) -> None:
    """Alert every active admin when a spend took the shared pool below the threshold.

    Fires only on a downward crossing, ``balance_before >= threshold > balance_after``,
    and at most once a UTC day (key ``credits_low:<YYYY-MM-DD>``); a refund doesn't
    re-arm it that day. Call after the spend's commit.

    Args:
        db: Session to read and write through.
        balance_before: The pool balance before the spend, if known.
        spent: The credits the spend took. With ``balance_before`` the balance after is
            ``balance_before - spent`` (no read); without it, ``balance_before`` is
            derived as the pool read now plus ``spent``. With neither, nothing is checked.
    """
    try:
        from backend.config import settings
        from backend.services.credit_service import pool_balance

        threshold = int(settings.CREDITS_LOW_THRESHOLD)
        if balance_before is not None and balance_before < threshold:
            return
        if balance_before is not None and spent is not None:
            balance_after = balance_before - int(spent)
        else:
            balance_after = pool_balance(db)
        if balance_before is None:
            if spent is None:
                return
            balance_before = balance_after + int(spent)
        if not balance_before >= threshold > balance_after:
            return
        title, body = render("credits_low", balance=balance_after)
        key = f"credits_low:{_utc_day()}"
        for uid in _active_admin_ids(db):
            notify(
                db,
                user_id=uid,
                event_type="credits_low",
                dedupe_key=key,
                title=title,
                body=body,
                link=CREDITS_LINK,
            )
    except Exception:  # noqa: BLE001 - alerts must never break the caller
        logger.exception("check_credits_low failed")
        rollback_quietly(db, "check_credits_low")


def notify_credits_expiring(db: Session, lot: CreditLot) -> None:
    """Alert every active administrator that ``lot`` is about to expire.

    The dedupe key is per lot, so scanning the same lot again is a no-op.

    Args:
        db: Session to write through.
        lot: The expiring credit lot (``expires_at`` set, ``remaining`` > 0).
    """
    try:
        expires = lot.expires_at
        date_text = f"{expires:%B} {expires.day}, {expires.year}" if expires else "soon"
        title, body = render("credits_expiring", amount=lot.remaining, date=date_text)
        for uid in _active_admin_ids(db):
            notify(
                db,
                user_id=uid,
                event_type="credits_expiring",
                dedupe_key=f"credits_expiring:{lot.id}",
                title=title,
                body=body,
                link=CREDITS_LINK,
            )
    except Exception:  # noqa: BLE001 - alerts must never break the caller
        logger.exception("notify_credits_expiring failed for lot %s", _ident(lot))
        rollback_quietly(db, "notify_credits_expiring")
