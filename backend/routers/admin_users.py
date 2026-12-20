"""
Admin-only user management endpoints (TR-023).

Provides admin capabilities for:
- User activation/deactivation
- Promoting users to admin
- Listing all users
- User management operations

All endpoints require admin (is_superuser=True) authentication.
"""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy.orm import Session
from typing import List, Optional

from backend.config import settings
from backend.database import get_db
from backend.middleware.auth_dependency import get_current_user
from backend.models import User
from backend.schemas.auth import (
    AdminUserCreate,
    PasswordResetRequest,
    UserResponse,
    UserStatsResponse,
)
from backend.schemas.credit_schemas import GrantCreditsRequest, GrantCreditsResponse
from backend.services import admin_guard, audit_service, credit_service, crud
from backend.services.session_revocation_service import revoke_jti, revoke_user_sessions
from backend.utils.auth import get_password_hash
from backend.utils.logger import logger

router = APIRouter()


def _keep_an_admin(db: Session, user: User, action: str) -> None:
    """Lock the admin set, re-read ``user``, and refuse (400) the last active admin.

    Called before any deactivation or demotion, whatever ``user`` looked like
    before: its state is only trusted once re-read under the lock (Codex reviews
    of 73fc697 and a8d42e5). The caller's change must commit on ``db``.
    """
    try:
        admin_guard.guard_admin_removal(db, user, action)
    except admin_guard.LastAdministratorError as err:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(err)) from err


def require_admin(current_user: User = Depends(get_current_user)) -> User:
    """
    Dependency to verify user is an admin (superuser).

    Raises:
        HTTPException 403: User is not an admin

    Returns:
        User instance if admin
    """
    if not current_user.is_superuser:
        logger.warning(
            f"Admin access denied: User {current_user.email} "
            f"attempted admin operation without superuser privileges"
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Admin privileges required"
        )
    return current_user


def require_super_admin(current_user: User = Depends(get_current_user)) -> User:
    """
    Dependency to verify user is a super admin (original system administrator).

    Super admins are defined in SUPER_ADMIN_EMAILS environment variable.
    Only these users can perform privileged operations like granting free credits.

    Raises:
        HTTPException 403: User is not a super admin

    Returns:
        User instance if super admin
    """
    if not current_user.is_superuser:
        logger.warning(f"Super admin access denied: User {current_user.email} " f"is not an admin")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Super admin privileges required",
        )

    # Check if user email is in super admin list
    super_admin_emails = settings.super_admin_emails_list
    if current_user.email.lower() not in super_admin_emails:
        logger.warning(
            f"Super admin access denied: User {current_user.email} "
            f"is admin but not in SUPER_ADMIN_EMAILS list"
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Super admin privileges required. Only original system administrators can perform this action.",
        )

    return current_user


@router.post("/users/{user_id}/activate", response_model=UserResponse)
async def activate_user(
    user_id: str, db: Session = Depends(get_db), admin: User = Depends(require_admin)
):
    """
    Admin endpoint to activate a user account (TR-023).

    Sets is_active=True, allowing the user to authenticate.

    Args:
        user_id: User ID to activate
        admin: Current admin user (verified by require_admin dependency)

    Returns:
        Updated user data

    Raises:
        404: User not found
        403: Not an admin
    """
    logger.info(f"Admin {admin.email} activating user {user_id}")

    user = crud.get_user(db, user_id)
    if not user:
        logger.warning(f"Activation failed: User {user_id} not found")
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    # Additions take the same lock, so a removal that judged this user "not an
    # active admin" can't be overtaken by this change (Codex review of a8d42e5).
    admin_guard.lock_admin_set(db)

    # Update activation status
    user.is_active = True
    db.commit()
    db.refresh(user)

    logger.info(f"User {user.email} activated by admin {admin.email}")
    audit_service.record(
        db,
        admin,
        action="Activated user",
        action_type="update",
        resource_type="user",
        resource_id=user.id,
        resource_name=user.email,
    )

    return UserResponse(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        is_active=user.is_active,
        is_superuser=user.is_superuser,
        created_at=user.created_at,
        updated_at=user.updated_at,
    )


@router.post("/users/{user_id}/deactivate", response_model=UserResponse)
async def deactivate_user(
    user_id: str, db: Session = Depends(get_db), admin: User = Depends(require_admin)
):
    """
    Admin endpoint to deactivate a user account (TR-023).

    Sets is_active=False, preventing the user from authenticating.

    Args:
        user_id: User ID to deactivate
        admin: Current admin user (verified by require_admin dependency)

    Returns:
        Updated user data

    Raises:
        404: User not found
        403: Not an admin
        400: Cannot deactivate yourself
    """
    logger.info(f"Admin {admin.email} deactivating user {user_id}")

    # Prevent admin from deactivating themselves
    if user_id == admin.id:
        logger.warning(f"Admin {admin.email} attempted to deactivate their own account")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot deactivate your own account",
        )

    user = crud.get_user(db, user_id)
    if not user:
        logger.warning(f"Deactivation failed: User {user_id} not found")
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    _keep_an_admin(db, user, "deactivate")

    # Update activation status
    user.is_active = False
    db.commit()
    db.refresh(user)

    logger.info(f"User {user.email} deactivated by admin {admin.email}")
    audit_service.record(
        db,
        admin,
        action="Deactivated user",
        action_type="update",
        resource_type="user",
        resource_id=user.id,
        resource_name=user.email,
    )

    return UserResponse(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        is_active=user.is_active,
        is_superuser=user.is_superuser,
        created_at=user.created_at,
        updated_at=user.updated_at,
    )


@router.post("/users/{user_id}/promote", response_model=UserResponse)
async def promote_to_admin(
    user_id: str, db: Session = Depends(get_db), admin: User = Depends(require_admin)
):
    """
    Admin endpoint to promote a user to admin (superuser) status (TR-023).

    Sets is_superuser=True, granting admin privileges.

    IMPORTANT: Use this with caution. Admins have full access to all resources.

    Args:
        user_id: User ID to promote
        admin: Current admin user (verified by require_admin dependency)

    Returns:
        Updated user data

    Raises:
        404: User not found
        403: Not an admin
        400: User is already an admin
    """
    logger.info(f"Admin {admin.email} promoting user {user_id} to admin")

    user = crud.get_user(db, user_id)
    if not user:
        logger.warning(f"Promotion failed: User {user_id} not found")
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    admin_guard.lock_admin_set(db)  # see activate_user
    db.refresh(user)
    if user.is_superuser:
        db.rollback()
        logger.warning(f"Promotion failed: User {user.email} is already an admin")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="User is already an admin"
        )

    # Promote to admin
    user.is_superuser = True
    db.commit()
    db.refresh(user)

    logger.info(f"User {user.email} promoted to admin by {admin.email}")
    audit_service.record(
        db,
        admin,
        action="Granted admin role",
        action_type="security",
        resource_type="user",
        resource_id=user.id,
        resource_name=user.email,
    )

    return UserResponse(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        is_active=user.is_active,
        is_superuser=user.is_superuser,
        created_at=user.created_at,
        updated_at=user.updated_at,
    )


@router.post("/users/{user_id}/demote", response_model=UserResponse)
async def demote_from_admin(
    user_id: str, db: Session = Depends(get_db), admin: User = Depends(require_admin)
):
    """
    Admin endpoint to demote a user from admin (superuser) status (TR-023).

    Sets is_superuser=False, revoking admin privileges.

    Args:
        user_id: User ID to demote
        admin: Current admin user (verified by require_admin dependency)

    Returns:
        Updated user data

    Raises:
        404: User not found
        403: Not an admin
        400: Cannot demote yourself or user is not an admin
    """
    logger.info(f"Admin {admin.email} demoting user {user_id} from admin")

    # Prevent admin from demoting themselves
    if user_id == admin.id:
        logger.warning(f"Admin {admin.email} attempted to demote themselves")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot demote your own admin privileges",
        )

    user = crud.get_user(db, user_id)
    if not user:
        logger.warning(f"Demotion failed: User {user_id} not found")
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    _keep_an_admin(db, user, "demote")  # re-reads user under the lock
    if not user.is_superuser:
        db.rollback()
        logger.warning(f"Demotion failed: User {user.email} is not an admin")
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="User is not an admin")

    # Demote from admin
    user.is_superuser = False
    db.commit()
    db.refresh(user)

    logger.info(f"User {user.email} demoted from admin by {admin.email}")
    audit_service.record(
        db,
        admin,
        action="Removed admin role",
        action_type="security",
        resource_type="user",
        resource_id=user.id,
        resource_name=user.email,
    )

    return UserResponse(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        is_active=user.is_active,
        is_superuser=user.is_superuser,
        created_at=user.created_at,
        updated_at=user.updated_at,
    )


@router.post("/users/{user_id}/reset-password", response_model=UserResponse)
def reset_user_password(
    user_id: str,
    request: "PasswordResetRequest",
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    """
    Admin endpoint to reset a user's password (TR-023).

    Allows administrators to reset any user's password. The new password
    must meet the same strength requirements as during registration.

    Args:
        user_id: ID of the user whose password will be reset
        request: PasswordResetRequest containing new_password
        admin: Current admin user (verified by require_admin dependency)

    Returns:
        UserResponse: Updated user information

    Raises:
        HTTPException 404: User not found
        HTTPException 400: Password validation failed
    """
    # Find the user
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"User not found: {user_id}"
        )

    # Hash and update the password; stamp the change so the target user's existing
    # sessions are revoked (incl. legacy tokens without a "pv" claim) — same
    # session-revocation guarantee as self-service change-password.
    from datetime import datetime, timezone

    user.hashed_password = get_password_hash(request.new_password)
    user.password_changed_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(user)

    logger.info(f"Admin {admin.email} reset password for user {user.email}")
    audit_service.record(
        db,
        admin,
        action="Reset user password",
        action_type="security",
        resource_type="user",
        resource_id=user.id,
        resource_name=user.email,
    )

    return UserResponse(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        is_active=user.is_active,
        is_superuser=user.is_superuser,
        created_at=user.created_at,
        updated_at=user.updated_at,
    )


class MFAPolicyRequest(BaseModel):
    """Whether the target account is required to keep MFA on (BUGS #172)."""

    required: bool


class RevokeTokenRequest(BaseModel):
    """Blacklist one specific compromised token by its jti (GAP-AUTH-03)."""

    jti: str
    token_type: Optional[str] = None
    reason: Optional[str] = None


@router.post("/users/{user_id}/revoke-sessions", status_code=status.HTTP_200_OK)
def revoke_user_sessions_endpoint(
    user_id: str,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    """Admin: kill ALL of a user's active sessions on demand (GAP-AUTH-03).

    Unlike an admin password reset, this revokes sessions without changing the
    target's password — a per-user cutoff over token issue time. Audit-logged.
    """
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"User not found: {user_id}"
        )

    revoke_user_sessions(db, user_id, reason=f"admin_revoke by {admin.email}")
    audit_service.log_action(
        db,
        user_id=admin.id,
        user_email=admin.email,
        action="Revoked all user sessions",
        action_type="security",
        resource_type="user",
        resource_id=user_id,
        resource_name=user.email,
        ip_address=audit_service.get_client_ip(request),
    )
    logger.info(f"Admin {admin.email} revoked all sessions for user {user.email}")
    return {"status": "success", "message": f"All sessions revoked for {user.email}"}


@router.post("/users/{user_id}/mfa-policy", status_code=status.HTTP_200_OK)
def set_mfa_policy(
    user_id: str,
    body: MFAPolicyRequest,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    """Admin: lock (or release) an account's MFA, i.e. set `users.mfa_enforced` (BUGS #172).

    This is the only writer of that flag. Enrollment used to set it implicitly for
    superusers, which punished anyone who volunteered for MFA by making it permanent;
    the policy is an operator decision, so an operator makes it.

    What the flag means today: a locked account cannot turn MFA off (`/api/mfa/disable`
    returns 403). It does NOT force an un-enrolled account to enroll — login-time
    enforcement (`should_enforce_mfa`) is still off and needs a forced-enrollment UI
    before it can be turned on. Audit-logged.
    """
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"User not found: {user_id}"
        )

    if body.required and not user.mfa_enabled:
        # Locking an account that has nothing enrolled would be a no-op the operator
        # would misread as "this account is protected now": nothing forces enrollment at
        # login yet. Review pushed back that this blocks re-imposing MFA on someone who
        # just disabled it — true, and the honest answer is that the control for that
        # (forced enrollment) does not exist; recording an inert flag would not create it.
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="User has not enrolled in MFA yet, so it cannot be required for them",
        )

    user.mfa_enforced = bool(body.required)
    # The policy change and its audit record land in ONE transaction: log_action commits
    # the caller's session, so the pending mutation above is committed with the audit row
    # or not at all. raise_on_error makes the audit load-bearing (the flag is a security
    # control — it must not change unrecorded), and a failure becomes a 500 with nothing
    # persisted instead of either half happening quietly. See BUGS.md Decision #237.
    audit_service.log_action(
        db,
        user_id=admin.id,
        user_email=admin.email,
        action=("Required MFA for user" if body.required else "Released MFA requirement"),
        action_type="security",
        resource_type="user",
        resource_id=user_id,
        resource_name=user.email,
        ip_address=audit_service.get_client_ip(request),
        raise_on_error=True,
    )

    logger.info(f"Admin {admin.email} set mfa_enforced={user.mfa_enforced} for user {user.email}")
    return {
        "status": "success",
        "user_id": user_id,
        "mfa_enforced": bool(user.mfa_enforced),
    }


@router.post("/revoke-token", status_code=status.HTTP_200_OK)
def revoke_token_endpoint(
    body: RevokeTokenRequest,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    """Admin: blacklist a single compromised session/refresh token by its jti.

    The jti is surfaced in security logs / audit trails; killing it invalidates that
    one token immediately without touching the user's other sessions. Audit-logged.
    """
    revoke_jti(
        db,
        body.jti,
        token_type=body.token_type,
        reason=body.reason or f"admin_revoke by {admin.email}",
    )
    audit_service.log_action(
        db,
        user_id=admin.id,
        user_email=admin.email,
        action="Revoked token",
        action_type="security",
        resource_type="token",
        resource_id=body.jti,
        ip_address=audit_service.get_client_ip(request),
    )
    logger.info(f"Admin {admin.email} revoked token jti={body.jti}")
    return {"status": "success", "message": "Token revoked"}


@router.get("/users", response_model=List[UserResponse])
async def list_all_users(
    skip: int = 0,
    limit: int = 100,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    """
    Admin endpoint to list all users (TR-023).

    Args:
        skip: Number of records to skip (pagination)
        limit: Maximum number of records to return
        admin: Current admin user (verified by require_admin dependency)

    Returns:
        List of all users

    Raises:
        403: Not an admin
    """
    logger.debug(f"Admin {admin.email} listing all users (skip={skip}, limit={limit})")

    users = db.query(User).offset(skip).limit(limit).all()

    return [
        UserResponse(
            id=user.id,
            email=user.email,
            full_name=user.full_name,
            is_active=user.is_active,
            is_superuser=user.is_superuser,
            created_at=user.created_at,
            updated_at=user.updated_at,
        )
        for user in users
    ]


@router.get("/users/inactive", response_model=List[UserResponse])
async def list_inactive_users(
    skip: int = 0,
    limit: int = 100,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    """
    Admin endpoint to list inactive users awaiting activation (TR-023).

    Useful for reviewing pending user registrations.

    Args:
        skip: Number of records to skip (pagination)
        limit: Maximum number of records to return
        admin: Current admin user (verified by require_admin dependency)

    Returns:
        List of inactive users

    Raises:
        403: Not an admin
    """
    logger.debug(f"Admin {admin.email} listing inactive users (skip={skip}, limit={limit})")

    users = db.query(User).filter(User.is_active.is_(False)).offset(skip).limit(limit).all()

    return [
        UserResponse(
            id=user.id,
            email=user.email,
            full_name=user.full_name,
            is_active=user.is_active,
            is_superuser=user.is_superuser,
            created_at=user.created_at,
            updated_at=user.updated_at,
        )
        for user in users
    ]


@router.get("/users/stats", response_model=UserStatsResponse)
async def get_user_stats(
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    """
    Admin endpoint to get user statistics.

    Returns counts for total, active, inactive, and admin users.

    Args:
        admin: Current admin user (verified by require_admin dependency)

    Returns:
        User statistics

    Raises:
        403: Not an admin
    """
    logger.debug(f"Admin {admin.email} fetching user stats")

    total = db.query(User).count()
    active = db.query(User).filter(User.is_active.is_(True)).count()
    inactive = db.query(User).filter(User.is_active.is_(False)).count()
    admins = db.query(User).filter(User.is_superuser.is_(True)).count()

    return UserStatsResponse(
        total=total,
        active=active,
        inactive=inactive,
        admins=admins,
    )


@router.post(
    "/users",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_user(
    user_data: AdminUserCreate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    """
    Admin endpoint to create a new user.

    Creates a user with the specified email, password, name, and optionally
    grants admin privileges.

    Args:
        user_data: User creation data (email, password, full_name, is_superuser)
        admin: Current admin user (verified by require_admin dependency)

    Returns:
        Created user data

    Raises:
        403: Not an admin
        400: Email already registered
    """
    from datetime import datetime, timezone

    logger.info(f"Admin {admin.email} creating new user: {user_data.email}")

    # Check if email already exists
    existing_user = db.query(User).filter(User.email == user_data.email).first()
    if existing_user:
        logger.warning(f"User creation failed: Email {user_data.email} already registered")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email already registered",
        )

    # Create new user.
    # GAP-AUTH-02: an admin typed this address and set the password out of band, so the
    # account is operator-vouched and starts verified. There is no invite/verification
    # email on this path, so leaving it unverified would lock the user out entirely once
    # REQUIRE_EMAIL_VERIFICATION is on (the gate runs on every authenticated request).
    new_user = User(
        id=f"user-{uuid.uuid4().hex[:12]}",
        email=user_data.email,
        hashed_password=get_password_hash(user_data.password),
        full_name=user_data.full_name,
        is_active=True,
        is_superuser=user_data.is_superuser,
        email_verified=True,
        email_verified_at=datetime.now(timezone.utc),
    )

    db.add(new_user)
    db.commit()
    db.refresh(new_user)

    logger.info(
        f"User {new_user.email} created by admin {admin.email} "
        f"(superuser={new_user.is_superuser})"
    )
    audit_service.record(
        db,
        admin,
        action="Created user",
        # Minting an admin is a privilege grant, so it is a security event.
        action_type="security" if new_user.is_superuser else "create",
        resource_type="user",
        resource_id=new_user.id,
        resource_name=new_user.email,
        details=f"superuser={bool(new_user.is_superuser)}",
    )

    return UserResponse(
        id=new_user.id,
        email=new_user.email,
        full_name=new_user.full_name,
        is_active=new_user.is_active,
        is_superuser=new_user.is_superuser,
        created_at=new_user.created_at,
        updated_at=new_user.updated_at,
        email_verified=bool(new_user.email_verified),
    )


@router.post("/credits/grant", response_model=GrantCreditsResponse)
async def grant_credits(
    request: GrantCreditsRequest,
    db: Session = Depends(get_db),
    super_admin: User = Depends(require_super_admin),
):
    """
    Super admin endpoint to grant free credits to a user (Task #51).

    Only original system administrators (defined in SUPER_ADMIN_EMAILS env var)
    can grant free credits. This prevents abuse and ensures accountability.

    Use cases:
    - Reward beta testers or early adopters
    - Compensate users for service issues
    - Promotional campaigns
    - Customer support resolutions

    Args:
        request: Grant credits request (user_id, credits, reason)
        super_admin: Current super admin user (verified by require_super_admin dependency)

    Returns:
        Grant credits response with updated balance

    Raises:
        403: Not a super admin
        404: User not found
        400: Invalid credit amount
    """
    logger.info(
        f"Super admin {super_admin.email} granting {request.credits} credits "
        f"to user {request.user_id}. Reason: {request.reason}"
    )

    # Find the target user
    user = crud.get_user(db, request.user_id)
    if not user:
        logger.warning(f"Grant credits failed: User {request.user_id} not found")
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"User not found: {request.user_id}",
        )

    # Grant via the lot-aware service (a direct `credit_balance +=` would create
    # no lot and be silently overwritten by the next _sync — S-01.4b-ii review).
    old_balance = credit_service.pool_balance(db)
    credit_service.admin_adjust_credits(
        db,
        user.id,
        request.credits,
        description=request.reason or "Admin credit grant",
        admin_user_id=super_admin.id,
    )
    db.refresh(user)
    new_balance = credit_service.pool_balance(db)

    logger.info(
        f"Granted {request.credits} credits to {user.email} "
        f"(balance: {old_balance} → {new_balance}). "
        f"Granted by: {super_admin.email}"
    )

    return GrantCreditsResponse(
        user_email=user.email,
        credits_granted=request.credits,
        new_balance=new_balance,
        reason=request.reason,
        granted_by=super_admin.email,
    )
