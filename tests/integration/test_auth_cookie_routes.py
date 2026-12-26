"""AUTH-COOKIES Task 3 — auth routes set/clear httpOnly cookies; GET /api/auth/me.

Spec: docs/spec-auth-cookies.md §7.3 (endpoints), §7.5 (stale cookies), §10 (testing).
Cookie round-trips use ``base_url="https://testserver"`` so ``Secure`` cookies are sent
back by the TestClient jar (controller ruling R1).
"""

import re
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from jose import jwt

from backend.config import settings
from backend.main import app
from backend.models import User
from backend.services.mfa_service import MFAService
from backend.utils.auth import (
    create_access_token,
    create_mfa_setup_token,
    create_password_reset_token,
    create_refresh_token,
    get_password_hash,
    password_fingerprint,
)
from backend.utils.auth_cookies import (
    ACCESS_COOKIE,
    CSRF_COOKIE,
    CSRF_HEADER,
    MFA_COOKIE,
    REFRESH_COOKIE,
)

_PW = "testpass123"  # pragma: allowlist secret
_NEW_PW = "N3w!Unique#Pass42"  # pragma: allowlist secret
_JWT = re.compile(r"^eyJ[\w-]+\.[\w-]+\.[\w-]+$")
_SESSION = {ACCESS_COOKIE, REFRESH_COOKIE, CSRF_COOKIE}
_ALL = _SESSION | {MFA_COOKIE}


# ---------------------------------------------------------------- helpers


@pytest.fixture
def https(db_session) -> TestClient:
    """A TestClient on https so Secure cookies round-trip."""
    return _fresh()


def _fresh() -> TestClient:
    return TestClient(app, base_url="https://testserver")


def _mk_user(db_session, *, uid: str, email: str, **extra: Any) -> User:
    user = User(
        id=uid,
        email=email,
        hashed_password=get_password_hash(_PW),
        full_name=email,
        is_active=True,
        is_superuser=False,
        email_verified=True,
        **extra,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


@pytest.fixture
def alice(db_session) -> User:
    return _mk_user(db_session, uid="ck-alice", email="alice@example.com")


@pytest.fixture
def bob(db_session) -> User:
    return _mk_user(db_session, uid="ck-bob", email="bob@example.com")


def _login(client: TestClient, email: str, **extra: Any):
    return client.post("/api/auth/login", json={"email": email, "password": _PW, **extra})


def _set_cookie_headers(resp) -> list[str]:
    return resp.headers.get_list("set-cookie")


def _set_names(resp) -> set[str]:
    """Cookie names set (not cleared) by a response."""
    return {
        h.split("=", 1)[0]
        for h in _set_cookie_headers(resp)
        if "max-age=0" not in h.lower() and h.split("=", 1)[1].split(";", 1)[0] not in ('""', "")
    }


def _cleared_names(resp) -> set[str]:
    """Cookie names a response expires (``Max-Age=0``)."""
    return {h.split("=", 1)[0] for h in _set_cookie_headers(resp) if "max-age=0" in h.lower()}


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield str(k)
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def _assert_no_tokens(body: Any) -> None:
    for key in ("access_token", "refresh_token", "mfa_setup_token"):
        assert key not in (body if isinstance(body, dict) else {})
    assert not [s for s in _strings(body) if _JWT.match(s)]


def _no_store(resp) -> None:
    assert "no-store" in resp.headers.get("cache-control", "")


def _csrf(client: TestClient) -> dict[str, str]:
    """X-CSRF-Token from the jar (required for cookie writes once Task 4 lands)."""
    value = client.cookies.get(CSRF_COOKIE)
    return {CSRF_HEADER: value} if value else {}


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _legacy_access_token(user_id: str) -> str:
    payload = {"sub": user_id, "type": "access", "exp": datetime.utcnow() + timedelta(hours=1)}
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def _refresh_for(user: User) -> str:
    return create_refresh_token(
        data={"sub": user.id, "pv": password_fingerprint(user.hashed_password)}
    )


# ---------------------------------------------------------------- login


def test_login_sets_cookies_no_tokens_in_body(https, alice):
    resp = _login(https, alice.email)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body) == {"user", "mfa_setup_required"}
    assert body["mfa_setup_required"] is False
    assert body["user"]["email"] == alice.email
    _assert_no_tokens(body)
    assert _SESSION <= _set_names(resp)
    for name in _SESSION:
        assert https.cookies.get(name)
    _no_store(resp)

    headers = {h.split("=", 1)[0]: h.lower() for h in _set_cookie_headers(resp)}
    assert "httponly" in headers[ACCESS_COOKIE] and "path=/;" in headers[ACCESS_COOKIE] + ";"
    assert "httponly" in headers[REFRESH_COOKIE] and "path=/api/auth" in headers[REFRESH_COOKIE]
    assert "httponly" not in headers[CSRF_COOKIE]
    for name in _SESSION:
        assert "secure" in headers[name] and "samesite=lax" in headers[name]


def test_login_clears_stale_mfa_cookie(https, alice):
    # R3: a stale MFA-setup cookie must not shadow the new session on /api/mfa.
    resp = _login(https, alice.email)
    assert resp.status_code == 200
    assert MFA_COOKIE in _cleared_names(resp)
    assert ACCESS_COOKIE not in _cleared_names(resp)


def test_login_mfa_required_sets_no_session_cookie(https, db_session, alice):
    alice.mfa_secret = MFAService.generate_secret()
    alice.mfa_enabled = True
    db_session.commit()

    resp = _login(https, alice.email)
    assert resp.status_code == 401
    assert resp.json()["detail"] == "MFA code required"
    assert not (_set_names(resp) & _ALL)
    _assert_no_tokens(resp.json())
    assert https.cookies.get(ACCESS_COOKIE) is None


def test_login_failure_sets_no_cookies(https, alice):
    resp = https.post("/api/auth/login", json={"email": alice.email, "password": "wrong-pw1"})
    assert resp.status_code == 401
    assert not _set_names(resp)


def test_login_over_stale_cookies_replaces_them(https, alice, bob):
    assert _login(https, alice.email).status_code == 200
    assert https.get("/api/auth/me").json()["email"] == alice.email

    resp = _login(https, bob.email)
    assert resp.status_code == 200
    me = https.get("/api/auth/me")
    assert me.status_code == 200
    assert me.json()["email"] == bob.email


# ---------------------------------------------------------------- register


_REG_PW = "Zq7#mPv9!xLr2Kt"  # pragma: allowlist secret


def _register(client: TestClient, email: str):
    return client.post(
        "/api/auth/register",
        json={"email": email, "password": _REG_PW, "full_name": "New Person"},
    )


def test_register_active_sets_cookies(https, db_session, monkeypatch):
    monkeypatch.setattr(settings, "DEBUG_MODE", True)
    resp = _register(https, "new-active@example.com")
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert set(body) == {"user", "mfa_setup_required"}
    assert body["user"]["isActive"] is True or body["user"].get("is_active") is True
    _assert_no_tokens(body)
    assert _SESSION <= _set_names(resp)
    assert MFA_COOKIE in _cleared_names(resp)
    _no_store(resp)
    assert https.get("/api/auth/me").json()["email"] == "new-active@example.com"


def test_register_inactive_no_session_cookies(https, db_session, monkeypatch):
    monkeypatch.setattr(settings, "DEBUG_MODE", False)
    resp = _register(https, "new-inactive@example.com")
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert set(body) == {"user", "mfa_setup_required"}
    _assert_no_tokens(body)
    assert not (_set_names(resp) & _ALL)
    _no_store(resp)


# ---------------------------------------------------------------- refresh


def test_refresh_by_cookie_rotates_204(https, alice):
    assert _login(https, alice.email).status_code == 200
    old_at = https.cookies.get(ACCESS_COOKIE)
    old_rt = https.cookies.get(REFRESH_COOKIE)

    resp = https.post("/api/auth/refresh", headers=_csrf(https))
    assert resp.status_code == 204, resp.text
    assert resp.content == b""
    assert _SESSION <= _set_names(resp)
    assert https.cookies.get(ACCESS_COOKIE) != old_at
    assert https.cookies.get(REFRESH_COOKIE) != old_rt
    _no_store(resp)


def test_old_refresh_still_valid_after_rotation(https, db_session, alice):
    # Regression guard: rotation does not revoke the old refresh token (as today).
    assert _login(https, alice.email).status_code == 200
    old_rt = https.cookies.get(REFRESH_COOKIE)
    assert https.post("/api/auth/refresh", headers=_csrf(https)).status_code == 204

    fresh = _fresh()
    again = fresh.post("/api/auth/refresh", json={"refresh_token": old_rt})
    assert again.status_code == 204, again.text


def test_refresh_by_body_sets_cookies_204(https, alice):
    # The one-time upgrade path: a legacy localStorage refresh token, no cookies yet.
    resp = https.post("/api/auth/refresh", json={"refresh_token": _refresh_for(alice)})
    assert resp.status_code == 204, resp.text
    assert resp.content == b""
    assert _SESSION <= _set_names(resp)
    assert https.get("/api/auth/me").json()["email"] == alice.email


def _set_cookie_value(resp, name: str) -> str | None:
    """The value a response sets for ``name`` (``None`` when it does not set it)."""
    for header in _set_cookie_headers(resp):
        key, _, rest = header.partition("=")
        if key == name and "max-age=0" not in header.lower():
            return rest.split(";", 1)[0]
    return None


def test_refresh_keeps_existing_csrf_value(https, alice):
    # cj_csrf is not rotated on refresh: a tab holding X keeps working after another
    # request (or tab) refreshes. It is re-set with the same value so its Max-Age
    # keeps tracking cj_rt.
    assert _login(https, alice.email).status_code == 200
    before = https.cookies.get(CSRF_COOKIE)
    assert before

    resp = https.post("/api/auth/refresh", headers=_csrf(https))
    assert resp.status_code == 204, resp.text
    assert _set_cookie_value(resp, CSRF_COOKIE) == before
    assert https.cookies.get(CSRF_COOKIE) == before


def test_refresh_without_csrf_cookie_mints_one(https, alice):
    # The body (legacy upgrade) path arrives with no cj_csrf: a new one is minted.
    resp = https.post("/api/auth/refresh", json={"refresh_token": _refresh_for(alice)})
    assert resp.status_code == 204, resp.text
    minted = _set_cookie_value(resp, CSRF_COOKIE)
    assert minted and len(minted) >= 32


def test_login_mints_fresh_csrf_over_existing(https, alice):
    assert _login(https, alice.email).status_code == 200
    first = https.cookies.get(CSRF_COOKIE)

    again = _login(https, alice.email)
    assert again.status_code == 200, again.text
    second = _set_cookie_value(again, CSRF_COOKIE)
    assert second and second != first


def test_refresh_invalid_401_clears_cookies(https):
    resp = https.post("/api/auth/refresh", json={"refresh_token": "invalid-token-12345"})
    assert resp.status_code == 401
    assert resp.json()["detail"] == "Invalid refresh token"
    assert _SESSION <= _cleared_names(resp)
    _no_store(resp)


def test_refresh_missing_token_401_clears_cookies(https):
    resp = https.post("/api/auth/refresh")
    assert resp.status_code == 401
    assert _SESSION <= _cleared_names(resp)


def test_refresh_revoked_401_keeps_detail(https, db_session, alice):
    rt = _refresh_for(alice)
    alice.is_active = False
    db_session.commit()
    resp = https.post("/api/auth/refresh", json={"refresh_token": rt})
    assert resp.status_code == 401
    assert resp.json()["detail"] == "User not found or inactive"
    assert _SESSION <= _cleared_names(resp)


# ---------------------------------------------------------------- logout


def test_cookie_logout_both_valid_revokes_both(https, alice):
    assert _login(https, alice.email).status_code == 200
    at = https.cookies.get(ACCESS_COOKIE)
    rt = https.cookies.get(REFRESH_COOKIE)

    resp = https.post("/api/auth/logout")
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "success"
    assert _cleared_names(resp) == _ALL
    _no_store(resp)

    fresh = _fresh()
    assert fresh.get("/api/auth/me", headers=_bearer(at)).status_code == 401
    assert fresh.post("/api/auth/refresh", json={"refresh_token": rt}).status_code == 401


def test_cookie_logout_access_expired_refresh_valid(https, alice):
    assert _login(https, alice.email).status_code == 200
    rt = https.cookies.get(REFRESH_COOKIE)
    https.cookies.delete(ACCESS_COOKIE)
    assert https.cookies.get(ACCESS_COOKIE) is None

    resp = https.post("/api/auth/logout")
    assert resp.status_code == 200, resp.text
    assert _cleared_names(resp) == _ALL
    assert len([h for h in _set_cookie_headers(resp) if "max-age=0" in h.lower()]) == 4

    fresh = _fresh()
    assert fresh.post("/api/auth/refresh", json={"refresh_token": rt}).status_code == 401


def test_cookie_logout_no_cookies_200_clears(https):
    resp = https.post("/api/auth/logout")
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "success"
    assert _cleared_names(resp) == _ALL


def test_cookie_logout_legacy_no_jti_200_clears(https, alice):
    cookie = f"{ACCESS_COOKIE}={_legacy_access_token(alice.id)}; {REFRESH_COOKIE}=garbage"
    resp = https.post("/api/auth/logout", headers={"Cookie": cookie})
    assert resp.status_code == 200, resp.text
    assert _cleared_names(resp) == _ALL


def test_cookie_logout_refresh_of_other_user_not_revoked(https, alice, bob):
    at = create_access_token(
        data={"sub": alice.id, "pv": password_fingerprint(alice.hashed_password)}
    )
    bob_rt = _refresh_for(bob)
    cookie = f"{ACCESS_COOKIE}={at}; {REFRESH_COOKIE}={bob_rt}"
    resp = https.post("/api/auth/logout", headers={"Cookie": cookie})
    assert resp.status_code == 200
    fresh = _fresh()
    assert fresh.get("/api/auth/me", headers=_bearer(at)).status_code == 401
    assert fresh.post("/api/auth/refresh", json={"refresh_token": bob_rt}).status_code == 204


def test_bearer_logout_contract_unchanged(https, alice, bob):
    at = create_access_token(data={"sub": alice.id})
    # No body → 400 (refresh_token required for Bearer callers).
    no_body = https.post("/api/auth/logout", headers=_bearer(at))
    assert no_body.status_code == 400
    assert "refresh_token" in no_body.json()["detail"]
    # Someone else's refresh token → today's 400.
    mismatch = https.post(
        "/api/auth/logout", json={"refresh_token": _refresh_for(bob)}, headers=_bearer(at)
    )
    assert mismatch.status_code == 400
    assert mismatch.json()["detail"] == "Invalid refresh_token for this session"
    # Legacy access token (no jti) → 409.
    legacy = https.post(
        "/api/auth/logout", json={}, headers=_bearer(_legacy_access_token(alice.id))
    )
    assert legacy.status_code == 409
    # Invalid Bearer → 401, even with a body.
    bad = https.post("/api/auth/logout", json={"refresh_token": "x"}, headers=_bearer("nope"))
    assert bad.status_code == 401
    # Valid Bearer logout still works.
    ok = https.post(
        "/api/auth/logout", json={"refresh_token": _refresh_for(alice)}, headers=_bearer(at)
    )
    assert ok.status_code == 200, ok.text


def test_logout_all_clears_cookies(https, alice):
    assert _login(https, alice.email).status_code == 200
    at = https.cookies.get(ACCESS_COOKIE)
    resp = https.post("/api/auth/logout-all", headers=_csrf(https))
    assert resp.status_code == 200, resp.text
    assert _cleared_names(resp) == _ALL
    _no_store(resp)
    fresh = _fresh()
    assert fresh.get("/api/auth/me", headers=_bearer(at)).status_code == 401


# ---------------------------------------------------------------- password


def test_change_password_clears_cookies(https, alice):
    assert _login(https, alice.email).status_code == 200
    resp = https.post(
        "/api/auth/change-password",
        json={"current_password": _PW, "new_password": _NEW_PW},
        headers=_csrf(https),
    )
    assert resp.status_code == 200, resp.text
    assert _cleared_names(resp) == _ALL
    _no_store(resp)
    assert https.get("/api/auth/me").status_code == 401


def test_reset_password_clears_cookies(https, alice):
    token = create_password_reset_token(
        {"sub": alice.id, "pv": password_fingerprint(alice.hashed_password)}
    )
    resp = https.post("/api/auth/reset-password", json={"token": token, "new_password": _NEW_PW})
    assert resp.status_code == 200, resp.text
    assert _cleared_names(resp) == _ALL
    _no_store(resp)


# ---------------------------------------------------------------- /me


def test_me_cookie(https, alice):
    assert _login(https, alice.email).status_code == 200
    resp = https.get("/api/auth/me")
    assert resp.status_code == 200, resp.text
    assert resp.json()["email"] == alice.email
    assert resp.json()["id"] == alice.id
    _assert_no_tokens(resp.json())
    _no_store(resp)


def test_me_bearer(https, alice):
    resp = https.get("/api/auth/me", headers=_bearer(create_access_token(data={"sub": alice.id})))
    assert resp.status_code == 200, resp.text
    assert resp.json()["email"] == alice.email


def test_me_none_401(https):
    resp = https.get("/api/auth/me")
    assert resp.status_code == 401
    _no_store(resp)


# ---------------------------------------------------------------- MFA


def test_mfa_enroll_clears_mfa_cookie(https, alice):
    setup = create_mfa_setup_token({"sub": alice.id})
    resp = https.post("/api/mfa/enroll", headers={"Cookie": f"{MFA_COOKIE}={setup}"})
    assert resp.status_code == 200, resp.text
    assert _cleared_names(resp) == {MFA_COOKIE}


def test_mfa_enroll_failure_keeps_mfa_cookie(https, db_session, alice):
    alice.mfa_enabled = True
    db_session.commit()
    setup = create_mfa_setup_token({"sub": alice.id})
    resp = https.post("/api/mfa/enroll", headers={"Cookie": f"{MFA_COOKIE}={setup}"})
    assert resp.status_code == 400
    assert MFA_COOKIE not in _cleared_names(resp)


def test_cookie_logout_legacy_access_still_pins_owner(https, alice, bob):
    # A valid but jti-less cj_at still identifies its user: another user's cj_rt in
    # the same jar must not be revoked.
    bob_rt = _refresh_for(bob)
    cookie = f"{ACCESS_COOKIE}={_legacy_access_token(alice.id)}; {REFRESH_COOKIE}={bob_rt}"
    resp = https.post("/api/auth/logout", headers={"Cookie": cookie})
    assert resp.status_code == 200
    assert _cleared_names(resp) == _ALL
    fresh = _fresh()
    assert fresh.post("/api/auth/refresh", json={"refresh_token": bob_rt}).status_code == 204
