"""Session cookie helpers (AUTH-COOKIES, spec §7.1).

Browser sessions live in cookies instead of ``localStorage``:

* ``cj_at``   — access JWT, HttpOnly, ``Path=/``
* ``cj_rt``   — refresh JWT, HttpOnly, ``Path=/api/auth``
* ``cj_csrf`` — random CSRF token, readable by JS, ``Path=/``
* ``cj_mfa``  — MFA setup token, HttpOnly, ``Path=/api/mfa``

All are ``Secure`` (unless ``COOKIE_SECURE=false`` off Render), ``SameSite=Lax`` and
host-only (no ``Domain``).
"""

import logging
import os
import secrets

from starlette.responses import Response

from backend.config import settings

logger = logging.getLogger(__name__)

ACCESS_COOKIE = "cj_at"
REFRESH_COOKIE = "cj_rt"
CSRF_COOKIE = "cj_csrf"
MFA_COOKIE = "cj_mfa"
CSRF_HEADER = "X-CSRF-Token"

_ACCESS_PATH = "/"
_REFRESH_PATH = "/api/auth"
_CSRF_PATH = "/"
_MFA_PATH = "/api/mfa"
_MFA_MAX_AGE = 900
_SAMESITE = "lax"


def cookie_secure() -> bool:
    """Whether auth cookies carry ``Secure``.

    ``COOKIE_SECURE=false`` is honoured only off Render: when the ``RENDER`` env var
    is set the flag is forced on and an ERROR is logged.
    """
    if settings.COOKIE_SECURE:
        return True
    if os.getenv("RENDER"):
        logger.error("COOKIE_SECURE=false is refused on Render; forcing Secure cookies")
        return True
    return False


def set_session_cookies(response: Response, *, access_token: str, refresh_token: str) -> str:
    """Set ``cj_at``, ``cj_rt`` and a fresh ``cj_csrf``; return the CSRF value."""
    secure = cookie_secure()
    refresh_max_age = settings.REFRESH_TOKEN_EXPIRE_DAYS * 86400
    csrf = secrets.token_urlsafe(32)
    response.set_cookie(
        ACCESS_COOKIE,
        access_token,
        max_age=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        path=_ACCESS_PATH,
        secure=secure,
        httponly=True,
        samesite=_SAMESITE,
    )
    response.set_cookie(
        REFRESH_COOKIE,
        refresh_token,
        max_age=refresh_max_age,
        path=_REFRESH_PATH,
        secure=secure,
        httponly=True,
        samesite=_SAMESITE,
    )
    response.set_cookie(
        CSRF_COOKIE,
        csrf,
        max_age=refresh_max_age,
        path=_CSRF_PATH,
        secure=secure,
        httponly=False,
        samesite=_SAMESITE,
    )
    return csrf


def set_mfa_cookie(response: Response, token: str) -> None:
    """Set the short-lived ``cj_mfa`` cookie carrying the MFA setup token."""
    response.set_cookie(
        MFA_COOKIE,
        token,
        max_age=_MFA_MAX_AGE,
        path=_MFA_PATH,
        secure=cookie_secure(),
        httponly=True,
        samesite=_SAMESITE,
    )


def clear_auth_cookies(response: Response) -> None:
    """Expire all four auth cookies, each with the path it was set with."""
    secure = cookie_secure()
    for name, path, httponly in (
        (ACCESS_COOKIE, _ACCESS_PATH, True),
        (REFRESH_COOKIE, _REFRESH_PATH, True),
        (CSRF_COOKIE, _CSRF_PATH, False),
        (MFA_COOKIE, _MFA_PATH, True),
    ):
        response.delete_cookie(
            name, path=path, secure=secure, httponly=httponly, samesite=_SAMESITE
        )
