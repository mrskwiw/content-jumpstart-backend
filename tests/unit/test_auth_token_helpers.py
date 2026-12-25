"""Tests for the cookie login-token helpers (AUTH-COOKIES Tasks 2-3)."""

import httpx
import pytest

from tests.helpers.auth_tokens import (
    access_token_from_login,
    bearer,
    login_bearer,
    refresh_token_from_login,
)


def _response(body: dict, cookies: dict[str, str] | None = None) -> httpx.Response:
    headers = [("set-cookie", f"{name}={value}; Path=/") for name, value in (cookies or {}).items()]
    return httpx.Response(
        200,
        json=body,
        headers=headers,
        request=httpx.Request("POST", "https://testserver/api/auth/login"),
    )


def test_access_token_prefers_cookie() -> None:
    resp = _response({"access_token": "body-at"}, {"cj_at": "cookie-at"})
    assert access_token_from_login(resp) == "cookie-at"


def test_access_token_ignores_body() -> None:
    # Task 3: no body fallback — tokens only ever come from the cookies now.
    with pytest.raises(KeyError):
        access_token_from_login(_response({"access_token": "body-at"}))


def test_refresh_token_prefers_cookie() -> None:
    resp = _response({"refresh_token": "body-rt"}, {"cj_rt": "cookie-rt"})
    assert refresh_token_from_login(resp) == "cookie-rt"


def test_refresh_token_ignores_body() -> None:
    with pytest.raises(KeyError):
        refresh_token_from_login(_response({"refresh_token": "body-rt"}))


def test_missing_token_raises() -> None:
    with pytest.raises(KeyError):
        access_token_from_login(_response({}))


def test_bearer_header_exact() -> None:
    assert bearer("abc") == {"Authorization": "Bearer abc"}


def test_login_bearer_posts_login_and_returns_header() -> None:
    seen: dict[str, object] = {}

    class FakeClient:
        def post(self, url: str, **kwargs: object) -> httpx.Response:
            seen["url"] = url
            seen["kwargs"] = kwargs
            return _response({}, {"cj_at": "tok"})

    headers = login_bearer(FakeClient(), "a@b.com", "pw")  # type: ignore[arg-type]
    assert headers == {"Authorization": "Bearer tok"}
    assert seen["url"] == "/api/auth/login"
