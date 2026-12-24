"""Team management endpoints (COLLAB-01).

The caller's team is resolved from their membership. Member management (add / change
role / remove) requires an owner or admin role; anyone in the team can read it.
Comments and approval gates (the rest of COLLAB-01) are separate future slices.

Adding people goes through pending invites (BUGS #320): a manager invites an email,
the answer is the same whoever the address belongs to, and the invitee accepts in-app.
"""

import logging
import os
import unicodedata
from datetime import datetime
from typing import List, Literal, Optional, cast

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth_dependency import get_current_user
from backend.models import Team, User
from backend.models.team import ROLE_OWNER, TeamInvite
from backend.services import audit_service, crud, team_invite_service, team_service
from backend.utils.http_rate_limiter import INVITE_LIMIT, standard_limiter

logger = logging.getLogger(__name__)

router = APIRouter()


class TeamMemberResponse(BaseModel):
    user_id: str
    email: str
    full_name: Optional[str] = None
    role: str


class TeamResponse(BaseModel):
    team_id: str
    name: str
    my_role: str
    members: List[TeamMemberResponse]


class MyTeamResponse(BaseModel):
    """The caller's team, or ``team: null`` when they are solo (not on a team)."""

    team: Optional[TeamResponse] = None


TEAM_NAME_MAX_LENGTH = 80


class CreateTeamRequest(BaseModel):
    name: str = Field(max_length=TEAM_NAME_MAX_LENGTH)


class AddMemberRequest(BaseModel):
    email: EmailStr
    role: str = "viewer"


class ChangeRoleRequest(BaseModel):
    role: str


class TransferOwnershipRequest(BaseModel):
    user_id: str


def _require_membership(db: Session, user: User) -> str:
    """Return the caller's team_id, or 404 if they somehow have no team."""
    team_id = team_service.user_team_id(db, str(user.id))
    if team_id is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="You are not on a team")
    return team_id


def _require_manager(db: Session, user: User) -> str:
    """Return the caller's team_id, requiring an owner/admin role (else 403)."""
    team_id = _require_membership(db, user)
    if not team_service.is_manager(db, str(user.id)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only a team owner or admin can manage members",
        )
    return team_id


def _require_owner(db: Session, user: User) -> str:
    """Return the caller's team_id, requiring the owner role (else 403)."""
    team_id = _require_membership(db, user)
    if not team_service.is_owner(db, str(user.id)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the team owner can do this",
        )
    return team_id


def _members_response(db: Session, team_id: str, my_role: str, name: str) -> TeamResponse:
    members = team_service.list_members(db, team_id)
    out: List[TeamMemberResponse] = []
    for m in members:
        u = crud.get_user(db, m.user_id)
        out.append(
            TeamMemberResponse(
                user_id=m.user_id,
                email=u.email if u else m.user_id,
                full_name=u.full_name if u else None,
                role=m.role,
            )
        )
    return TeamResponse(team_id=team_id, name=name, my_role=my_role, members=out)


@router.get("/me", response_model=MyTeamResponse)
def get_my_team(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """The caller's team, role, and members — or ``team: null`` if they are solo."""
    membership = team_service.get_membership(db, current_user.id)
    if membership is None:
        return MyTeamResponse(team=None)
    team = db.query(Team).filter(Team.id == membership.team_id).first()
    name = team.name if team else membership.team_id
    return MyTeamResponse(team=_members_response(db, membership.team_id, membership.role, name))


@router.post("", response_model=TeamResponse, status_code=status.HTTP_201_CREATED)
def create_team_endpoint(
    body: CreateTeamRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Create a team (the caller becomes its owner). Rejects a caller already on a team.

    The caller's existing team-less clients/projects are moved into the new team.
    """
    try:
        team = team_service.create_team(db, current_user, body.name)
    except team_service.TeamConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except team_service.TeamError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    audit_service.record(
        db,
        current_user,
        action="Created team",
        action_type="create",
        resource_type="team",
        resource_id=team.id,
        resource_name=team.name,
        request=request,
    )
    membership = team_service.get_membership(db, current_user.id)
    return _members_response(db, team.id, membership.role, team.name)


class InviteResponse(BaseModel):
    """One invite as a manager sees it: only what a manager typed, nothing about accounts."""

    id: str
    email: str
    role: str
    status: str
    invited_by: Optional[str] = None
    created_at: datetime
    expires_at: datetime


class InviteCreatedResponse(BaseModel):
    """The single answer to every valid invite (registered, unknown, member, re-invite)."""

    status: Literal["invited"] = "invited"
    invite: InviteResponse


class AcceptInviteRequest(BaseModel):
    """Optional body for accept: the terms the invitee was shown, re-checked under the lock.

    ``expected_team_id`` is the team the invitee was on when the confirmation was shown;
    send ``null`` for "no team". Leaving the key out skips that check.
    ``expected_disband`` is whether the confirmation warned that accepting disbands the
    invitee's current team; leaving it out skips that check.
    """

    expected_role: Optional[str] = None
    expected_team_id: Optional[str] = None
    expected_disband: Optional[bool] = None


class InviteListResponse(BaseModel):
    invites: List[InviteResponse]


class MyInviteResponse(BaseModel):
    """An invite addressed to the caller."""

    id: str
    team_name: str
    role: str
    invited_by: Optional[str] = None
    expires_at: datetime


class MyInviteListResponse(BaseModel):
    invites: List[MyInviteResponse]


def _display_name(db: Session, user_id: object) -> Optional[str]:
    """A user's full name, else email, for showing who sent an invite."""
    if not user_id:
        return None
    u = crud.get_user(db, str(user_id))
    if u is None:
        return None
    return str(u.full_name or u.email)


def _invite_out(db: Session, invite: TeamInvite) -> InviteResponse:
    """Serialise an invite for its team's managers (timestamps as aware UTC)."""
    return InviteResponse(
        id=str(invite.id),
        email=str(invite.email),
        role=str(invite.role),
        # A declined invite reads as pending until it expires (spec v1.1, M4).
        status=team_invite_service.manager_status(invite),
        invited_by=_display_name(db, invite.invited_by_user_id),
        created_at=team_invite_service.as_utc(cast(datetime, invite.created_at)),
        expires_at=team_invite_service.as_utc(cast(datetime, invite.expires_at)),
    )


EMAIL_NAME_MAX = 100
"""Longest team or inviter name put into an invite email (characters)."""


def _email_safe(value: str) -> str:
    """``value`` without control/format characters, trimmed and capped for an email.

    Team and inviter names are user-chosen; stripping every Unicode "C*" character
    (controls such as CR/LF, bidi overrides, zero-width marks) keeps them from forging
    lines or reordering text in the message.
    """
    cleaned = "".join(ch for ch in value if not unicodedata.category(ch).startswith("C"))
    return cleaned.strip()[:EMAIL_NAME_MAX]


def _invite_link() -> Optional[str]:
    """The in-app Team page an invitee opens to accept (no token: accepting needs login).

    ``FRONTEND_URL``, else ``APP_BASE_URL``, + ``/dashboard/team``; None when neither is
    set (the email then goes out without a link — there is no hardcoded fallback host).
    """
    base = os.getenv("FRONTEND_URL") or os.getenv("APP_BASE_URL")
    if not base:
        return None
    return f"{base.rstrip('/')}/dashboard/team"


def _format_expiry(expires_at: datetime) -> str:
    """The invite expiry for an email, with its time zone: ``December 30, 2026 at 15:00 (UTC)``."""
    at = team_invite_service.as_utc(expires_at)
    return f"{at.strftime('%B')} {at.day}, {at.year} at {at.strftime('%H:%M')} (UTC)"


def _send_team_invite_email(
    *, to_email: str, inviter_name: str, team_name: str, role: str, expires_at: datetime
) -> None:
    """Email an invite notice as a background task (BUGS #320).

    Best-effort like ``_send_verification_email``: skipped (logged) when no outbound
    email transport is configured, and any failure is logged, never raised, so the
    invite response never depends on email. Sent to any address, registered or not.
    Names are sanitised (:func:`_email_safe`); without a configured base URL the email
    has no link and a warning is logged.
    """
    try:
        from agent.email_system import EmailSystem

        system = EmailSystem()
        if not system.can_deliver():
            logger.info("Team invite email skipped: no outbound email transport configured")
            return
        link = _invite_link()
        if link is None:
            logger.warning(
                "Team invite email sent without a link: set FRONTEND_URL or APP_BASE_URL"
            )
        ok, detail = system.send_team_invite(
            to_email=to_email,
            inviter_name=_email_safe(inviter_name) or "A teammate",
            team_name=_email_safe(team_name),
            role=role,
            team_link=link,
            expires_on=_format_expiry(expires_at),
        )
        if not ok:
            logger.warning("Team invite email was not sent: %s", detail)
    except Exception:  # noqa: BLE001 - email is best-effort
        logger.exception("Failed to send team invite email")


def _create_invite(
    request: Request,
    body: "AddMemberRequest",
    background_tasks: BackgroundTasks,
    db: Session,
    current_user: User,
) -> InviteCreatedResponse:
    """Shared body of ``POST /invites`` and its ``POST /members`` alias.

    Registered, unknown and already-invited emails all get the same 202 and body
    (BUGS #317/#320). The one exception is an address already on the caller's own team:
    409 ``Already a member`` (those members are visible to the caller anyway).
    """
    team_id = _require_manager(db, current_user)
    # Reject a bad role up front so the answer cannot depend on who the email belongs to.
    if not team_invite_service.is_valid_role(body.role):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid role")
    try:
        invite, send_email = team_invite_service.issue(
            db, team_id, str(body.email), body.role, current_user
        )
    except team_invite_service.InviteConflict as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except team_invite_service.InviteForbidden as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    team = db.get(Team, team_id)
    team_name = str(team.name) if team else team_id
    # Re-invites inside the throttle window send nothing; the answer is the same.
    if send_email:
        try:
            background_tasks.add_task(
                _send_team_invite_email,
                to_email=str(invite.email),
                inviter_name=_display_name(db, str(current_user.id)) or "A teammate",
                team_name=team_name,
                role=str(invite.role),
                expires_at=team_invite_service.as_utc(cast(datetime, invite.expires_at)),
            )
        except Exception:  # noqa: BLE001 - the email must never change the answer
            logger.exception("Could not queue the team invite email")
    # Only a masked form of the typed address reaches the audit trail (it may be anyone's).
    audit_service.record(
        db,
        current_user,
        action="Invited to team",
        action_type="create",
        resource_type="team_invite",
        resource_id=invite.id,
        resource_name=team_name,
        details=f"role={invite.role} invitee={audit_service.mask_email(str(invite.email))}",
        request=request,
    )
    return InviteCreatedResponse(invite=_invite_out(db, invite))


# /invites and its /members alias share one per-user bucket (INVITE_LIMIT, 30/hour).
_invite_rate_limit = standard_limiter.shared_limit(INVITE_LIMIT, scope="team-invite")


@router.post("/invites", response_model=InviteCreatedResponse, status_code=status.HTTP_202_ACCEPTED)
@_invite_rate_limit
def create_invite(
    request: Request,
    body: AddMemberRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Invite an email into the caller's team (owner/admin only).

    ``202 {"status": "invited", "invite": {...}}`` for a valid role, whoever the
    address belongs to, except that an address already on the caller's own team is
    ``409 Already a member``; the member list changes only when the invitee accepts. Invalid
    role → 400; the team's pending-invite cap (50) → 409. Rate limit: INVITE_LIMIT
    (30/hour per user, shared with ``POST /members``). A re-invite re-sends the email
    only if none went out for that invite in the last 10 minutes.
    """
    return _create_invite(request, body, background_tasks, db, current_user)


@router.post("/members", response_model=InviteCreatedResponse, status_code=status.HTTP_202_ACCEPTED)
@_invite_rate_limit
def add_member(
    request: Request,
    body: AddMemberRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Alias of ``POST /invites`` kept for older clients: sends an invite, adds nobody."""
    return _create_invite(request, body, background_tasks, db, current_user)


@router.get("/invites", response_model=InviteListResponse)
def list_invites(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """The caller's team's unexpired invites (owner/admin only).

    A declined invite is listed exactly like a pending one until it expires, so the
    list never shows who declined (spec v1.1).
    """
    team_id = _require_manager(db, current_user)
    invites = team_invite_service.list_pending(db, team_id)
    return InviteListResponse(invites=[_invite_out(db, i) for i in invites])


@router.get("/invites/mine", response_model=MyInviteListResponse)
def list_my_invites(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Pending, unexpired invites addressed to the caller's account email."""
    out: List[MyInviteResponse] = []
    for invite in team_invite_service.list_mine(db, current_user):
        team = db.get(Team, invite.team_id)
        out.append(
            MyInviteResponse(
                id=str(invite.id),
                team_name=str(team.name) if team else str(invite.team_id),
                role=str(invite.role),
                invited_by=_display_name(db, invite.invited_by_user_id),
                expires_at=team_invite_service.as_utc(cast(datetime, invite.expires_at)),
            )
        )
    return MyInviteListResponse(invites=out)


@router.delete("/invites/{invite_id}", status_code=status.HTTP_200_OK)
def revoke_invite(
    invite_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Revoke one of the caller's team's pending invites (owner/admin). 404 otherwise."""
    team_id = _require_manager(db, current_user)
    try:
        invite = team_invite_service.revoke(db, team_id, invite_id, current_user)
    except team_invite_service.InviteForbidden as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except team_invite_service.InviteNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Invite not found"
        ) from exc
    audit_service.record(
        db,
        current_user,
        action="Revoked team invite",
        action_type="delete",
        resource_type="team_invite",
        resource_id=invite.id,
        details=f"team={team_id} invitee={audit_service.mask_email(str(invite.email))}",
        request=request,
    )
    return {"status": "success", "message": "Invite revoked"}


@router.post("/invites/{invite_id}/accept", status_code=status.HTTP_200_OK)
def accept_invite(
    invite_id: str,
    request: Request,
    body: Optional[AcceptInviteRequest] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Accept an invite addressed to the caller and move into that team.

    404 unless it is the caller's pending, unexpired invite; 403 when the caller's
    email address is unverified (always, whatever REQUIRE_EMAIL_VERIFICATION says); 409
    when the caller owns a team that still has other members, is already on the team,
    or sent an ``expected_role`` / ``expected_team_id`` / ``expected_disband`` that no
    longer matches. Old solo
    work stays private to the caller (Decision #213). A disbanded solo team is audited.
    """
    expected_team_id: object = team_invite_service.UNSET
    if body is not None and "expected_team_id" in body.model_fields_set:
        expected_team_id = body.expected_team_id
    try:
        invite, left_team_id, disbanded_team_name = team_invite_service.accept(
            db,
            invite_id,
            current_user,
            expected_role=body.expected_role if body is not None else None,
            expected_team_id=expected_team_id,
            expected_disband=body.expected_disband if body is not None else None,
        )
    except team_invite_service.InviteNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Invite not found"
        ) from exc
    except team_invite_service.InviteForbidden as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except team_invite_service.InviteConflict as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    audit_service.record(
        db,
        current_user,
        action="Accepted team invite",
        action_type="update",
        resource_type="team_invite",
        resource_id=invite.id,
        details=f"team={invite.team_id} role={invite.role} left={left_team_id or '-'}",
        request=request,
    )
    if disbanded_team_name is not None:
        audit_service.record(
            db,
            current_user,
            action="Deleted team",
            action_type="delete",
            resource_type="team",
            resource_id=left_team_id,
            resource_name=disbanded_team_name,
            details=f"disbanded on accepting invite {invite.id}",
            request=request,
        )
    return {"status": "success", "team_id": invite.team_id, "role": invite.role}


@router.post("/invites/{invite_id}/decline", status_code=status.HTTP_200_OK)
def decline_invite(
    invite_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Decline an invite addressed to the caller (same 404 rules as accept)."""
    try:
        invite = team_invite_service.decline(db, invite_id, current_user)
    except team_invite_service.InviteNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Invite not found"
        ) from exc
    audit_service.record(
        db,
        current_user,
        action="Declined team invite",
        action_type="update",
        resource_type="team_invite",
        resource_id=invite.id,
        details=f"team={invite.team_id} invitee={audit_service.mask_email(str(invite.email))}",
        request=request,
    )
    return {"status": "success", "message": "Invite declined"}


@router.patch("/members/{user_id}", response_model=TeamResponse)
def change_member_role(
    user_id: str,
    body: ChangeRoleRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Change a member's role (owner/admin only). The owner's role is immutable here."""
    team_id = _require_manager(db, current_user)
    try:
        team_service.change_role(db, team_id, user_id, body.role)
    except team_service.TeamError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    membership = team_service.get_membership(db, current_user.id)
    team = db.query(Team).filter(Team.id == team_id).first()
    return _members_response(db, team_id, membership.role, team.name if team else team_id)


@router.delete("/members/{user_id}", status_code=status.HTTP_200_OK)
def remove_member(
    user_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Remove a member (owner/admin), or leave the team yourself. Owner can't be removed."""
    team_id = _require_membership(db, current_user)
    # Managers can remove anyone (except the owner); a non-manager may only remove self.
    if user_id != current_user.id and not team_service.is_manager(db, str(current_user.id)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only a team owner or admin can remove other members",
        )
    if (
        user_id == current_user.id
        and team_service.user_role(db, str(current_user.id)) == ROLE_OWNER
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The team owner cannot leave; transfer ownership or delete the team",
        )
    try:
        team_service.remove_member(db, team_id, user_id)
    except team_service.TeamError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    is_leaving = user_id == current_user.id
    audit_service.record(
        db,
        current_user,
        action="Left team" if is_leaving else "Removed team member",
        action_type="delete",
        resource_type="team",
        resource_id=team_id,
        details=None if is_leaving else f"member={user_id}",
        request=request,
    )
    return {"status": "success", "message": "Member removed"}


@router.post("/transfer", status_code=status.HTTP_200_OK)
def transfer_ownership_endpoint(
    body: TransferOwnershipRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Transfer team ownership to another member (owner only). The caller becomes admin."""
    team_id = _require_owner(db, current_user)
    try:
        team_service.transfer_ownership(db, team_id, str(current_user.id), body.user_id)
    except team_service.TeamError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {"status": "success", "message": "Ownership transferred"}


@router.delete(
    "",
    status_code=status.HTTP_200_OK,
    responses={
        status.HTTP_409_CONFLICT: {
            "description": "Sustained concurrent activity prevented a clean teardown; "
            "retry (the underlying error is logged server-side — Decision #214)."
        }
    },
)
def delete_team_endpoint(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Disband the team (owner only). Resources revert to their creators (solo).

    If sustained concurrent activity prevents a clean teardown after bounded retries,
    returns 409 (retryable) rather than a false success — the underlying error is logged
    server-side for visibility (Decision #214).
    """
    team_id = _require_owner(db, current_user)
    doomed = db.query(Team).filter(Team.id == team_id).first()
    team_name = doomed.name if doomed else None
    try:
        team_service.delete_team(db, team_id)
    except team_service.TeamError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    audit_service.record(
        db,
        current_user,
        action="Deleted team",
        action_type="delete",
        resource_type="team",
        resource_id=team_id,
        resource_name=team_name,
        request=request,
    )
    return {"status": "success", "message": "Team deleted"}


@router.post("/adopt-resources", status_code=status.HTTP_200_OK)
def adopt_resources_endpoint(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Move the caller's own team-less (solo) clients/projects into their team.

    The explicit, self-consented counterpart to the no-auto-migrate-on-invite policy
    (Decision #213): a member deliberately brings their prior solo work into the team.
    """
    team_id = _require_membership(db, current_user)
    moved = team_service.adopt_resources(db, str(current_user.id), team_id)
    return {"status": "success", "moved": moved}
