"""AUTH-COOKIES Task 1 — cookie helpers and the cookie-or-bearer token source."""

import logging
from typing import Dict, List

import pytest
from fastapi import Depends, FastAPI, Request, Response
from fastapi.testclient import TestClient

from backend.config import settings
from backend.database import get_db
from backend.middleware.auth_dependency import (
    get_current_user,
    get_current_user_for_mfa_setup,
)
from backend.models.user import User
from backend.services.session_revocation_service import revoke_jti
from backend.utils.auth import (
    create_access_token,
    create_mfa_setup_token,
    decode_token,
    get_password_hash,
    password_fingerprint,
)
from backend.utils.auth_cookies import (
    ACCESS_COOKIE,
    CSRF_COOKIE,
    CSRF_HEADER,
    MFA_COOKIE,
    REFRESH_COOKIE,
    clear_auth_cookies,
    clear_mfa_cookie,
    clear_session_cookies,
    cookie_secure,
    set_mfa_cookie,
    set_session_cookies,
)

NO_AUTH_DETAIL = "Not authenticated"


def _parse(response: Response) -> Dict[str, Dict[str, str]]:
    """Parse set-cookie headers into {name: {attr_lower: value}}."""
    out: Dict[str, Dict[str, str]] = {}
    raw: List[bytes] = [v for k, v in response.raw_headers if k.lower() == b"set-cookie"]
    for header in raw:
        parts = [p.strip() for p in header.decode().split(";")]
        name, _, value = parts[0].partition("=")
        attrs: Dict[str, str] = {"__value__": value}
        for p in parts[1:]:
            k, _, v = p.partition("=")
            attrs[k.lower()] = v
        out[name] = attrs
    return out


def test_constants() -> None:
    assert (ACCESS_COOKIE, REFRESH_COOKIE, CSRF_COOKIE, MFA_COOKIE) == (
        "cj_at",
        "cj_rt",
        "cj_csrf",
        "cj_mfa",
    )
    assert CSRF_HEADER == "X-CSRF-Token"


def test_set_session_cookies_attributes() -> None:
    resp = Response()
    csrf = set_session_cookies(resp, access_token="a.b.c", refresh_token="d.e.f")
    cookies = _parse(resp)
    assert set(cookies) == {"cj_at", "cj_rt", "cj_csrf"}

    at = cookies["cj_at"]
    assert at["__value__"] == "a.b.c"
    assert {"httponly", "secure"} <= set(at)
    assert at["path"] == "/"
    assert at["samesite"].lower() == "lax"
    assert at["max-age"] == str(settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60)

    rt = cookies["cj_rt"]
    assert {"httponly", "secure"} <= set(rt)
    assert rt["path"] == "/api/auth"
    assert rt["samesite"].lower() == "lax"
    assert rt["max-age"] == str(settings.REFRESH_TOKEN_EXPIRE_DAYS * 86400)

    cs = cookies["cj_csrf"]
    assert "httponly" not in cs
    assert "secure" in cs
    assert cs["path"] == "/"
    assert cs["samesite"].lower() == "lax"
    assert cs["max-age"] == str(settings.REFRESH_TOKEN_EXPIRE_DAYS * 86400)

    assert all("domain" not in c for c in cookies.values())
    assert cs["__value__"] == csrf
    assert len(csrf) >= 43


def test_csrf_value_is_fresh_each_call() -> None:
    a = set_session_cookies(Response(), access_token="x", refresh_token="y")
    b = set_session_cookies(Response(), access_token="x", refresh_token="y")
    assert a != b


def test_set_mfa_cookie_attributes() -> None:
    resp = Response()
    set_mfa_cookie(resp, "m.f.a")
    c = _parse(resp)["cj_mfa"]
    assert c["__value__"] == "m.f.a"
    assert {"httponly", "secure"} <= set(c)
    assert c["path"] == "/api/mfa"
    assert c["samesite"].lower() == "lax"
    assert c["max-age"] == "900"
    assert "domain" not in c


def test_clear_auth_cookies_all_four() -> None:
    resp = Response()
    clear_auth_cookies(resp)
    cookies = _parse(resp)
    assert set(cookies) == {"cj_at", "cj_rt", "cj_csrf", "cj_mfa"}
    assert all(c["max-age"] == "0" for c in cookies.values())
    assert cookies["cj_at"]["path"] == "/"
    assert cookies["cj_rt"]["path"] == "/api/auth"
    assert cookies["cj_csrf"]["path"] == "/"
    assert cookies["cj_mfa"]["path"] == "/api/mfa"


def test_clear_mfa_cookie_only_mfa() -> None:
    resp = Response()
    clear_mfa_cookie(resp)
    cookies = _parse(resp)
    assert set(cookies) == {"cj_mfa"}
    assert cookies["cj_mfa"]["max-age"] == "0"
    assert cookies["cj_mfa"]["path"] == "/api/mfa"
    assert {"httponly", "secure"} <= set(cookies["cj_mfa"])


def test_cookie_secure_cannot_be_disabled_on_render(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(settings, "COOKIE_SECURE", False)
    monkeypatch.delenv("RENDER", raising=False)
    assert cookie_secure() is False

    monkeypatch.setenv("RENDER", "true")
    with caplog.at_level(logging.ERROR):
        assert cookie_secure() is True
    assert any(r.levelno == logging.ERROR for r in caplog.records)

    resp = Response()
    set_session_cookies(resp, access_token="a", refresh_token="b")
    assert "secure" in _parse(resp)["cj_at"]


def test_cookie_secure_default_true(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "COOKIE_SECURE", True)
    monkeypatch.delenv("RENDER", raising=False)
    assert cookie_secure() is True


# ---------------------------------------------------------------- token source


def _mk_user(db, uid: str, email: str) -> User:
    user = User(
        id=uid,
        email=email,
        hashed_password=get_password_hash("pw-12345678"),
        full_name=email,
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


@pytest.fixture
def app_client(db_session):
    app = FastAPI()

    @app.get("/who")
    async def who(request: Request, user: User = Depends(get_current_user)) -> dict:
        return {"id": user.id, "source": request.state.auth_source}

    @app.get("/mfa-who")
    async def mfa_who(user: User = Depends(get_current_user_for_mfa_setup)) -> dict:
        return {"id": user.id}

    app.dependency_overrides[get_db] = lambda: db_session
    return TestClient(app, base_url="https://testserver")


def _bearer(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_bearer_wins_over_cookie(app_client, db_session) -> None:
    a = _mk_user(db_session, "user-a", "a@example.com")
    b = _mk_user(db_session, "user-b", "b@example.com")
    app_client.cookies.set("cj_at", create_access_token(data={"sub": b.id}))
    r = app_client.get("/who", headers=_bearer(create_access_token(data={"sub": a.id})))
    assert r.status_code == 200, r.text
    assert r.json() == {"id": a.id, "source": "header"}


def test_cookie_alone_works(app_client, db_session) -> None:
    b = _mk_user(db_session, "user-b", "b@example.com")
    app_client.cookies.set("cj_at", create_access_token(data={"sub": b.id}))
    r = app_client.get("/who")
    assert r.status_code == 200, r.text
    assert r.json() == {"id": b.id, "source": "cookie"}


def test_neither_is_401(app_client) -> None:
    r = app_client.get("/who")
    assert r.status_code == 401
    assert r.json()["detail"] == NO_AUTH_DETAIL
    assert r.headers["www-authenticate"] == "Bearer"


def test_revoked_cookie_jti_401(app_client, db_session) -> None:
    u = _mk_user(db_session, "user-r", "r@example.com")
    token = create_access_token(data={"sub": u.id})
    payload = decode_token(token)
    assert payload is not None
    revoke_jti(db_session, payload["jti"], user_id=u.id, token_type="access")
    app_client.cookies.set("cj_at", token)
    assert app_client.get("/who").status_code == 401


def test_pv_mismatch_cookie_401(app_client, db_session) -> None:
    u = _mk_user(db_session, "user-p", "p@example.com")
    good = password_fingerprint(u.hashed_password)
    app_client.cookies.set("cj_at", create_access_token(data={"sub": u.id, "pv": good}))
    assert app_client.get("/who").status_code == 200
    app_client.cookies.set("cj_at", create_access_token(data={"sub": u.id, "pv": "stale"}))
    assert app_client.get("/who").status_code == 401


def test_mfa_setup_token_from_cookie(app_client, db_session) -> None:
    u = _mk_user(db_session, "user-m", "m@example.com")
    app_client.cookies.set("cj_mfa", create_mfa_setup_token(data={"sub": u.id}))
    r = app_client.get("/mfa-who")
    assert r.status_code == 200, r.text
    assert r.json() == {"id": u.id}


def test_mfa_setup_header_wins_and_at_fallback(app_client, db_session) -> None:
    u = _mk_user(db_session, "user-m2", "m2@example.com")
    # cj_at fallback (access tokens are accepted on the enroll path too)
    app_client.cookies.set("cj_at", create_access_token(data={"sub": u.id}))
    assert app_client.get("/mfa-who").status_code == 200
    # header beats cookies
    other = _mk_user(db_session, "user-m3", "m3@example.com")
    r = app_client.get("/mfa-who", headers=_bearer(create_access_token(data={"sub": other.id})))
    assert r.json() == {"id": other.id}


def test_mfa_setup_neither_is_401(app_client) -> None:
    r = app_client.get("/mfa-who")
    assert r.status_code == 401
    assert r.json()["detail"] == NO_AUTH_DETAIL


def test_clear_session_cookies_leaves_mfa() -> None:
    resp = Response()
    clear_session_cookies(resp)
    cookies = _parse(resp)
    assert set(cookies) == {"cj_at", "cj_rt", "cj_csrf"}
    assert all(c["max-age"] == "0" for c in cookies.values())
    assert cookies["cj_rt"]["path"] == "/api/auth"
    assert "httponly" not in cookies["cj_csrf"]
