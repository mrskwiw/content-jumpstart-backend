"""AUTH-COOKIES Task 4 — double-submit CSRF token for cookie-authenticated writes.

Spec: docs/spec-auth-cookies.md §7.4 (CSRF rule), §7.5 (stale cookies).
Also covers two carry-overs: the OpenAPI bearer security scheme (R5) and
``Cache-Control: no-store`` on ``/api/mfa`` (R6).

Cookie round-trips use ``base_url="https://testserver"`` so ``Secure`` cookies are sent
back (controller ruling R1).
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.main import app
from backend.models import User
from backend.utils.auth import (
    create_access_token,
    create_mfa_setup_token,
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
_CSRF_FAILED = {
    "detail": "Your session security check failed. Refresh the page and try again.",
    "code": "csrf_failed",
}
_OLD_ORIGIN_SHAPE = {
    "success": False,
    "error": {
        "code": "CSRF_VALIDATION_FAILED",
        "message": "Request origin validation failed",
    },
}
_ALL = {ACCESS_COOKIE, REFRESH_COOKIE, CSRF_COOKIE, MFA_COOKIE}


# ---------------------------------------------------------------- helpers


def _fresh() -> TestClient:
    return TestClient(app, base_url="https://testserver")


@pytest.fixture
def https(db_session) -> TestClient:
    """A TestClient on https so Secure cookies round-trip."""
    return _fresh()


def _mk_user(db_session, *, uid: str, email: str) -> User:
    user = User(
        id=uid,
        email=email,
        hashed_password=get_password_hash(_PW),
        full_name=email,
        is_active=True,
        is_superuser=False,
        email_verified=True,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


@pytest.fixture
def alice(db_session) -> User:
    return _mk_user(db_session, uid="csrf-alice", email="csrf-alice@example.com")


@pytest.fixture
def bob(db_session) -> User:
    return _mk_user(db_session, uid="csrf-bob", email="csrf-bob@example.com")


def _login(client: TestClient, email: str) -> Any:
    resp = client.post("/api/auth/login", json={"email": email, "password": _PW})
    assert resp.status_code == 200, resp.text
    return resp


def _csrf(client: TestClient) -> dict[str, str]:
    value = client.cookies.get(CSRF_COOKIE)
    assert value, "login must set cj_csrf"
    return {CSRF_HEADER: value}


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _access_for(user: User) -> str:
    return create_access_token(
        data={"sub": user.id, "pv": password_fingerprint(user.hashed_password)}
    )


def _refresh_for(user: User) -> str:
    return create_refresh_token(
        data={"sub": user.id, "pv": password_fingerprint(user.hashed_password)}
    )


def _cleared_names(resp: Any) -> set[str]:
    return {
        h.split("=", 1)[0] for h in resp.headers.get_list("set-cookie") if "max-age=0" in h.lower()
    }


# ---------------------------------------------------------------- the token rule


def test_cookie_post_without_header_403_exact_body(https, alice):
    # logout-all is deliberately the target: "/api/auth/logout" is token-exempt, and the
    # exemption must be an exact match, not a prefix that also catches logout-all.
    _login(https, alice.email)
    resp = https.post("/api/auth/logout-all")
    assert resp.status_code == 403
    assert resp.json() == _CSRF_FAILED


def test_cookie_post_wrong_header_403(https, alice):
    _login(https, alice.email)
    resp = https.post("/api/auth/logout-all", headers={CSRF_HEADER: "not-the-token"})
    assert resp.status_code == 403
    assert resp.json() == _CSRF_FAILED


def test_cookie_post_empty_header_403(https, alice):
    _login(https, alice.email)
    resp = https.post("/api/auth/logout-all", headers={CSRF_HEADER: ""})
    assert resp.status_code == 403
    assert resp.json() == _CSRF_FAILED


def test_cookie_post_matching_header_passes(https, alice):
    _login(https, alice.email)
    resp = https.post("/api/auth/logout-all", headers=_csrf(https))
    assert resp.status_code == 200, resp.text


@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE"])
def test_other_write_methods_checked(https, alice, method):
    # The middleware runs before routing, so even an unknown path is checked.
    _login(https, alice.email)
    resp = https.request(method, "/api/clients/csrf-nope")
    assert resp.status_code == 403
    assert resp.json() == _CSRF_FAILED


def test_cookie_only_access_cookie_is_checked(https, alice):
    # cj_at alone (no cj_rt in the jar, e.g. a request outside /api/auth) still triggers.
    resp = https.post(
        "/api/auth/logout-all", headers={"Cookie": f"{ACCESS_COOKIE}={_access_for(alice)}"}
    )
    assert resp.status_code == 403
    assert resp.json() == _CSRF_FAILED


def test_bearer_post_without_header_passes(https, alice, bob):
    # Review Focus 4: bob's cookies are in the jar, alice's Bearer header wins and no
    # CSRF token is needed because a header can't be forged cross-site.
    _login(https, bob.email)
    resp = https.post("/api/auth/logout-all", headers=_bearer(_access_for(alice)))
    assert resp.status_code == 200, resp.text


def test_malformed_authorization_header_does_not_skip_token_check(https, alice):
    # R4: only a well-formed Bearer (the auth parse rule) skips the check; header junk
    # plus cookie auth must not bypass CSRF.
    _login(https, alice.email)
    for junk in ("Basic abc123", "Bearer", "Bearer   ", "garbage"):
        resp = https.post("/api/auth/logout-all", headers={"Authorization": junk})
        assert resp.status_code == 403, junk
        assert resp.json() == _CSRF_FAILED, junk


def test_get_never_checked(https, alice):
    _login(https, alice.email)
    resp = https.get("/api/auth/me")
    assert resp.status_code == 200, resp.text


def test_no_cookies_not_checked(https):
    # No session cookies: nothing to protect, the token rule doesn't apply (the route's
    # own auth answers instead).
    resp = https.post("/api/auth/logout-all")
    assert resp.status_code == 401


def test_csrf_cookie_alone_not_checked(https):
    resp = https.post("/api/auth/logout-all", headers={"Cookie": f"{CSRF_COOKIE}=abc"})
    assert resp.status_code == 401


def test_mfa_cookie_alone_not_checked(https, alice):
    # The trigger is cj_at or cj_rt only (spec §7.4); cj_mfa alone stays Origin-checked.
    setup = create_mfa_setup_token({"sub": alice.id})
    resp = https.post("/api/mfa/enroll", headers={"Cookie": f"{MFA_COOKIE}={setup}"})
    assert resp.status_code == 200, resp.text


# ---------------------------------------------------------------- refresh


def test_refresh_cookie_without_header_403(https, alice):
    _login(https, alice.email)
    resp = https.post("/api/auth/refresh")
    assert resp.status_code == 403
    assert resp.json() == _CSRF_FAILED


def test_refresh_cookie_with_header_passes(https, alice):
    _login(https, alice.email)
    resp = https.post("/api/auth/refresh", headers=_csrf(https))
    assert resp.status_code == 204, resp.text


def test_refresh_body_no_cookies_passes(https, alice):
    # The one-time upgrade call carries no cookies yet, so it isn't affected.
    resp = https.post("/api/auth/refresh", json={"refresh_token": _refresh_for(alice)})
    assert resp.status_code == 204, resp.text


def test_refresh_bad_origin_403(https, alice):
    # Refresh is no longer Origin-exempt.
    resp = https.post(
        "/api/auth/refresh",
        json={"refresh_token": _refresh_for(alice)},
        headers={"Origin": "https://evil.example"},
    )
    assert resp.status_code == 403
    assert resp.json() == _OLD_ORIGIN_SHAPE


# ---------------------------------------------------------------- exemptions


def test_logout_cookie_without_header_passes(https, alice):
    _login(https, alice.email)
    resp = https.post("/api/auth/logout")
    assert resp.status_code == 200, resp.text
    assert _cleared_names(resp) == _ALL


def test_logout_bad_origin_403(https, alice):
    # Logout skips the token rule but still goes through the Origin check.
    _login(https, alice.email)
    resp = https.post("/api/auth/logout", headers={"Origin": "https://evil.example"})
    assert resp.status_code == 403
    assert resp.json() == _OLD_ORIGIN_SHAPE


def test_login_with_stale_cookies_passes(https, alice, bob):
    _login(https, alice.email)
    _login(https, bob.email)
    me = https.get("/api/auth/me")
    assert me.json()["email"] == bob.email


def test_register_with_stale_cookies_passes(https, alice, monkeypatch):
    _login(https, alice.email)
    resp = https.post(
        "/api/auth/register",
        json={
            "email": "csrf-new@example.com",
            "password": "N3w!Unique#Pass42",  # pragma: allowlist secret
            "full_name": "New User",
        },
    )
    assert resp.status_code != 403, resp.text


def test_bad_origin_still_403_old_shape(https, alice):
    _login(https, alice.email)
    resp = https.post(
        "/api/auth/logout-all",
        headers={**_csrf(https), "Origin": "https://evil.example"},
    )
    assert resp.status_code == 403
    assert resp.json() == _OLD_ORIGIN_SHAPE


# ---------------------------------------------------------------- §7.5 stale state


def test_stale_state_recovers(https, alice):
    _login(https, alice.email)
    https.cookies.delete(CSRF_COOKIE)
    assert https.cookies.get(CSRF_COOKIE) is None
    assert https.cookies.get(REFRESH_COOKIE)

    refresh = https.post("/api/auth/refresh")
    assert refresh.status_code == 403
    assert refresh.json()["code"] == "csrf_failed"

    logout = https.post("/api/auth/logout")
    assert logout.status_code == 200, logout.text
    assert _cleared_names(logout) == _ALL

    login = _login(https, alice.email)
    assert any(h.startswith(f"{CSRF_COOKIE}=") for h in login.headers.get_list("set-cookie"))
    assert https.cookies.get(CSRF_COOKIE)
    assert https.post("/api/auth/refresh", headers=_csrf(https)).status_code == 204


# ---------------------------------------------------------------- R5: OpenAPI bearer


def test_openapi_protected_route_has_bearer_security():
    schema = app.openapi()
    schemes = schema.get("components", {}).get("securitySchemes", {})
    bearer_names = {
        name
        for name, s in schemes.items()
        if s.get("type") == "http" and str(s.get("scheme", "")).lower() == "bearer"
    }
    assert bearer_names, schemes
    op = schema["paths"]["/api/auth/me"]["get"]
    names = {name for entry in op.get("security", []) for name in entry}
    assert names & bearer_names, op.get("security")
    enroll = schema["paths"]["/api/mfa/enroll"]["post"]
    assert {n for e in enroll.get("security", []) for n in e} & bearer_names


def test_non_bearer_authorization_falls_through_to_cookie(https, alice):
    # R5 keeps behaviour: a malformed header falls through to cj_at for reads.
    _login(https, alice.email)
    resp = https.get("/api/auth/me", headers={"Authorization": "Basic abc"})
    assert resp.status_code == 200, resp.text


def test_no_credentials_401_detail_and_header(https):
    resp = https.get("/api/auth/me")
    assert resp.status_code == 401
    assert resp.json()["detail"] == "Not authenticated"
    assert resp.headers.get("www-authenticate") == "Bearer"


# ---------------------------------------------------------------- R6: MFA no-store


def test_mfa_responses_no_store(https, alice):
    setup = create_mfa_setup_token({"sub": alice.id})
    enroll = https.post("/api/mfa/enroll", headers={"Cookie": f"{MFA_COOKIE}={setup}"})
    assert enroll.status_code == 200, enroll.text
    assert "no-store" in enroll.headers.get("cache-control", "")

    status_resp = https.get("/api/mfa/status", headers=_bearer(_access_for(alice)))
    assert status_resp.status_code == 200, status_resp.text
    assert "no-store" in status_resp.headers.get("cache-control", "")

    unauth = _fresh().get("/api/mfa/status")
    assert unauth.status_code == 401
    assert "no-store" in unauth.headers.get("cache-control", "")
