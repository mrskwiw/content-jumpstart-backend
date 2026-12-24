"""Pending team invites (BUGS #320; spec ``docs/spec-team-invites.md`` v1.1).

A manager invites an email address; the row is stored whatever the address is
(registered, unknown, already invited), so the inviting side never learns who has an
account. The one exception is an address already on the inviter's own team, which is
refused with 409 ``Already a member`` (the manager already sees those members). The invitee sees invites addressed to their account email
and consents by accepting, which moves them into the team.

Accepting leaves the caller's current team. An owner whose team has other members must
transfer ownership first; an owner alone in their team (typically a personal team) has
that team disbanded through :func:`team_service.sweep_team`, which reverts its
clients/projects to ``team_id NULL``. Those rows keep ``user_id`` = the accepter, so they
stay visible to the accepter alone (per-user path) and are NOT exposed to the new team —
the same privacy boundary as Decision #213.

Accepting always needs a verified email address, whatever REQUIRE_EMAIL_VERIFICATION
says (spec v1.1): an invite is only as good as proof of the mailbox it was sent to.

A declined invite stays on the managers' list, shown exactly like a pending one, until
it expires, so declining is not a signal that the address has an account (spec v1.1).
Re-inviting the address revives that row. Re-invite emails are throttled per row with
``last_emailed_at`` (:data:`EMAIL_RESEND_INTERVAL`).

Expiry is derived from ``expires_at`` and always compared with an aware UTC "now"
(SQLite hands back naive values, Postgres aware ones — see BUGS #321).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import List, NamedTuple, Optional, cast

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.models import Team, TeamMember, User
from backend.models.team import (
    INVITE_ACCEPTED,
    INVITE_DECLINED,
    INVITE_PENDING,
    INVITE_REVOKED,
    MANAGE_ROLES,
    ROLE_OWNER,
    TEAM_ROLES,
    TeamInvite,
)
from backend.services import team_service

logger = logging.getLogger(__name__)

INVITE_TTL = timedelta(days=7)
MAX_PENDING_PER_TEAM = 50
EMAIL_RESEND_INTERVAL = timedelta(minutes=10)
"""A re-invite re-sends the email only if none went out for that row within this window."""

UNVERIFIED_ACCEPT_MESSAGE = "Verify your email address to accept this invitation."

# Sentinel for "the caller did not say which team they expect to leave" (skip the check);
# ``None`` itself means "I expect to be on no team".
UNSET: object = object()


class InviteError(Exception):
    """Base class for invite failures surfaced as 4xx."""


class InviteNotFound(InviteError):
    """No pending, unexpired invite with that id is visible to the caller (404)."""


class InviteConflict(InviteError):
    """The invite can't be applied in the current state (409)."""


class InviteForbidden(InviteError):
    """The caller may not act on the invite yet, e.g. unverified email (403)."""


class InvalidInviteRole(InviteError):
    """The requested role can't be granted through an invite (400)."""


def normalise_email(email: str) -> str:
    """Return ``email`` trimmed and lower-cased, the form invites are stored and matched in."""
    return email.strip().lower()


def as_utc(at: datetime) -> datetime:
    """Return ``at`` as an aware UTC datetime; a naive value (SQLite) is read as UTC."""
    return at.replace(tzinfo=timezone.utc) if at.tzinfo is None else at.astimezone(timezone.utc)


def _now(now: Optional[datetime]) -> datetime:
    """Aware UTC ``now`` (or the given instant, normalised to aware UTC)."""
    return as_utc(now) if now is not None else datetime.now(timezone.utc)


def is_valid_role(role: str) -> bool:
    """Whether ``role`` can be granted by an invite (any team role except owner)."""
    return role in TEAM_ROLES and role != ROLE_OWNER


def _answer(invite: TeamInvite, status: str, at: datetime) -> None:
    """Record a final ``status`` on ``invite`` with the time it was answered."""
    setattr(invite, "status", status)
    setattr(invite, "responded_at", at)


def _live_pending(db: Session, now: datetime):
    """Query of pending invites that have not yet expired at ``now`` (the invitee's view)."""
    return db.query(TeamInvite).filter(
        TeamInvite.status == INVITE_PENDING, TeamInvite.expires_at > now
    )


# What managers see as "pending": a decline is not revealed until the invite expires.
_LISTED_STATUSES = (INVITE_PENDING, INVITE_DECLINED)


def _live_listed(db: Session, now: datetime):
    """Query of unexpired invites that managers see as pending (pending or declined)."""
    return db.query(TeamInvite).filter(
        TeamInvite.status.in_(_LISTED_STATUSES), TeamInvite.expires_at > now
    )


def manager_status(invite: TeamInvite) -> str:
    """The status a team's managers are shown: a declined invite reads as ``pending``."""
    status = str(invite.status)
    return INVITE_PENDING if status == INVITE_DECLINED else status


class IssuedInvite(NamedTuple):
    """Result of :func:`issue`: the stored invite and whether to email it now."""

    invite: TeamInvite
    send_email: bool


class AcceptResult(NamedTuple):
    """Result of :func:`accept`."""

    invite: TeamInvite
    left_team_id: Optional[str]
    """The team the caller left, if any."""
    disbanded_team_name: Optional[str]
    """Name of the caller's former team when accepting deleted it (sole owner), else None."""


# ── manager side ────────────────────────────────────────────────────────────────


def _require_manager_locked(db: Session, team_id: str, actor: User) -> None:
    """Re-check, after ``lock_team``, that ``actor`` still manages ``team_id``.

    The router checks the role before the lock is taken; a concurrent removal or
    demotion could commit in between, so the decisive check reads the membership fresh
    (``populate_existing``) while holding the lock.
    """
    member = (
        db.query(TeamMember)
        .populate_existing()
        .filter(TeamMember.user_id == actor.id, TeamMember.team_id == team_id)
        .first()
    )
    if member is None or member.role not in MANAGE_ROLES:
        raise InviteForbidden("Only a team owner or admin can manage invites")


def revoke_pending_for_member(db: Session, team_id: str, user_id: str) -> int:
    """Revoke ``team_id``'s pending invites addressed to ``user_id``'s email. No commit.

    Called when a member is removed or leaves, so an invite issued while they were a
    member can't later bring them back without a new decision by a manager.
    """
    user = db.get(User, user_id)
    if user is None or not user.email:
        return 0
    rows = (
        db.query(TeamInvite)
        .filter(
            TeamInvite.team_id == team_id,
            TeamInvite.email == normalise_email(str(user.email)),
            TeamInvite.status == INVITE_PENDING,
        )
        .all()
    )
    at = datetime.now(timezone.utc)
    for row in rows:
        _answer(row, INVITE_REVOKED, at)
    return len(rows)


def issue(
    db: Session,
    team_id: str,
    email: str,
    role: str,
    inviter: User,
    *,
    now: Optional[datetime] = None,
) -> IssuedInvite:
    """Invite ``email`` into ``team_id`` with ``role``, or refresh its invite.

    Never looks up whether the address has an account. The row reused, in order: the
    (team, email) pending row, expired or not; else its latest declined row, expired or
    not, which is revived to pending (managers see a decline as pending, spec v1.1, and
    the reused id/created_at must not reveal one either). Either gets the new
    role, inviter and a fresh 7-day expiry instead of a second row.

    ``send_email`` is True when no email went out for the row in the last
    :data:`EMAIL_RESEND_INTERVAL`; ``last_emailed_at`` is then stamped in the same
    commit, so two concurrent re-invites can't both send. The caller's response must not
    depend on it. Serialised per team with ``lock_team`` so the cap, the one-pending-row
    rule and the throttle hold under concurrency.

    Raises:
        InvalidInviteRole: ``role`` is not admin/editor/viewer.
        InviteConflict: ``email`` already belongs to a member of ``team_id`` (``Already a
            member``), or the team already has ``MAX_PENDING_PER_TEAM`` live listed invites.
        InviteForbidden: ``inviter`` no longer manages ``team_id`` (re-read under the lock).
    """
    if not is_valid_role(role):
        raise InvalidInviteRole(f"invalid role: {role!r}")
    at = _now(now)
    address = normalise_email(email)
    team_service.lock_team(db, team_id)
    _require_manager_locked(db, team_id, inviter)
    # Only someone already on the inviter's OWN team is named: the manager can see them in
    # the member list, so this reveals nothing about arbitrary addresses (BUGS #320).
    already_member = (
        db.query(TeamMember.user_id)
        .join(User, User.id == TeamMember.user_id)
        .filter(TeamMember.team_id == team_id, func.lower(User.email) == address)
        .first()
    )
    if already_member is not None:
        raise InviteConflict("Already a member")
    same_address = db.query(TeamInvite).filter(
        TeamInvite.team_id == team_id, TeamInvite.email == address
    )
    # A declined row is reused exactly like an unanswered one, expired or not, so the
    # id and created_at a manager gets back never reveal a decline (review of 23a483d).
    existing = (
        same_address.filter(TeamInvite.status.in_(_LISTED_STATUSES))
        .order_by((TeamInvite.status == INVITE_PENDING).desc(), TeamInvite.expires_at.desc())
        .first()
    )
    is_live = existing is not None and as_utc(cast(datetime, existing.expires_at)) > at
    if not is_live:
        # A new row, or reviving an expired one, raises the listed count: enforce the cap.
        live = _live_listed(db, at).filter(TeamInvite.team_id == team_id).count()
        if live >= MAX_PENDING_PER_TEAM:
            raise InviteConflict(
                f"This team already has {MAX_PENDING_PER_TEAM} pending invites; "
                "revoke some before inviting more"
            )
    if existing is None:
        existing = TeamInvite(team_id=team_id, email=address, status=INVITE_PENDING, created_at=at)
        db.add(existing)
    setattr(existing, "status", INVITE_PENDING)
    setattr(existing, "responded_at", None)
    setattr(existing, "role", role)
    setattr(existing, "invited_by_user_id", inviter.id)
    setattr(existing, "expires_at", at + INVITE_TTL)
    last = cast(Optional[datetime], existing.last_emailed_at)
    send_email = last is None or as_utc(last) <= at - EMAIL_RESEND_INTERVAL
    if send_email:
        setattr(existing, "last_emailed_at", at)
    db.commit()
    db.refresh(existing)
    return IssuedInvite(existing, send_email)


def create_or_refresh(
    db: Session,
    team_id: str,
    email: str,
    role: str,
    inviter: User,
    *,
    now: Optional[datetime] = None,
) -> TeamInvite:
    """:func:`issue` without the email decision: returns only the stored invite."""
    return issue(db, team_id, email, role, inviter, now=now).invite


def list_pending(db: Session, team_id: str, *, now: Optional[datetime] = None) -> List[TeamInvite]:
    """The team's unexpired invites as managers see them (pending or declined), newest first."""
    return (
        _live_listed(db, _now(now))
        .filter(TeamInvite.team_id == team_id)
        .order_by(TeamInvite.created_at.desc(), TeamInvite.id)
        .all()
    )


def revoke(db: Session, team_id: str, invite_id: str, actor: User) -> TeamInvite:
    """Mark the team's pending (or declined, still listed) invite ``invite_id`` revoked.

    Raises:
        InviteForbidden: ``actor`` no longer manages ``team_id`` (re-read under the lock).
        InviteNotFound: no pending or declined invite with that id belongs to ``team_id``.
    """
    team_service.lock_team(db, team_id)
    _require_manager_locked(db, team_id, actor)
    invite = (
        db.query(TeamInvite)
        .filter(
            TeamInvite.id == invite_id,
            TeamInvite.team_id == team_id,
            TeamInvite.status.in_(_LISTED_STATUSES),
        )
        .first()
    )
    if invite is None:
        raise InviteNotFound("invite not found")
    _answer(invite, INVITE_REVOKED, datetime.now(timezone.utc))
    db.commit()
    return invite


# ── invitee side ────────────────────────────────────────────────────────────────


def list_mine(db: Session, user: User, *, now: Optional[datetime] = None) -> List[TeamInvite]:
    """Pending, unexpired invites addressed to ``user``'s account email (case-insensitive)."""
    return (
        _live_pending(db, _now(now))
        .filter(TeamInvite.email == normalise_email(str(user.email)))
        .order_by(TeamInvite.created_at.desc(), TeamInvite.id)
        .all()
    )


def _get_for_invitee(db: Session, invite_id: str, user: User, now: datetime) -> TeamInvite:
    """The caller's own pending, unexpired invite, else :class:`InviteNotFound`.

    One answer for "doesn't exist", "someone else's", "expired" and "already answered",
    so the endpoint is no oracle for other people's invites.
    """
    invite = (
        _live_pending(db, now)
        .filter(
            TeamInvite.id == invite_id,
            TeamInvite.email == normalise_email(str(user.email)),
        )
        .first()
    )
    if invite is None:
        raise InviteNotFound("invite not found")
    return invite


def decline(
    db: Session, invite_id: str, user: User, *, now: Optional[datetime] = None
) -> TeamInvite:
    """Mark the caller's invite declined (404 rules as for accept)."""
    at = _now(now)
    invite = _get_for_invitee(db, invite_id, user, at)
    team_service.lock_team(db, str(invite.team_id))
    invite = _get_for_invitee(db, invite_id, user, at)  # re-read under the lock
    _answer(invite, INVITE_DECLINED, at)
    db.commit()
    return invite


def _lock_teams(db: Session, team_ids: List[str]) -> None:
    """Lock several teams in a stable (sorted) order so two accepts can't deadlock."""
    for team_id in sorted(set(team_ids)):
        team_service.lock_team(db, team_id)


def accept(
    db: Session,
    invite_id: str,
    user: User,
    *,
    expected_role: Optional[str] = None,
    expected_team_id: object = UNSET,
    expected_disband: Optional[bool] = None,
    now: Optional[datetime] = None,
) -> AcceptResult:
    """Move the caller into the invite's team with the invited role.

    Locks the target team and the caller's current team, then: an owner whose team still
    has other members → :class:`InviteConflict`; an owner alone in their team → that
    team is disbanded (resources revert to the caller's private solo path); any other
    membership is simply left. One commit.

    Args:
        expected_role: the role the caller was shown; compared under the lock.
        expected_team_id: the team the caller was on when shown the confirmation
            (``None`` = no team); compared under the lock. Omit to skip the check.
        expected_disband: whether the caller was warned that accepting disbands their
            current team (they are its sole owner). Compared under the lock, so leaving
            a team can't turn into deleting it, nor the reverse. A disband needs it to be
            True *and* ``expected_team_id`` to name the team being disbanded; None skips
            the check only for a switch that deletes nothing.

    Raises:
        InviteNotFound: not the caller's pending, unexpired invite.
        InviteForbidden: the caller's email address is not verified (always required).
        InviteConflict: owner of a team with others, already on that team, the role or
            the caller's team changed since the confirmation was shown, or a race.
    """
    at = _now(now)
    invite = _get_for_invitee(db, invite_id, user, at)
    if not user.email_verified:
        raise InviteForbidden(UNVERIFIED_ACCEPT_MESSAGE)

    target_team_id = str(invite.team_id)
    current = team_service.get_membership(db, str(user.id))
    current_team_id = str(current.team_id) if current is not None else None
    _lock_teams(db, [t for t in (target_team_id, current_team_id) if t])

    # Re-read everything under the locks.
    db.expire_all()
    invite = _get_for_invitee(db, invite_id, user, at)
    if expected_role is not None and invite.role != expected_role:
        raise InviteConflict(
            f"This invitation changed: the role is now {invite.role}. Review it and try again."
        )
    current = team_service.get_membership(db, str(user.id))
    if (str(current.team_id) if current is not None else None) != current_team_id:
        raise InviteConflict("Your team changed while accepting; please try again")
    if expected_team_id is not UNSET and expected_team_id != current_team_id:
        raise InviteConflict(
            "Your team changed since you opened this invitation. Review it and try again."
        )
    if db.get(Team, target_team_id) is None:
        raise InviteNotFound("invite not found")

    left_team_id: Optional[str] = None
    disbanded_team_name: Optional[str] = None
    if current is not None and current_team_id == target_team_id:
        raise InviteConflict("You are already a member of this team")
    if current is not None and current.role == ROLE_OWNER:
        others = (
            db.query(TeamMember)
            .filter(TeamMember.team_id == current_team_id, TeamMember.user_id != user.id)
            .count()
        )
        if others:
            raise InviteConflict("Transfer ownership of your current team first")
    # Past the check above, an owner is alone in their team: accepting disbands it.
    would_disband = current is not None and current.role == ROLE_OWNER
    # Deleting a team needs explicit consent bound to that team: a missing flag, or a
    # flag without the team id the dialog showed, never authorises it.
    if would_disband and (expected_team_id is UNSET or expected_team_id != current_team_id):
        raise InviteConflict(
            "Accepting would disband your current team. Review the invitation and try again."
        )
    if (expected_disband is not None or would_disband) and expected_disband != would_disband:
        change = "now disband" if would_disband else "no longer disband"
        raise InviteConflict(
            f"Your team changed since you opened this invitation: accepting would {change} "
            "your current team. Review it and try again."
        )
    if current is not None:
        if current.role == ROLE_OWNER:
            assert current_team_id is not None
            team_service.sweep_team(db, current_team_id)
            old_team = db.get(Team, current_team_id)
            if old_team is not None:
                disbanded_team_name = str(old_team.name)
                db.delete(old_team)
        else:
            db.delete(current)
            assert current_team_id is not None
            revoke_pending_for_member(db, current_team_id, str(user.id))
        left_team_id = current_team_id
        db.flush()

    db.add(TeamMember(team_id=target_team_id, user_id=user.id, role=invite.role))
    _answer(invite, INVITE_ACCEPTED, at)
    try:
        db.commit()
    except IntegrityError:
        logger.exception("Accepting invite %s failed on a constraint; answering 409", invite_id)
        db.rollback()
        raise InviteConflict(
            "Could not switch teams due to concurrent activity; please retry"
        ) from None
    team_service.invalidate_resource_caches()
    return AcceptResult(invite, left_team_id, disbanded_team_name)


def delete_invites_to(db: Session, email: str) -> int:
    """Delete every invite addressed to ``email`` (account erasure). Does not commit."""
    return (
        db.query(TeamInvite)
        .filter(TeamInvite.email == normalise_email(email))
        .delete(synchronize_session=False)
    )
