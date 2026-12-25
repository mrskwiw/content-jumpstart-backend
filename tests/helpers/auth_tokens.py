"""Readers for login tokens (AUTH-COOKIES).

Login, register and refresh return their tokens only in the ``cj_at`` / ``cj_rt``
cookies, never in the JSON body. These helpers read them from a response's cookies
(raising ``KeyError`` when absent) so tests can still call the API with a Bearer header.
"""

from typing import Protocol

import httpx

from backend.utils.auth_cookies import ACCESS_COOKIE, REFRESH_COOKIE


class _Poster(Protocol):
    """Minimal client surface needed by :func:`login_bearer` (TestClient/httpx)."""

    def post(self, url: str, **kwargs: object) -> httpx.Response: ...


def _token_from_login(response: httpx.Response, cookie: str) -> str:
    value = response.cookies.get(cookie)
    if not value:
        raise KeyError(f"response set no {cookie} cookie (status {response.status_code})")
    return value


def access_token_from_login(response: httpx.Response) -> str:
    """Return the access token of a login/register/refresh response.

    Reads the ``cj_at`` cookie; raises ``KeyError`` when the response set none.
    """
    return _token_from_login(response, ACCESS_COOKIE)


def refresh_token_from_login(response: httpx.Response) -> str:
    """Return the refresh token of a login/register/refresh response.

    Reads the ``cj_rt`` cookie; raises ``KeyError`` when the response set none.
    """
    return _token_from_login(response, REFRESH_COOKIE)


def bearer(token: str) -> dict[str, str]:
    """Return an ``Authorization: Bearer`` header dict for ``token``."""
    return {"Authorization": f"Bearer {token}"}


def login_bearer(client: _Poster, email: str, password: str) -> dict[str, str]:
    """POST ``/api/auth/login`` and return a Bearer header for the access token."""
    resp = client.post("/api/auth/login", json={"email": email, "password": password})
    return bearer(access_token_from_login(resp))
