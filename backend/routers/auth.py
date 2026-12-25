"""
Authentication router - login, refresh token, user creation.
"""

import os
from collections.abc import Callable, Coroutine
from typing import Any, Optional

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Request,
    Response,
    status,
)
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from backend.schemas.auth import (
    ChangePasswordRequest,
    ForgotPasswordRequest,
    LoginRequest,
    LoginResponse,
    LogoutRequest,
    RefreshTokenRequest,
    ResendVerificationRequest,
    ResetPasswordRequest,
    UserCreate,
    UserResponse,
    VerifyEmailRequest,
)
from backend.services import crud
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth_dependency import get_current_user, get_request_token
from backend.models import User
from backend.services.session_revocation_service import (
    is_token_revoked,
    revoke_jti,
    revoke_user_sessions,
)
from backend.services.mfa_service import mfa_service
from backend.services.verification_gate import email_verification_enforced
from backend.utils.password_policy import password_policy
from backend.utils.auth import (
    create_access_token,
    create_email_verification_token,
    create_password_reset_token,
    create_refresh_token,
    decode_token,
    get_password_hash,
    password_fingerprint,
    verify_password,
    verify_token_type,
)
from backend.utils.http_rate_limiter import (
    get_login_email_ip_key,
    get_login_email_key,
    login_email_fingerprint,
    reserve_login_mfa_attempt,
    READ_LIMIT,
    strict_limiter,
    standard_limiter,
)
from backend.utils.auth_cookies import (
    ACCESS_COOKIE,
    REFRESH_COOKIE,
    clear_auth_cookies,
    clear_mfa_cookie,
    clear_session_cookies,
    set_session_cookies,
)
from backend.config import settings
from backend.utils.logger import logger

_NO_STORE = "no-store"


class _NoStoreRoute(APIRoute):
    """Route class that sends ``Cache-Control: no-store`` on every auth response.

    Covers both returned responses and ``HTTPException`` errors (AUTH-COOKIES §7.3), so
    no proxy or browser cache keeps a session-bearing or user-describing response.
    """

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        """Wrap the default handler to stamp ``Cache-Control: no-store``."""
        original = super().get_route_handler()

        async def handler(request: Request) -> Response:
            try:
                response = await original(request)
            except StarletteHTTPException as exc:
                exc.headers = {**(exc.headers or {}), "Cache-Control": _NO_STORE}
                raise
            response.headers["Cache-Control"] = _NO_STORE
            return response

        return handler


router = APIRouter(route_class=_NoStoreRoute)


def _user_response(user: User) -> UserResponse:
    """Build the public ``UserResponse`` for ``user``."""
    return UserResponse(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        is_active=user.is_active,
        is_superuser=user.is_superuser,
        created_at=user.created_at,
        updated_at=user.updated_at,
        must_change_password=bool(user.must_change_password),
        email_verified=bool(user.email_verified),
    )


def _start_session(response: Response, user: User) -> None:
    """Mint a token pair for ``user`` into the session cookies; drop any ``cj_mfa``.

    Clearing ``cj_mfa`` stops a stale MFA-setup cookie from shadowing the new session on
    ``/api/mfa`` (``get_mfa_setup_token`` prefers it over ``cj_at``).
    """
    token_data = {"sub": user.id, "pv": password_fingerprint(user.hashed_password)}
    set_session_cookies(
        response,
        access_token=create_access_token(data=token_data),
        refresh_token=create_refresh_token(data=token_data),
    )
    clear_mfa_cookie(response)


def _send_password_reset_email(recipient_name: str, recipient_email: str, reset_link: str) -> None:
    """Deliver a password-reset email as a background task.

    Runs off the request path so /forgot-password responds in constant time
    regardless of whether an account exists (avoids a timing side-channel) and
    isn't blocked by SMTP latency. Failures are logged, never surfaced — the
    caller has already returned a generic response.
    """
    try:
        from agent.email_system import EmailSystem

        EmailSystem().send_password_reset(
            client_name=recipient_name,
            client_email=recipient_email,
            reset_link=reset_link,
            expiry_minutes=settings.PASSWORD_RESET_TOKEN_EXPIRE_MINUTES,
        )
    except Exception:  # pragma: no cover - defensive; email is best-effort
        logger.exception("Failed to send password-reset email")


def _send_verification_email(recipient_name: str, recipient_email: str, verify_link: str) -> None:
    """Deliver an email-verification link as a background task (GAP-AUTH-02).

    Best-effort like the reset email — failures are logged, never surfaced, so the
    registration/resend response is unaffected by SMTP latency or errors.
    """
    try:
        from agent.email_system import EmailSystem

        EmailSystem().send_verification_email(
            client_name=recipient_name,
            client_email=recipient_email,
            verify_link=verify_link,
            expiry_minutes=settings.EMAIL_VERIFICATION_TOKEN_EXPIRE_MINUTES,
        )
    except Exception:  # pragma: no cover - defensive; email is best-effort
        logger.exception("Failed to send verification email")


def _verification_link(user_id: str) -> str:
    """Build the verification URL for a user (token embeds their id)."""
    token = create_email_verification_token({"sub": user_id})
    base = os.getenv("APP_BASE_URL", "https://content-jumpstart.com").rstrip("/")
    return f"{base}/verify-email?token={token}"


async def bind_login_email(request: Request) -> None:
    """
    Record the submitted login email's fingerprint for the login limits (Bug #301).

    FastAPI resolves dependencies before the slowapi wrapper evaluates the route's
    limits, so this stores ``request.state.login_email_fingerprint`` for
    ``get_login_email_ip_key`` / ``get_login_email_key`` to read. There is deliberately
    no account lookup: the keys depend only on what was submitted, so the limit answers
    identically for existing and unknown emails and cannot enumerate accounts.

    Args:
        request: The login request; its JSON body is already cached by Starlette.
    """
    try:
        payload = await request.json()
    except ValueError:
        # Not JSON: FastAPI rejects the body with a 422 before the route (and so its
        # slowapi wrapper) runs, so the attempt is NOT counted against any login limit.
        # Nothing is lost: a 422 never reaches the credential check.
        return
    try:
        login_data = LoginRequest.model_validate(payload)
    except ValidationError:
        # Invalid body: the same 422 before the route runs; not counted either.
        return
    request.state.login_email_fingerprint = login_email_fingerprint(str(login_data.email))


@router.post("/login", response_model=LoginResponse)
# TR-004 / Bug #301: keyed by the SUBMITTED email (never by whether an account exists,
# so the limit is no enumeration oracle): 10/hour per (email, IP), a looser 50/hour per
# email across all IPs (one attacker IP cannot lock the owner out), and 30/hour per
# client IP as a spray guard across emails. Same Limiter instance on purpose: slowapi
# only evaluates the outermost wrapper, which checks every limit registered for the route.
@strict_limiter.limit("10/hour", key_func=get_login_email_ip_key)
@strict_limiter.limit("50/hour", key_func=get_login_email_key)
@strict_limiter.limit("30/hour")
async def login(
    request: Request,
    response: Response,
    login_data: LoginRequest,
    db: Session = Depends(get_db),
    _email: None = Depends(bind_login_email),
):
    """
    Login with email and password.

    Sets the session cookies (``cj_at``, ``cj_rt``, ``cj_csrf``) and returns
    ``LoginResponse`` with no tokens in the body (AUTH-COOKIES).

    Rate limits: 10/hour per (submitted email, client IP), 50/hour per submitted email
    across all IPs, and 30/hour per client IP across all emails. Second-factor code
    attempts are capped separately at 10/hour per account across all IPs.
    """
    # Get user by email
    user = crud.get_user_by_email(db, login_data.email)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
        )

    # Verify password
    if not verify_password(login_data.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
        )

    # Check if user is active
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Inactive user",
        )

    # GAP-AUTH-02: block login until the email is verified. Enforced by default, but the
    # resolved gate stands down on an instance with no outbound email transport (it can't
    # demand a link it can't send) — see services/verification_gate.py.
    if email_verification_enforced() and not user.email_verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Please verify your email address before signing in.",
        )

    # BUGS #172: second factor for accounts that enrolled in MFA. Opt-in — an account
    # that never enrolled is unaffected (mfa_enabled defaults False), so no one can be
    # locked out by this. "MFA code required" is the signal the login form switches on
    # to render the code step; keep the string in sync with the frontend.
    if user.mfa_enabled:
        if not login_data.totp_code:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="MFA code required",
            )
        # Bug #301: code attempts are capped per ACCOUNT across IPs (the per-email login
        # cap is looser). Reserved atomically before verifying, so concurrent guesses
        # cannot slip past, and an exhausted budget refuses even a right code -
        # otherwise the guessing would simply carry on.
        retry_after = reserve_login_mfa_attempt(str(user.id))
        if retry_after is not None:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many MFA code attempts. Please try again later.",
                headers={"Retry-After": str(retry_after)},
            )
        if not mfa_service.verify_credential(user, login_data.totp_code):
            logger.warning(f"AUTH: invalid MFA code for {user.email}")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid MFA code",
            )
        # verify_credential consumes a backup code in-session; persist that before the
        # tokens are minted so a replayed code can't be spent twice.
        db.commit()

    # Tokens are bound to the current password version for session revocation.
    _start_session(response, user)
    return LoginResponse(user=_user_response(user))


@router.post("/change-password", status_code=status.HTTP_200_OK)
@standard_limiter.limit("20/hour")  # TR-004: limit self-service password churn
async def change_password(
    request: Request,
    response: Response,
    body: ChangePasswordRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Change the authenticated user's own password (self-service).

    Requires the current password for re-authentication, enforces the strong
    password policy, and rejects reusing the current password.

    Rate limit: 20/hour per IP+user.
    """
    # Re-authenticate with the current password.
    if not verify_password(body.current_password, current_user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Current password is incorrect",
        )

    # Reject a no-op change so "new password" is genuinely new.
    if verify_password(body.new_password, current_user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="New password must be different from the current password",
        )

    # Enforce the full strong-password policy (TR-013).
    is_valid, password_errors = password_policy.validate_password(body.new_password)
    if not is_valid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "error": "WEAK_PASSWORD",
                "message": "Password does not meet security requirements",
                "requirements": password_errors,
            },
        )

    from datetime import datetime, timezone

    current_user.hashed_password = get_password_hash(body.new_password)
    # Stamp the change so pre-change sessions (incl. legacy tokens without a "pv"
    # claim) are revoked in get_current_user / refresh.
    current_user.password_changed_at = datetime.now(timezone.utc)
    current_user.must_change_password = False  # S-01.4f: forced reset satisfied
    db.add(current_user)
    db.commit()

    from backend.utils.logger import logger

    logger.info(f"Password changed for user {current_user.email} (id={current_user.id})")
    # The pv change already kills every old token; clearing the cookies logs this
    # browser out cleanly instead of failing on its next request (AUTH-COOKIES §7.3).
    clear_auth_cookies(response)
    return {"status": "success", "message": "Password updated successfully"}


@router.post("/forgot-password", status_code=status.HTTP_200_OK)
@strict_limiter.limit("5/hour")  # TR-004: throttle reset-link requests / abuse
async def forgot_password(
    request: Request,
    body: ForgotPasswordRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    """
    Request a self-service password-reset link (GAP-AUTH-01).

    Always returns the same generic response so an attacker cannot use this
    endpoint to discover which emails have accounts (no user enumeration). When
    the email maps to an *active* account, a single-use reset link is emailed in
    the background; otherwise nothing is sent. The email send is a background
    task so response time is constant regardless of account existence.

    Rate limit: 5/hour per IP.
    """
    generic_response = {
        "status": "success",
        "message": ("If an account exists for that email, a password reset link has been sent."),
    }

    user = crud.get_user_by_email(db, body.email)
    if user and user.is_active:
        # Bind the token to the current password fingerprint so it is single-use:
        # completing the reset changes the hash, invalidating this (and any older) link.
        reset_token = create_password_reset_token(
            {"sub": user.id, "pv": password_fingerprint(user.hashed_password)}
        )
        base = os.getenv("APP_BASE_URL", "https://content-jumpstart.com").rstrip("/")
        reset_link = f"{base}/reset-password?token={reset_token}"
        background_tasks.add_task(
            _send_password_reset_email,
            user.full_name or user.email,
            user.email,
            reset_link,
        )
        logger.info(f"Password-reset link issued for user {user.email} (id={user.id})")
    else:
        # Log for monitoring, but reveal nothing to the caller.
        logger.info(f"Password-reset requested for unknown/inactive email: {body.email}")

    return generic_response


@router.post("/reset-password", status_code=status.HTTP_200_OK)
@standard_limiter.limit("20/hour")  # TR-004: limit brute force against the token
async def reset_password(
    request: Request,
    response: Response,
    body: ResetPasswordRequest,
    db: Session = Depends(get_db),
):
    """
    Complete a self-service password reset using an emailed token (GAP-AUTH-01).

    Validates the single-use "password_reset" token, enforces the strong
    password policy, sets the new password, and stamps ``password_changed_at``
    so all pre-reset sessions are revoked. The token's ``pv`` claim must still
    match the user's current password hash — this guarantees a link is usable
    exactly once and cannot be replayed after the password changes.

    Rate limit: 20/hour per IP.
    """
    invalid_link = HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Invalid or expired reset link. Please request a new one.",
    )

    payload = decode_token(body.token)
    if not payload or payload.get("type") != "password_reset":
        raise invalid_link

    user_id = payload.get("sub")
    user = crud.get_user(db, user_id) if user_id else None
    if not user or not user.is_active:
        raise invalid_link

    # Single-use / already-consumed guard: the token's password fingerprint must
    # still match the current hash. A None "pv" (malformed/legacy token) fails
    # this check too — fail closed.
    if payload.get("pv") != password_fingerprint(user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "This reset link has already been used or is no longer valid. "
                "Please request a new one."
            ),
        )

    # Reject a no-op so the "new" password is genuinely new.
    if verify_password(body.new_password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="New password must be different from your current password",
        )

    # Enforce the full strong-password policy (TR-013), mirroring change-password.
    is_valid, password_errors = password_policy.validate_password(body.new_password)
    if not is_valid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "error": "WEAK_PASSWORD",
                "message": "Password does not meet security requirements",
                "requirements": password_errors,
            },
        )

    from datetime import datetime, timezone

    user.hashed_password = get_password_hash(body.new_password)
    # Revoke pre-reset sessions (incl. legacy tokens without a "pv" claim).
    user.password_changed_at = datetime.now(timezone.utc)
    user.must_change_password = False  # S-01.4f: forced reset satisfied
    db.add(user)
    db.commit()

    logger.info(f"Password reset completed for user {user.email} (id={user.id})")
    clear_auth_cookies(response)  # any session in this browser predates the reset
    return {
        "status": "success",
        "message": "Password updated successfully. You can now sign in.",
    }


@router.post("/verify-email", status_code=status.HTTP_200_OK)
@standard_limiter.limit("20/hour")  # TR-004: throttle token guessing
async def verify_email(request: Request, body: VerifyEmailRequest, db: Session = Depends(get_db)):
    """Confirm a user's email address from a verification link (GAP-AUTH-02).

    The token (type ``email_verify``) carries the user id. Marks the account verified;
    idempotent — verifying an already-verified account succeeds without change.
    """
    payload = decode_token(body.token)
    if not payload or payload.get("type") != "email_verify":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired verification link",
        )
    user_id = payload.get("sub")
    user = crud.get_user(db, user_id) if user_id else None
    if not user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired verification link",
        )

    if not user.email_verified:
        from datetime import datetime, timezone

        user.email_verified = True
        user.email_verified_at = datetime.now(timezone.utc)
        db.add(user)
        db.commit()
        logger.info(f"Email verified for user {user.email} (id={user.id})")
    return {"status": "success", "message": "Email verified"}


@router.post("/resend-verification", status_code=status.HTTP_200_OK)
@strict_limiter.limit("5/hour")  # TR-004: throttle verification-email sends / abuse
async def resend_verification(
    request: Request,
    body: ResendVerificationRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    """Re-send an email-verification link (GAP-AUTH-02).

    Returns the same generic response regardless of whether the email maps to an
    account (no user enumeration). Sends only when the account exists and is not
    already verified.
    """
    generic_response = {
        "status": "success",
        "message": "If an account exists for that email and needs verification, a link has been sent.",
    }
    user = crud.get_user_by_email(db, body.email)
    if user and not user.email_verified:
        background_tasks.add_task(
            _send_verification_email,
            user.full_name or user.email,
            user.email,
            _verification_link(user.id),
        )
        logger.info(f"Verification link re-sent for user {user.email} (id={user.id})")
    else:
        logger.info(f"Resend-verification requested for unknown/verified email: {body.email}")
    return generic_response


def _user_for_refresh(db: Session, token: Optional[str]) -> User:
    """Validate a refresh token and return its user; raise 401 with today's details."""
    if not token or not verify_token_type(token, "refresh"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid refresh token",
        )

    payload = decode_token(token)
    if not payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid refresh token",
        )

    user_id = payload.get("sub")
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token payload",
        )

    # Verify user exists and is active
    user = crud.get_user(db, user_id)
    if not user or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or inactive",
        )

    # Reject a refresh token issued before the current password (session revocation):
    #  - "pv" present → must match current hash; legacy (no "pv") → rejected once the
    #    password has ever changed.
    token_pv = payload.get("pv")
    if token_pv is not None:
        if token_pv != password_fingerprint(user.hashed_password):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session expired. Please sign in again.",
            )
    elif user.password_changed_at is not None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expired. Please sign in again.",
        )

    # Explicit revocation (GAP-AUTH-03): a blacklisted refresh jti or a per-user
    # cutoff must block the refresh, else a revoked session could mint fresh tokens.
    if is_token_revoked(db, payload):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session revoked. Please sign in again.",
        )
    return user


@router.post(
    "/refresh",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    responses={401: {"description": "Missing or invalid refresh token; cookies cleared"}},
)
@standard_limiter.limit("100/hour")  # TR-004: Normal operation, moderate limit
async def refresh_token(
    request: Request,
    refresh_data: Optional[RefreshTokenRequest] = None,
    db: Session = Depends(get_db),
) -> Response:
    """
    Rotate the session: new access and refresh tokens into the cookies, 204 no body.

    The refresh token comes from the ``cj_rt`` cookie, else from a body
    ``refresh_token`` (the one-time upgrade of a legacy stored token). The old refresh
    token is not revoked, as before. Any failure is 401 with the same details as
    before, and clears the session cookies.

    Rate limit: 100/hour per IP+user (normal operation)
    """
    token = request.cookies.get(REFRESH_COOKIE) or (
        refresh_data.refresh_token if refresh_data else None
    )
    try:
        user = _user_for_refresh(db, token)
    except HTTPException as exc:
        failed = JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail},
            headers=exc.headers,
        )
        clear_session_cookies(failed)
        return failed

    # Create new tokens (re-bind to current password version)
    token_data = {"sub": user.id, "pv": password_fingerprint(user.hashed_password)}
    rotated = Response(status_code=status.HTTP_204_NO_CONTENT)
    set_session_cookies(
        rotated,
        access_token=create_access_token(data=token_data),
        refresh_token=create_refresh_token(data=token_data),
    )
    return rotated


def _revoke_token_string(
    db: Session, token: str, *, user_id: str, reason: str, commit: bool = True
) -> bool:
    """Blacklist a single token by its jti; return whether a jti was actually revoked.

    Returns False when the token won't decode or carries no jti (a legacy token minted
    before GAP-AUTH-03). The caller uses that signal to fail closed — a token we can't
    target precisely must be killed by a session-wide cutoff instead, never left alive.
    ``commit`` is threaded through so the caller can batch several revokes into one
    atomic transaction.
    """
    from datetime import datetime, timezone

    payload = decode_token(token)
    if not payload:
        return False
    jti = payload.get("jti")
    if not jti:
        return False
    exp = payload.get("exp")
    expires_at = (
        datetime.fromtimestamp(exp, tz=timezone.utc) if isinstance(exp, (int, float)) else None
    )
    revoke_jti(
        db,
        jti,
        user_id=user_id,
        token_type=payload.get("type"),
        expires_at=expires_at,
        reason=reason,
        commit=commit,
    )
    return True


async def _bearer_logout_session(
    request: Request, db: Session = Depends(get_db)
) -> Optional[tuple[User, str]]:
    """Resolve a Bearer caller of ``/logout`` (``None`` for a cookie caller).

    Bearer callers stay authenticated as before (401 on a bad token). Resolving here, as
    a dependency, keeps their rate-limit key per user (``request.state.user``).
    """
    if "authorization" not in request.headers:
        return None
    token = await get_request_token(request)
    if getattr(request.state, "auth_source", None) != "header":
        # An Authorization header that isn't a usable Bearer: reject as before rather
        # than silently falling back to the cookie.
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )
    user = await get_current_user(request, token, db)
    return user, token


def _cookie_token_payload(token: Optional[str], token_type: str) -> Optional[dict[str, Any]]:
    """Decode a cookie token; ``None`` unless it verifies and has ``type`` and ``sub``."""
    payload = decode_token(token) if token else None
    if not payload or payload.get("type") != token_type or not payload.get("sub"):
        return None
    return payload


def _cookie_logout(request: Request, db: Session) -> JSONResponse:
    """Cookie logout: revoke what we can, always clear all four cookies and return 200.

    Needs no valid access token — after its 8 hours ``cj_at`` has expired and the browser
    no longer sends it, yet the long-lived ``cj_rt`` must still die (AUTH-COOKIES §7.3).
    Revokes the ``cj_at`` jti if valid, and the ``cj_rt`` jti if valid and for the same
    user as a valid ``cj_at`` (any user when there is none). A valid but jti-less legacy
    ``cj_at`` can't be revoked, but it still names the owner.
    """
    access_token = request.cookies.get(ACCESS_COOKIE)
    refresh_token = request.cookies.get(REFRESH_COOKIE)
    try:
        access = _cookie_token_payload(access_token, "access")
        refresh = _cookie_token_payload(refresh_token, "refresh")
        owner = str(access["sub"]) if access else None
        if access and access_token:
            _revoke_token_string(
                db, access_token, user_id=owner or "", reason="logout", commit=False
            )
        if refresh and refresh_token and (owner is None or refresh["sub"] == owner):
            _revoke_token_string(
                db,
                refresh_token,
                user_id=str(refresh["sub"]),
                reason="logout",
                commit=False,
            )
        db.commit()
    except Exception:  # spec §7.3: cookie logout swallows every token error
        db.rollback()
        logger.warning("Cookie logout: token revocation failed; clearing cookies", exc_info=True)
    done = JSONResponse({"status": "success", "message": "Logged out"})
    clear_auth_cookies(done)
    return done


@router.post("/logout", status_code=status.HTTP_200_OK)
@standard_limiter.limit("60/hour")
async def logout(
    request: Request,
    body: Optional[LogoutRequest] = None,
    db: Session = Depends(get_db),
    bearer: Optional[tuple[User, str]] = Depends(_bearer_logout_session),
) -> Any:
    """Precise single-device logout (GAP-AUTH-03) — revokes exactly this session.

    **Cookie callers** (no ``Authorization`` header): revoke the ``cj_at`` jti if valid
    and the ``cj_rt`` jti if valid and for the same user, swallow every token error,
    clear all four cookies and return 200.

    **Bearer callers** keep the contract below. This endpoint is **precise-only and never
    performs an account-wide cutoff**, so an access bearer alone can't wipe every session
    here — that capability lives solely in the explicit ``/logout-all``. It revokes the
    caller's current access token AND the supplied ``refresh_token`` by jti, ending just
    this device while other devices keep working. Both are required:

    * ``refresh_token`` must be supplied and belong to the caller (else 400) — otherwise
      the long-lived refresh credential would outlive logout.
    * The access token must carry a jti (else **409** → use ``/logout-all``). A legacy
      token minted before this feature can't be targeted individually; ending it is the
      explicit account-wide operation, not an implicit escalation here.

    Both revokes commit in one transaction (all-or-nothing).
    """
    if bearer is None:
        return _cookie_logout(request, db)
    current_user, access_token = bearer
    access_payload = decode_token(access_token)  # already validated by get_current_user
    access_jti = access_payload.get("jti") if access_payload else None
    refresh_token = body.refresh_token if body else None

    if not access_jti:
        # Legacy session with no jti → can't be logged out individually. Account-wide
        # revocation must be the explicit choice, never an implicit escalation here.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This session predates individual logout; use /logout-all to end all sessions",
        )
    if not refresh_token:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="refresh_token is required to log out this session; use /logout-all "
            "to end all sessions",
        )
    # The supplied token must be an actual REFRESH token (type=="refresh") that is
    # targetable (has a jti) and belongs to this caller. The type check is essential:
    # an access token is also a JWT with jti+sub, so without it a caller could pass the
    # access token as the refresh_token, revoke it twice, and leave the real refresh
    # credential alive — a logout bypass. This also blocks revoking an arbitrary or
    # someone else's token.
    refresh_payload = decode_token(refresh_token)
    if (
        not refresh_payload
        or refresh_payload.get("type") != "refresh"
        or not refresh_payload.get("jti")
        or refresh_payload.get("sub") != current_user.id
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid refresh_token for this session",
        )

    try:
        _revoke_token_string(
            db, access_token, user_id=current_user.id, reason="logout", commit=False
        )
        _revoke_token_string(
            db, refresh_token, user_id=current_user.id, reason="logout", commit=False
        )
        db.commit()  # atomic: both revokes land together or not at all
    except Exception:
        db.rollback()
        raise
    logger.info("User logged out (single device) id=%s", current_user.id)
    return {"status": "success", "message": "Logged out"}


@router.post("/logout-all", status_code=status.HTTP_200_OK)
@standard_limiter.limit("20/hour")
async def logout_all(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Revoke ALL of the caller's active sessions (every device), independent of any
    password change — a per-user cutoff over token issue time (GAP-AUTH-03)."""
    revoke_user_sessions(db, current_user.id, reason="logout_all")
    logger.info(f"User revoked all own sessions id={current_user.id}")
    clear_auth_cookies(response)
    return {"status": "success", "message": "All sessions revoked"}


@router.get("/me", response_model=UserResponse)
@standard_limiter.limit(READ_LIMIT)  # cheap read: the frontend calls it on every load
async def read_me(
    request: Request,
    current_user: User = Depends(get_current_user),
) -> UserResponse:
    """Return the signed-in user (cookie or Bearer); 401 when not signed in.

    The browser can no longer see its token, so the frontend asks here on load whether
    it has a session (AUTH-COOKIES §7.3).
    """
    return _user_response(current_user)


@router.post("/register", response_model=LoginResponse, status_code=status.HTTP_201_CREATED)
@strict_limiter.limit("3/hour")  # TR-023: Prevent spam account creation
async def register_user(
    request: Request,
    response: Response,
    user_data: UserCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    """
    Register a new user and return ``LoginResponse`` (no tokens in the body).

    Session cookies are set only when the new account is active: an inactive one
    (TR-023) would get a session every request rejects.

    SECURITY (TR-023): Admin-only registration recommended for internal tools.
    To enable admin-only mode, uncomment the admin authentication check below.

    Current mode: Self-registration with strict rate limiting (3/hour per IP)

    Protection layers:
    - Rate limiting: 3/hour per IP address
    - Email validation: Pydantic EmailStr
    - Password strength: Min 8 chars, uppercase, lowercase, digit
    - Mass assignment protection: extra='forbid' in schema
    - Duplicate prevention: Email uniqueness check
    - New users inactive by default: Requires admin activation
    """

    # A workspace wiped for a client exit stays closed (workspace_wipe).
    from backend.services.workspace_wipe import is_workspace_locked

    if is_workspace_locked(db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This workspace has been closed and no longer accepts sign-ups.",
        )

    # TR-013: Enforce strong password policy
    is_valid, password_errors = password_policy.validate_password(user_data.password)
    if not is_valid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "error": "WEAK_PASSWORD",
                "message": "Password does not meet security requirements",
                "requirements": password_errors,
            },
        )
    # ============================================================
    # TR-023: OPTIONAL ADMIN-ONLY REGISTRATION
    # ============================================================
    # Uncomment this block to require admin authentication:
    #
    # from backend.middleware.auth_dependency import get_current_user
    # from backend.models import User as AuthUser
    # current_admin: AuthUser = Depends(get_current_user)
    #
    # if not current_admin.is_superuser:
    #     from backend.utils.logger import logger
    #     logger.warning(
    #         f"Registration denied: Non-admin {current_admin.email} "
    #         f"attempted to create user {user_data.email}"
    #     )
    #     raise HTTPException(
    #         status_code=status.HTTP_403_FORBIDDEN,
    #         detail="Admin privileges required to create new users"
    #     )
    # ============================================================

    from backend.utils.logger import logger

    # Log registration attempt
    logger.info(
        f"Registration attempt for email: {user_data.email} "
        f"from IP: {request.client.host if request.client else 'unknown'}"
    )

    # Check if user already exists
    existing_user = crud.get_user_by_email(db, user_data.email)
    if existing_user:
        logger.warning(f"Registration rejected: Email already registered: {user_data.email}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email already registered",
        )

    # Hash password
    hashed_password = get_password_hash(user_data.password)

    # TR-023: In production, users start INACTIVE (requires admin activation).
    # In DEBUG_MODE, activate immediately and grant extra credits for testing.
    starting_credits = settings.DEBUG_CREDITS if settings.DEBUG_MODE else settings.STARTING_CREDITS
    user = crud.create_user(
        db,
        email=user_data.email,
        hashed_password=hashed_password,
        full_name=user_data.full_name,
        is_active=settings.DEBUG_MODE,  # Active immediately in debug, inactive in prod
        credit_balance=starting_credits,
    )

    logger.info(
        f"User created successfully: {user.email} (id={user.id}, is_active=False). "
        f"Admin activation required."
    )

    # COLLAB-01: new users start solo (team-less) so they remain invitable into another
    # team; their resources use the per-user path until they create or join a team.

    # GAP-AUTH-02: email an address-verification link (best-effort, off the request path).
    background_tasks.add_task(
        _send_verification_email,
        user.full_name or user.email,
        user.email,
        _verification_link(user.id),
    )

    # TR-023: only an active account gets a session (DEBUG_MODE activates immediately).
    if user.is_active:
        _start_session(response, user)
    return LoginResponse(user=_user_response(user))
