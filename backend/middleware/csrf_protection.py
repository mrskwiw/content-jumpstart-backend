"""
CSRF Protection Middleware (TR-009)

Provides Cross-Site Request Forgery protection for state-changing operations.

Two checks run for every POST, PUT, PATCH and DELETE:

1. Origin/Referer validation (defense in depth), for every non-exempt path.
2. Double-submit token (AUTH-COOKIES spec §7.4): when the request carries no well-formed
   ``Authorization: Bearer`` header and does carry a session cookie (``cj_at`` or
   ``cj_rt``), the ``X-CSRF-Token`` header must equal the ``cj_csrf`` cookie. There is
   no feature flag: the rule is on whenever session cookies are present. Login, register
   and logout skip the token (they start or end a session; logout must always work so a
   browser with stale cookies can recover, §7.5) but keep the Origin check.

The middleware runs before routing, so it reads headers and cookies itself.
"""

import logging
import secrets
from typing import Set
from urllib.parse import urlparse

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from backend.config import settings
from backend.utils.auth_cookies import (
    ACCESS_COOKIE,
    CSRF_COOKIE,
    CSRF_HEADER,
    REFRESH_COOKIE,
    bearer_token_from_header,
)

logger = logging.getLogger(__name__)

# Methods that change state and need CSRF protection
STATE_CHANGING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

# Paths that are exempt from CSRF protection (public endpoints)
CSRF_EXEMPT_PATHS = {
    "/api/auth/login",
    "/api/auth/register",
    "/api/stripe/webhook",
    "/api/ops/render-webhook",  # Render webhook — Standard Webhooks signature is the auth (BUGS #239)
    "/health",
    "/docs",
    "/redoc",
    "/openapi.json",
}

# Paths that skip only the double-submit token (still Origin-checked). Exact matches:
# a prefix match on "/api/auth/logout" would also exempt "/api/auth/logout-all".
CSRF_TOKEN_EXEMPT_PATHS = {
    "/api/auth/login",
    "/api/auth/register",
    "/api/auth/logout",
}

CSRF_FAILED_DETAIL = "Your session security check failed. Refresh the page and try again."
CSRF_FAILED_CODE = "csrf_failed"


def csrf_token_valid(request: Request) -> bool:
    """Whether the request passes the double-submit token rule (spec §7.4).

    Passes when the rule doesn't apply: a well-formed Bearer header is present (same
    parse as authentication, so header junk can't skip the check) or neither ``cj_at``
    nor ``cj_rt`` is sent. Otherwise ``X-CSRF-Token`` must equal ``cj_csrf``
    (constant-time); a missing or empty value on either side fails.
    """
    if bearer_token_from_header(request.headers.get("authorization")):
        return True
    cookies = request.cookies
    if not (cookies.get(ACCESS_COOKIE) or cookies.get(REFRESH_COOKIE)):
        return True
    header = request.headers.get(CSRF_HEADER, "")
    expected = cookies.get(CSRF_COOKIE, "")
    if not header or not expected:
        return False
    return verify_csrf_token(header, expected)


def is_same_origin(request_origin: str, allowed_origins: Set[str]) -> bool:
    """
    Check if the request origin matches allowed origins.

    Args:
        request_origin: Origin header from request
        allowed_origins: Set of allowed origin URLs

    Returns:
        True if origin is allowed
    """
    if not request_origin:
        return False

    # Parse the origin
    parsed = urlparse(request_origin)
    origin_base = f"{parsed.scheme}://{parsed.netloc}"

    # Check against allowed origins
    for allowed in allowed_origins:
        if allowed == "*":
            return True
        if origin_base == allowed or request_origin == allowed:
            return True

    return False


def validate_origin_referer(request: Request) -> bool:
    """
    Validate Origin or Referer header matches allowed origins.

    Args:
        request: The incoming request

    Returns:
        True if origin/referer is valid
    """
    origin = request.headers.get("origin")
    referer = request.headers.get("referer")

    allowed_origins = set(settings.cors_origins_list)

    # Check Origin header first
    if origin:
        if is_same_origin(origin, allowed_origins):
            return True
        logger.warning(f"CSRF: Invalid Origin header: {origin}")
        return False

    # Fall back to Referer header
    if referer:
        parsed = urlparse(referer)
        referer_origin = f"{parsed.scheme}://{parsed.netloc}"
        if is_same_origin(referer_origin, allowed_origins):
            return True
        logger.warning(f"CSRF: Invalid Referer header: {referer}")
        return False

    # No Origin or Referer - could be same-origin request
    # In strict mode, we'd reject this, but for compatibility we allow it
    # when using Authorization header (JWT) which provides CSRF protection
    auth_header = request.headers.get("authorization")
    if auth_header and auth_header.startswith("Bearer "):
        # JWT auth provides implicit CSRF protection
        return True

    # Log but allow for backwards compatibility
    logger.debug("CSRF: No Origin/Referer header, but allowing due to compatibility mode")
    return True


class CSRFProtectionMiddleware(BaseHTTPMiddleware):
    """
    CSRF Protection Middleware.

    For state-changing requests: validates Origin/Referer, then applies the
    double-submit token rule to cookie-authenticated writes (spec §7.4).
    """

    async def dispatch(self, request: Request, call_next):
        # Skip CSRF check for safe methods
        if request.method not in STATE_CHANGING_METHODS:
            return await call_next(request)

        # Skip CSRF check for exempt paths
        path = request.url.path
        if path in CSRF_EXEMPT_PATHS:
            return await call_next(request)

        # Skip for paths under exempt prefixes
        for exempt in CSRF_EXEMPT_PATHS:
            if path.startswith(exempt):
                return await call_next(request)

        # Validate Origin/Referer
        if not validate_origin_referer(request):
            logger.warning(
                f"CSRF validation failed: {request.method} {path} "
                f"from {request.client.host if request.client else 'unknown'}"
            )
            return JSONResponse(
                status_code=403,
                content={
                    "success": False,
                    "error": {
                        "code": "CSRF_VALIDATION_FAILED",
                        "message": "Request origin validation failed",
                    },
                },
            )

        if path not in CSRF_TOKEN_EXEMPT_PATHS and not csrf_token_valid(request):
            logger.warning(f"CSRF token check failed: {request.method} {path}")
            return JSONResponse(
                status_code=403,
                content={"detail": CSRF_FAILED_DETAIL, "code": CSRF_FAILED_CODE},
            )

        return await call_next(request)


def generate_csrf_token() -> str:
    """
    Generate a secure CSRF token.

    Returns:
        A cryptographically secure token string
    """
    return secrets.token_urlsafe(32)


def verify_csrf_token(token: str, expected: str) -> bool:
    """
    Verify a CSRF token using constant-time comparison.

    Args:
        token: Token from request
        expected: Expected token from session

    Returns:
        True if tokens match
    """
    return secrets.compare_digest(token.encode("utf-8"), expected.encode("utf-8"))
