"""Task 16 (#314, #317): audit coverage/dedupe/stats, generic team invite, stored-key test."""

import os
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from backend.main import app
from backend.models import User
from backend.models.audit_log import AuditLog
from backend.services import audit_service, team_service
from backend.utils.auth import create_access_token, get_password_hash


@pytest.fixture
def client(db_session):
    return TestClient(app)


def _user(db, uid, superuser=False):
    u = User(
        id=uid,
        email=f"{uid}@example.com",
        hashed_password=get_password_hash("Password123!"),  # pragma: allowlist secret
        full_name=uid,
        is_active=True,
        is_superuser=superuser,
    )
    db.add(u)
    db.commit()
    return u


def _hdr(uid):
    return {"Authorization": f"Bearer {create_access_token(data={'sub': uid})}"}


def _rows(db, **kw):
    return db.query(AuditLog).filter_by(**kw).all()


# ── #314: coverage ──────────────────────────────────────────────────────────


def test_team_create_and_delete_are_audited(client, db_session):
    _user(db_session, "t16-owner")
    r = client.post("/api/teams", json={"name": "Crew"}, headers=_hdr("t16-owner"))
    assert r.status_code == 201, r.text
    assert len(_rows(db_session, resource_type="team", action="Created team")) == 1
    r = client.delete("/api/teams", headers=_hdr("t16-owner"))
    assert r.status_code == 200, r.text
    assert len(_rows(db_session, resource_type="team", action="Deleted team")) == 1


def test_account_export_is_audited(client, db_session):
    _user(db_session, "t16-exp")
    assert client.get("/api/privacy/account/export", headers=_hdr("t16-exp")).status_code == 200
    rows = _rows(db_session, action_type="export", user_id="t16-exp")
    assert len(rows) == 1 and rows[0].resource_type == "data"


def test_instance_export_is_audited(client, db_session):
    _user(db_session, "t16-adm", superuser=True)
    assert client.get("/api/privacy/instance/export", headers=_hdr("t16-adm")).status_code == 200
    assert len(_rows(db_session, action_type="export", user_id="t16-adm")) == 1


def test_admin_user_actions_are_audited_under_user_resource(client, db_session):
    _user(db_session, "t16-root", superuser=True)
    r = client.post(
        "/api/admin/users",
        json={
            "email": "n@example.com",
            "password": "Passw0rdXy1",  # pragma: allowlist secret
            "full_name": "New Person",
        },
        headers=_hdr("t16-root"),
    )
    assert r.status_code == 201, r.text
    new_id = r.json()["id"]
    assert (
        client.post(f"/api/admin/users/{new_id}/deactivate", headers=_hdr("t16-root")).status_code
        == 200
    )
    actions = {r.action for r in _rows(db_session, resource_type="user")}
    assert {"Created user", "Deactivated user"} <= actions


def test_web_search_settings_change_is_audited_under_settings(client, db_session):
    _user(db_session, "t16-set", superuser=True)  # Task 23: admin-only
    env_before = dict(os.environ)
    r = client.post("/api/settings/web-search", json={"provider": "stub"}, headers=_hdr("t16-set"))
    assert r.status_code == 200, r.text
    assert len(_rows(db_session, resource_type="settings")) == 1
    # #345: the save writes the instance setting only; never the process env.
    assert dict(os.environ) == env_before


# ── #314: duplicates ────────────────────────────────────────────────────────


def test_identical_event_within_the_window_is_logged_once(db_session):
    kw = dict(
        user_id="u1",
        action="Created client",
        action_type="create",
        resource_type="client",
        resource_id="c1",
    )
    audit_service.log_action(db_session, **kw)
    audit_service.log_action(db_session, **kw)
    assert len(_rows(db_session, resource_id="c1")) == 1
    # a different resource is a different event
    audit_service.log_action(db_session, **{**kw, "resource_id": "c2"})
    assert len(_rows(db_session, resource_type="client")) == 2


def test_events_with_different_details_are_not_collapsed(db_session):
    """Two consent records (different consent_version) in 2 s are two events."""
    kw = dict(
        user_id="u9",
        action="Accepted Terms & Refund Policy at checkout",
        action_type="system",
        resource_type="payment",
        resource_id="pkg-1",
    )
    audit_service.log_action(db_session, details="Consent version: v1", **kw)
    audit_service.log_action(db_session, details="Consent version: v2", **kw)
    audit_service.log_action(db_session, details="Consent version: v2", **kw)
    assert len(_rows(db_session, resource_id="pkg-1")) == 2


def test_dedupe_lookup_failure_is_logged_not_raised_by_default(db_session, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("lookup failed")

    monkeypatch.setattr(audit_service, "_is_duplicate", boom)
    kw = dict(user_id="u8", action="x", action_type="system", resource_type="payment")
    audit_service.log_action(db_session, **kw)  # fire-and-forget: swallowed
    # a required entry never consults the dedupe lookup, so it is still written
    audit_service.log_action(db_session, raise_on_error=True, **kw)
    assert len(_rows(db_session, resource_type="payment", user_id="u8")) == 1


def test_required_entry_is_never_deduped(db_session):
    """A fail-closed record is always written itself, never skipped as a duplicate."""
    kw = dict(
        user_id="u7",
        action="Accepted Terms",
        action_type="system",
        resource_type="payment",
        resource_id="pkg-7",
        details="Consent version: v1",
        raise_on_error=True,
    )
    audit_service.log_action(db_session, **kw)
    audit_service.log_action(db_session, **kw)
    assert len(_rows(db_session, resource_id="pkg-7")) == 2


# ── #314: "+2900% vs avg" ───────────────────────────────────────────────────


def test_average_is_the_baseline_before_today(client, db_session):
    _user(db_session, "t16-st")
    now = datetime.now(tz=timezone.utc)
    for i in range(29):  # all of them today
        db_session.add(
            AuditLog(
                id=f"al-st-{i}",
                user_id="t16-st",
                action="x",
                action_type="create",
                resource_type="client",
                created_at=now,
            )
        )
    db_session.commit()
    s = client.get("/api/audit/stats", headers=_hdr("t16-st")).json()
    assert s["todayEvents"] == 29
    assert s["avgEventsPerDay"] == 0  # nothing before today -> no baseline (was 29/30 ~ 1)
    for i in range(6):
        db_session.add(
            AuditLog(
                id=f"al-st-old-{i}",
                user_id="t16-st",
                action="x",
                action_type="create",
                resource_type="client",
                created_at=now - timedelta(days=3),
            )
        )
    db_session.commit()
    s = client.get("/api/audit/stats", headers=_hdr("t16-st")).json()
    assert s["avgEventsPerDay"] == round(6 / 29, 1)


# ── #317 ────────────────────────────────────────────────────────────────────


def test_team_invite_does_not_reveal_registration(client, db_session):
    owner = _user(db_session, "t16-to")
    team_service.ensure_personal_team(db_session, owner)
    _user(db_session, "t16-reg")
    known = client.post(
        "/api/teams/members",
        json={"email": "t16-reg@example.com", "role": "viewer"},
        headers=_hdr("t16-to"),
    )
    unknown = client.post(
        "/api/teams/members",
        json={"email": "nobody@example.com", "role": "viewer"},
        headers=_hdr("t16-to"),
    )
    assert known.status_code == unknown.status_code == 202
    assert "No registered user" not in unknown.text
    # BUGS #320: same body shape either way, and nobody is added to the member list
    assert sorted(known.json()) == sorted(unknown.json())
    assert sorted(known.json()["invite"]) == sorted(unknown.json()["invite"])
    assert team_service.get_membership(db_session, "t16-reg") is None
    # an invalid role is rejected the same way whoever the email belongs to
    for email in ("t16-reg@example.com", "nobody@example.com"):
        bad = client.post(
            "/api/teams/members",
            json={"email": email, "role": "godmode"},
            headers=_hdr("t16-to"),
        )
        assert bad.status_code == 400


def test_stored_web_search_key_can_be_tested_without_retyping(client, db_session, monkeypatch):
    from backend.services import settings_service

    _user(db_session, "t16-key", superuser=True)  # Task 23: the test is admin-only
    settings_service.set_web_search_config(
        db_session,
        provider="brave",
        brave_api_key="stored-secret-key",  # pragma: allowlist secret
    )
    assert "BRAVE_API_KEY" not in os.environ  # #345: stored in the DB only
    seen = {}

    class FakeClient:
        def __init__(self, provider, api_key):
            seen["key"] = api_key

        def search(self, q, max_results=5):
            from types import SimpleNamespace

            return SimpleNamespace(results=[SimpleNamespace(source="brave")])

    monkeypatch.setattr("src.utils.web_search.WebSearchClient", FakeClient)
    r = client.post(
        "/api/settings/web-search/test", json={"provider": "brave"}, headers=_hdr("t16-key")
    )
    assert r.status_code == 200, r.text
    assert r.json()["success"] is True
    assert seen["key"] == "stored-secret-key"  # pragma: allowlist secret


def test_stored_key_test_without_any_key_says_so(client, db_session, monkeypatch):
    _user(db_session, "t16-nokey", superuser=True)
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    r = client.post(
        "/api/settings/web-search/test", json={"provider": "tavily"}, headers=_hdr("t16-nokey")
    )
    assert r.status_code == 400


def test_web_search_test_endpoint_is_rate_limited(client, db_session, monkeypatch):
    """Final review M3: with no saved key the test falls back to the instance env key,
    so the endpoint carries the WRITE_LIMIT tier (120/minute per user)."""
    _user(db_session, "t16-rl", superuser=True)  # Task 23: admin-only
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    codes = [
        client.post(
            "/api/settings/web-search/test", json={"provider": "tavily"}, headers=_hdr("t16-rl")
        ).status_code
        for _ in range(121)
    ]
    assert set(codes[:120]) == {400}
    assert codes[120] == 429


def test_files_zip_reports_what_it_really_contains(client, db_session, monkeypatch, tmp_path):
    import zipfile

    from backend.services import workspace_wipe

    _user(db_session, "t16-zip", superuser=True)
    z = tmp_path / "w.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("manifest.json", "{}")
    manifest = {
        "storage_objects": ["a", "b"],
        "local_files": ["c"],
        "missing": ["d", "e", "f", "g"],
    }
    monkeypatch.setattr(workspace_wipe, "build_files_archive", lambda db: (z, "exp-1", manifest))
    r = client.get("/api/privacy/instance/files", headers=_hdr("t16-zip"))
    assert r.status_code == 200
    assert r.headers["x-files-included"] == "3"
    assert r.headers["x-files-missing"] == "4"


# ── Task 16 fix round 1 ─────────────────────────────────────────────────────


def test_invite_to_someone_on_another_team_is_a_pending_invite(client, db_session):
    # BUGS #320 replaced the immediate add (which had to refuse busy users and log why):
    # the invite is stored for them to accept, and they are not moved.
    from backend.models.team import TeamInvite

    owner = _user(db_session, "t16-lo")
    team_service.ensure_personal_team(db_session, owner)
    other = _user(db_session, "t16-busy")
    other_team = team_service.ensure_personal_team(db_session, other)  # already on a team
    r = client.post(
        "/api/teams/members",
        json={"email": "t16-busy@example.com", "role": "viewer"},
        headers=_hdr("t16-lo"),
    )
    assert r.status_code == 202  # still the generic answer
    assert team_service.user_team_id(db_session, other.id) == other_team.id
    assert db_session.query(TeamInvite).filter_by(email="t16-busy@example.com").count() == 1


def test_creating_a_superuser_is_a_security_event(client, db_session):
    _user(db_session, "t16-su", superuser=True)
    r = client.post(
        "/api/admin/users",
        json={
            "email": "boss@example.com",
            "password": "Passw0rdXy1",  # pragma: allowlist secret
            "full_name": "Boss",
            "is_superuser": True,
        },
        headers=_hdr("t16-su"),
    )
    assert r.status_code == 201, r.text
    rows = _rows(db_session, resource_type="user", action="Created user")
    assert len(rows) == 1 and rows[0].action_type == "security"
    assert "superuser" in (rows[0].details or "").lower()


def test_busy_credit_pool_answers_503_not_402(client, db_session, monkeypatch):
    from backend.services import credit_lots

    _user(db_session, "t16-cb", superuser=True)
    _user(db_session, "t16-tgt")

    def busy(*_a, **_k):
        raise credit_lots.CreditPoolBusyError("credit pool is busy; retry")

    monkeypatch.setattr(credit_lots, "consume_pool", busy)
    r = client.post(
        "/api/credits/admin/adjust",
        json={"user_id": "t16-tgt", "amount": -5, "description": "clawback"},
        headers=_hdr("t16-cb"),
    )
    assert r.status_code == 503, r.text
    assert "busy" in r.json()["detail"].lower()
