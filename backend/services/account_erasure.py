"""Final erasure of self-deleted accounts after the recovery window (BUGS #287).

``DELETE /api/privacy/account`` deactivates an account and keeps it restorable
for ``RECOVERY_DAYS``. Once that window has passed, this job erases it for good
(user decision 2026-12-17: automatic, after 30 days):

* **wiped on the user row:** email (replaced with a unique placeholder), name,
  password (replaced with an unusable random hash), MFA secret and backup codes,
  enterprise notes, email-verification state;
* **deleted:** the person's settings (incl. encrypted integration keys),
  connected-platform tokens, AI-assistant conversations, team membership;
* **blanked in the audit log:** their email, name and IP address, both on
  entries they performed and on entries an admin performed on their account
  (the entries themselves stay, under the anonymous id);
* **handed off:** a team they still own that has other members goes to its
  longest-standing admin (else member), so it keeps an owner who can act.

The user row itself stays, anonymous, because clients, projects, posts and the
credit ledger reference it with non-null foreign keys. Workspace content belongs
to the instance; the ledger, payments and audit log are financial/security
records the privacy notice allows us to keep.

Runs in-process at startup and then every ``ACCOUNT_ERASURE_INTERVAL_SECONDS``
(default 3600). On by default; ``RUN_ACCOUNT_ERASURE=false`` turns it off.
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Dict, Optional, cast

from sqlalchemy import ColumnElement, and_, literal, not_
from sqlalchemy.orm import Session

from backend.database import SessionLocal
from backend.models import (
    AuditLog,
    Conversation,
    Notification,
    NotificationEmailOutbox,
    NotificationPreference,
    PlatformCredential,
    Setting,
    Team,
    TeamMember,
    User,
)
from backend.models.team import ROLE_ADMIN, ROLE_OWNER
from backend.utils.auth import get_password_hash

logger = logging.getLogger(__name__)

RECOVERY_DAYS = 30
ERASED_EMAIL_DOMAIN = "erased.invalid"  # RFC 2606: can never be a real mailbox


def erased_email(user_id: str) -> str:
    """The unique placeholder an erased account's email is replaced with."""
    return f"erased-{user_id}@{ERASED_EMAIL_DOMAIN}"


def is_erased(user: User) -> bool:
    """Whether ``user`` has been erased by this job.

    Not just the email domain: an ordinary account could be created with any
    address. Erased means deleted, inactive, *and* carrying the exact placeholder
    generated from its own id (Codex review of d10ae95).
    """
    return bool(
        user.is_deleted
        and not user.is_active
        and cast(Optional[str], user.email) == erased_email(cast(str, user.id))
    )


def _erased_clause() -> ColumnElement[bool]:
    """SQL form of ``is_erased`` for queries over ``User``."""
    return and_(
        User.is_deleted.is_(True),
        User.is_active.is_(False),
        User.email == literal("erased-") + User.id + literal(f"@{ERASED_EMAIL_DOMAIN}"),
    )


def _as_utc(moment: datetime) -> datetime:
    """SQLite returns naive datetimes; they were stored as UTC."""
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def recovery_window_over(user: User, now: Optional[datetime] = None) -> bool:
    """Whether a deleted account is past its recovery window (or already erased)."""
    if is_erased(user):
        return True
    deleted_at = cast(Optional[datetime], user.deleted_at)
    if not user.is_deleted or deleted_at is None:
        return False
    now = now or datetime.now(timezone.utc)
    return _as_utc(deleted_at) <= now - timedelta(days=RECOVERY_DAYS)


def _hand_off_owned_teams(db: Session, uid: str, only_team: Optional[str] = None) -> None:
    """Give each team ``uid`` owns to its longest-standing active admin, else member.

    Self-deletion is refused while the user owns a team with other members, but
    members can still be added during the recovery window. Without this the team
    would keep an owner who can never act (Codex review of 6eaee6d).

    Each team is locked first (``team_service.lock_team``, the same lock every
    membership change takes) and its members are read under that lock, so a
    member added or removed concurrently is either seen here or waits for this
    commit (Codex review of 991994c). Only active, undeleted users can inherit:
    a deactivated or deleted heir couldn't act either. A team with no eligible
    member is left as it is and logged; ``repair_orphaned_teams`` retries it on
    every pass, so a member who is reactivated or restored later still inherits
    it (Codex review of e2465ba).
    """
    from backend.services.team_service import lock_team

    teams = db.query(Team).filter(Team.owner_user_id == uid)
    if only_team is not None:
        teams = teams.filter(Team.id == only_team)
    for team in teams.all():
        lock_team(db, cast(str, team.id))
        db.refresh(team)
        if team.owner_user_id != uid:
            continue  # ownership moved before we got the lock
        eligible = (
            db.query(TeamMember)
            .join(User, User.id == TeamMember.user_id)
            .filter(
                TeamMember.team_id == team.id,
                TeamMember.user_id != uid,
                User.is_active.is_(True),
                User.is_deleted.is_(False),
            )
            .all()
        )
        if not eligible:
            others = (
                db.query(TeamMember)
                .filter(TeamMember.team_id == team.id, TeamMember.user_id != uid)
                .count()
            )
            if others:
                logger.warning(
                    "account erasure: team %s keeps its erased owner for now; none of "
                    "its %s other members is active (retried every pass)",
                    team.id,
                    others,
                )
            continue
        # Admins first, then by seniority.
        heir = min(eligible, key=lambda m: (m.role != ROLE_ADMIN, m.created_at, m.id))
        setattr(heir, "role", ROLE_OWNER)
        setattr(team, "owner_user_id", heir.user_id)


def _scrub(value: object, needles: list) -> object:
    """Replace every needle inside strings (recursing into JSON lists/dicts)."""
    if isinstance(value, str):
        for needle, replacement in needles:
            value = value.replace(needle, replacement)
        return value
    if isinstance(value, list):
        return [_scrub(v, needles) for v in value]
    if isinstance(value, dict):
        return {k: _scrub(v, needles) for k, v in value.items()}
    return value


def _anonymize_audit_trail(db: Session, uid: str, email: str, name: Optional[str]) -> None:
    """Strip this person's identity from the audit log, keeping the entries.

    Two kinds of entry identify them: ones they performed (``user_id``), and
    ones an administrator performed *on* them (``resource_type == "user"``),
    which carry their email in ``resource_name`` and possibly in ``details`` or
    ``extra_metadata`` (Codex review of 6eaee6d).
    """
    placeholder = erased_email(uid)
    needles = [(email, placeholder)]
    if name:
        needles.append((name, "[erased]"))
    db.query(AuditLog).filter(AuditLog.user_id == uid).update(
        {
            AuditLog.user_email: placeholder,
            AuditLog.user_name: None,
            AuditLog.ip_address: None,
        },
        synchronize_session=False,
    )
    about_them = (
        db.query(AuditLog)
        .filter(AuditLog.resource_type == "user", AuditLog.resource_id == uid)
        .all()
    )
    for entry in about_them:
        for field in ("resource_name", "details", "extra_metadata"):
            setattr(entry, field, _scrub(getattr(entry, field), needles))


def _erase_one(db: Session, user: User) -> None:
    """Erase one account and commit. The caller rolls back on failure."""
    uid = cast(str, user.id)
    _anonymize_audit_trail(db, uid, cast(str, user.email), cast(Optional[str], user.full_name))
    _hand_off_owned_teams(db, uid)
    # BUGS #320: invites addressed to this person carry their email address.
    from backend.services.team_invite_service import delete_invites_to

    delete_invites_to(db, cast(str, user.email))
    for model in (Setting, PlatformCredential, TeamMember):
        db.query(model).filter(model.user_id == uid).delete(synchronize_session=False)
    # NOTIFICATIONS §8.6: their alerts, queued alert emails (explicitly, not through the
    # FK cascade: SQLite does not enforce it) and email choices.
    db.query(NotificationEmailOutbox).filter(
        NotificationEmailOutbox.notification_id.in_(
            db.query(Notification.id).filter(Notification.user_id == uid)
        )
    ).delete(synchronize_session=False)
    for model in (Notification, NotificationPreference):
        db.query(model).filter(model.user_id == uid).delete(synchronize_session=False)
    # ORM delete, so each conversation's messages go with it (delete-orphan).
    for convo in db.query(Conversation).filter(Conversation.user_id == uid).all():
        db.delete(convo)

    erased_fields = {
        "email": erased_email(uid),
        "full_name": None,
        "hashed_password": get_password_hash(secrets.token_urlsafe(32)),
        "mfa_enabled": False,
        "mfa_secret": None,
        "mfa_backup_codes": None,
        "enterprise_notes": None,
        "email_verified": False,
        "email_verified_at": None,
        "is_active": False,
        "is_deleted": True,
    }
    for field, value in erased_fields.items():
        setattr(user, field, value)
    db.commit()


def repair_orphaned_teams(db: Session) -> int:
    """Hand off every team still owned by an erased account; returns how many moved.

    Runs on every pass, one commit per team. Catches teams whose members were
    all inactive at erasure and later came back, and teams whose heir was itself
    deleted and erased afterwards (Codex review of e2465ba). An owner who is only
    deactivated is left alone: an administrator can reactivate them.
    """
    orphaned = (
        db.query(Team.id, Team.owner_user_id)
        .join(User, User.id == Team.owner_user_id)
        .filter(_erased_clause())
        .all()
    )
    moved = 0
    for team_id, owner_id in orphaned:
        try:
            _hand_off_owned_teams(db, cast(str, owner_id), only_team=cast(str, team_id))
            team = db.get(Team, team_id)
            changed = team is not None and team.owner_user_id != owner_id
            db.commit()
            moved += int(changed)
        except Exception:  # noqa: BLE001 - one bad team must not stop the others
            db.rollback()
            logger.exception("team ownership repair failed for team %s", team_id)
    return moved


def erase_expired_accounts(db: Session, now: Optional[datetime] = None) -> Dict[str, int]:
    """Erase every deleted account past its recovery window; one commit each.

    A failure on one account is logged and rolled back, and the rest still run;
    the failed one is retried on the next pass.
    """
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=RECOVERY_DAYS)
    candidates = (
        db.query(User)
        .filter(
            User.is_deleted.is_(True),
            User.deleted_at.isnot(None),
            not_(_erased_clause()),
        )
        .all()
    )
    erased = 0
    for user in candidates:
        # Compared in Python: SQLite stores naive datetimes, Postgres aware ones.
        if _as_utc(cast(datetime, user.deleted_at)) > cutoff:
            continue
        try:
            _erase_one(db, user)
            erased += 1
        except Exception:  # noqa: BLE001 - one bad row must not stop the others
            db.rollback()
            logger.exception("account erasure failed for user %s", user.id)
    repaired = repair_orphaned_teams(db)
    if repaired:
        logger.warning("account erasure: handed off %s orphaned team(s)", repaired)
    return {"erased": erased}


def enabled() -> bool:
    """Whether the erasure loop runs (``RUN_ACCOUNT_ERASURE``, default true)."""
    return os.getenv("RUN_ACCOUNT_ERASURE", "true").strip().lower() not in (
        "0",
        "false",
        "no",
    )


def _interval_seconds() -> int:
    """Seconds between passes (``ACCOUNT_ERASURE_INTERVAL_SECONDS``, at least 60)."""
    try:
        return max(60, int(os.getenv("ACCOUNT_ERASURE_INTERVAL_SECONDS", "3600")))
    except ValueError:
        return 3600


def _tick() -> None:
    """One synchronous erasure pass (run off the event loop via to_thread)."""
    db = SessionLocal()
    try:
        summary = erase_expired_accounts(db)
        if summary["erased"]:
            logger.warning("account erasure: %s", summary)
        # A closed workspace is erased once its 30 days are up (the same rule as
        # accounts). The erase deletes every account, so its leftover file
        # deletes can't be retried through the API; retry them here too (Codex
        # review of 079ef4a).
        from backend.services.workspace_wipe import (
            erase_due_workspace,
            retry_pending_file_purge,
        )

        try:
            erased = erase_due_workspace(db)
            if erased is not None:
                logger.warning("workspace erased after its recovery window: %s", erased)
            retried = retry_pending_file_purge(db)
            if retried is not None:
                logger.warning("workspace wipe file retry: %s", retried)
            # Durable deliverable copies of hard-deleted clients (BUGS #344).
            from backend.services.deliverable_files import drain_delete_queue

            drained = drain_delete_queue(db)
            if drained is not None:
                logger.warning("deliverable copy delete retry: %s", drained)
        except Exception:  # noqa: BLE001 - logged; the next pass retries
            db.rollback()
            logger.exception("workspace erasure pass failed")
    finally:
        db.close()


async def erasure_loop(stop: asyncio.Event) -> None:
    """Run ``_tick`` now and then every interval until ``stop`` is set."""
    interval = _interval_seconds()
    logger.info("Account erasure started (every %ss)", interval)
    while not stop.is_set():
        try:
            await asyncio.to_thread(_tick)
        except Exception:  # noqa: BLE001 - never let one bad pass kill the loop
            logger.exception("account erasure pass failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass
