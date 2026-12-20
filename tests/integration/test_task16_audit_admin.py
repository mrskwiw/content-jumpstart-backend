"""Task 16 (#314, #317): audit coverage/dedupe/stats, generic team invite, stored-key test."""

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
    _user(db_session, "t16-set")
    r = client.post("/api/settings/web-search", json={"provider": "stub"}, headers=_hdr("t16-set"))
    assert r.status_code == 200, r.text
    assert len(_rows(db_session, resource_type="settings")) == 1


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
    assert known.status_code == unknown.status_code == 201
    assert "No registered user" not in unknown.text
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

    _user(db_session, "t16-key")
    settings_service.set_web_search_config(
        db_session,
        "t16-key",
        provider="brave",
        brave_api_key="stored-secret-key",  # pragma: allowlist secret
    )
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
    _user(db_session, "t16-nokey")
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    r = client.post(
        "/api/settings/web-search/test", json={"provider": "tavily"}, headers=_hdr("t16-nokey")
    )
    assert r.status_code == 400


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
