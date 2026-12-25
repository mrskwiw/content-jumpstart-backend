"""Cookie-aware readers for login tokens (AUTH-COOKIES).

Login tokens move from the JSON body into ``cj_at`` / ``cj_rt`` cookies. These helpers
read the cookie when present and fall back to the body, so tests work before and after
the server stops returning tokens in the body. The body fallback is removed in Task 3.
"""

from typing import Protocol

import httpx

from backend.utils.auth_cookies import ACCESS_COOKIE, REFRESH_COOKIE


class _Poster(Protocol):
    """Minimal client surface needed by :func:`login_bearer` (TestClient/httpx)."""

    def post(self, url: str, **kwargs: object) -> httpx.Response: ...


def _token_from_login(response: httpx.Response, cookie: str, body_key: str) -> str:
    value = response.cookies.get(cookie)
    if value:
        return value
    return str(response.json()[body_key])


def access_token_from_login(response: httpx.Response) -> str:
    """Return the access token of a login/register/refresh response.

    Reads the ``cj_at`` cookie, else ``response.json()["access_token"]``.
    """
    return _token_from_login(response, ACCESS_COOKIE, "access_token")


def refresh_token_from_login(response: httpx.Response) -> str:
    """Return the refresh token of a login/register/refresh response.

    Reads the ``cj_rt`` cookie, else ``response.json()["refresh_token"]``.
    """
    return _token_from_login(response, REFRESH_COOKIE, "refresh_token")


def bearer(token: str) -> dict[str, str]:
    """Return an ``Authorization: Bearer`` header dict for ``token``."""
    return {"Authorization": f"Bearer {token}"}


def login_bearer(client: _Poster, email: str, password: str) -> dict[str, str]:
    """POST ``/api/auth/login`` and return a Bearer header for the access token."""
    resp = client.post("/api/auth/login", json={"email": email, "password": password})
    return bearer(access_token_from_login(resp))
