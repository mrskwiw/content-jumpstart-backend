"""BUGS #320 fix round 1 (spec: docs/spec-team-invites.md v1.1).

Covers the review findings on 1d89049..8df8fcb:

- I1: the re-invite email throttle (``last_emailed_at``, 10 minutes), the invite rate
  limit (30/hour per user, shared by ``/invites`` and its ``/members`` alias) and
  sanitising the team and inviter names before they go into the email.
- I2: accepting always needs a verified email, whatever REQUIRE_EMAIL_VERIFICATION says.
- I3: the IntegrityError behind the accept 409 is logged.
- M1: ``expected_team_id`` on accept. M4: declined invites stay listed for managers,
  shown as pending. M6/M7/M8: email result checked, no hardcoded link, expiry with time
  and zone. M9: audit entries for a disband and the team on revoke/decline.
"""

import logging
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError

from backend.main import app
from backend.models import User
from backend.models.audit_log import AuditLog
from backend.models.team import TeamInvite
from backend.services import team_invite_service, team_service
from backend.utils.auth import create_access_token, get_password_hash


@pytest.fixture
def client(db_session):
    return TestClient(app)


def _user(db, uid, email=None, verified=True):
    u = User(
        id=uid,
        email=email or f"{uid}@example.com",
        hashed_password=get_password_hash("Password123!"),  # pragma: allowlist secret
        full_name=f"Name {uid}",
        is_active=True,
        email_verified=verified,
    )
    db.add(u)
    db.commit()
    db.refresh(u)
    return u


def _hdr(uid):
    return {"Authorization": f"Bearer {create_access_token(data={'sub': uid})}"}


def _owner_with_team(db, uid="fx-owner", name="Acme"):
    owner = _user(db, uid)
    team = team_service.create_team(db, owner, name)
    return owner, team


def _invite(client, owner_id, email, role="editor", path="/api/teams/invites"):
    return client.post(path, json={"email": email, "role": role}, headers=_hdr(owner_id))


def _email_calls(mock_add_task):
    from backend.routers import teams as teams_router

    return [
        c
        for c in mock_add_task.call_args_list
        if c.args and c.args[0] is teams_router._send_team_invite_email
    ]


def _fake_email_system(monkeypatch, *, result=(True, None)):
    fake = MagicMock()
    fake.can_deliver.return_value = True
    fake.send_team_invite.return_value = result
    monkeypatch.setattr("agent.email_system.EmailSystem", lambda: fake)
    return fake


def _send(**overrides):
    from backend.routers import teams as teams_router

    kwargs = {
        "to_email": "x@example.com",
        "inviter_name": "Ann",
        "team_name": "Acme",
        "role": "editor",
        "expires_at": datetime(2026, 12, 30, 15, 0, tzinfo=timezone.utc),
    }
    kwargs.update(overrides)
    teams_router._send_team_invite_email(**kwargs)


# ── I1: re-invite email throttle ────────────────────────────────────────────────


def test_reinvite_inside_ten_minutes_sends_no_email(client, db_session, mock_background_tasks):
    owner, _ = _owner_with_team(db_session)
    first = _invite(client, owner.id, "throttle@example.com")
    second = _invite(client, owner.id, "throttle@example.com", role="admin")
    assert first.status_code == second.status_code == 202
    # the answer is the same shape either way
    assert set(first.json()) == set(second.json())
    assert set(first.json()["invite"]) == set(second.json()["invite"])
    assert len(_email_calls(mock_background_tasks)) == 1
    row = db_session.query(TeamInvite).filter_by(email="throttle@example.com").one()
    assert row.last_emailed_at is not None
    assert row.role == "admin"  # the refresh itself still happened


def test_reinvite_after_ten_minutes_sends_again(client, db_session, mock_background_tasks):
    owner, _ = _owner_with_team(db_session)
    _invite(client, owner.id, "again10@example.com")
    row = db_session.query(TeamInvite).filter_by(email="again10@example.com").one()
    row.last_emailed_at = datetime.now(timezone.utc) - timedelta(minutes=11)
    db_session.commit()
    assert _invite(client, owner.id, "again10@example.com").status_code == 202
    assert len(_email_calls(mock_background_tasks)) == 2


def test_service_reports_whether_to_email(db_session):
    owner, team = _owner_with_team(db_session)
    t0 = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
    first = team_invite_service.issue(
        db_session, team.id, "svc@example.com", "viewer", owner, now=t0
    )
    assert first.send_email is True
    soon = team_invite_service.issue(
        db_session, team.id, "svc@example.com", "viewer", owner, now=t0 + timedelta(minutes=9)
    )
    assert soon.send_email is False
    assert soon.invite.id == first.invite.id
    later = team_invite_service.issue(
        db_session, team.id, "svc@example.com", "viewer", owner, now=t0 + timedelta(minutes=10)
    )
    assert later.send_email is True
    assert team_invite_service.as_utc(later.invite.last_emailed_at) == t0 + timedelta(minutes=10)


# ── I1: rate limit ──────────────────────────────────────────────────────────────


def test_invite_limit_is_tighter_than_write_limit():
    from limits import parse

    from backend.utils.http_rate_limiter import INVITE_LIMIT, WRITE_LIMIT

    assert INVITE_LIMIT == "30/hour"
    invite, write = parse(INVITE_LIMIT), parse(WRITE_LIMIT)
    per_hour = lambda item: item.amount * 3600 / item.get_expiry()  # noqa: E731
    assert per_hour(invite) < per_hour(write)


def test_invites_are_rate_limited_per_user_across_both_paths(
    client, db_session, mock_background_tasks
):
    owner, _ = _owner_with_team(db_session)
    other, _ = _owner_with_team(db_session, "fx-owner-2", "Other")
    for i in range(29):
        assert _invite(client, owner.id, f"rl{i}@example.com").status_code == 202
    # the /members alias shares the bucket
    assert (
        _invite(client, owner.id, "rl29@example.com", path="/api/teams/members").status_code == 202
    )
    assert _invite(client, owner.id, "rl30@example.com").status_code == 429
    assert (
        _invite(client, owner.id, "rl31@example.com", path="/api/teams/members").status_code == 429
    )
    # per user: another manager is unaffected
    assert _invite(client, other.id, "rl-other@example.com").status_code == 202


# ── I1: sanitising names that go into the email ─────────────────────────────────


def test_email_safe_strips_control_characters_and_caps_length():
    from backend.routers.teams import _email_safe

    assert _email_safe("Ac\x00me\r\nTeam\t\u202e!") == "AcmeTeam!"
    assert len(_email_safe("x" * 500)) == 100
    assert _email_safe("  Plain Name  ") == "Plain Name"


def test_email_task_sanitises_team_and_inviter_names(monkeypatch):
    fake = _fake_email_system(monkeypatch)
    monkeypatch.setenv("FRONTEND_URL", "https://app.example.test")
    _send(team_name="Evil\r\nBcc: x@y.z" + "T" * 300, inviter_name="An\x07n\u200b")
    kwargs = fake.send_team_invite.call_args.kwargs
    assert "\r" not in kwargs["team_name"] and "\n" not in kwargs["team_name"]
    assert len(kwargs["team_name"]) == 100
    assert kwargs["inviter_name"] == "Ann"


# ── M6 / M7 / M8: the email task ────────────────────────────────────────────────


def test_email_task_logs_a_warning_when_sending_fails(monkeypatch, caplog):
    _fake_email_system(monkeypatch, result=(False, "bounced"))
    monkeypatch.setenv("FRONTEND_URL", "https://app.example.test")
    with caplog.at_level(logging.WARNING, logger="backend.routers.teams"):
        _send()
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert any("bounced" in r.getMessage() for r in warnings)


def test_email_task_without_a_base_url_sends_no_link_and_warns(monkeypatch, caplog):
    fake = _fake_email_system(monkeypatch)
    monkeypatch.delenv("FRONTEND_URL", raising=False)
    monkeypatch.delenv("APP_BASE_URL", raising=False)
    with caplog.at_level(logging.WARNING, logger="backend.routers.teams"):
        _send()
    assert fake.send_team_invite.call_args.kwargs["team_link"] is None
    assert any(
        r.levelno == logging.WARNING and "FRONTEND_URL" in r.getMessage() for r in caplog.records
    )


def test_router_has_no_hardcoded_link_fallback():
    import inspect

    from backend.routers import teams as teams_router

    assert "content-jumpstart.com" not in inspect.getsource(teams_router)


def test_email_task_states_expiry_with_time_and_zone(monkeypatch):
    fake = _fake_email_system(monkeypatch)
    monkeypatch.setenv("FRONTEND_URL", "https://app.example.test")
    _send(expires_at=datetime(2026, 12, 30, 15, 5, tzinfo=timezone.utc))
    assert fake.send_team_invite.call_args.kwargs["expires_on"] == (
        "December 30, 2026 at 15:05 (UTC)"
    )


def test_email_body_without_a_link_still_says_where_to_go(monkeypatch):
    from agent.email_system import EmailSystem

    system = EmailSystem()
    sent = []
    monkeypatch.setattr(system, "send_email", lambda msg: sent.append(msg) or (True, None))
    system.send_team_invite(
        to_email="x@example.com",
        inviter_name="Ann",
        team_name="Acme",
        role="editor",
        team_link=None,
        expires_on="December 30, 2026 at 15:00 (UTC)",
    )
    body = sent[0].body_text
    assert "http" not in body
    assert "{" not in body and "None" not in body
    assert "Team page" in body


# ── I2: accept always needs a verified email ────────────────────────────────────


def test_accept_needs_a_verified_email_even_with_the_gate_off(client, db_session, monkeypatch):
    from backend.config import settings

    monkeypatch.setattr(settings, "REQUIRE_EMAIL_VERIFICATION", False)
    owner, _ = _owner_with_team(db_session)
    invitee = _user(db_session, "fx-unv", verified=False)
    inv = _invite(client, owner.id, invitee.email).json()["invite"]
    r = client.post(f"/api/teams/invites/{inv['id']}/accept", headers=_hdr(invitee.id))
    assert r.status_code == 403
    assert r.json()["detail"] == "Verify your email address to accept this invitation."
    assert team_service.get_membership(db_session, invitee.id) is None
    db_session.expire_all()
    assert db_session.get(TeamInvite, inv["id"]).status == "pending"


def test_service_refuses_unverified_accept_with_the_gate_off(db_session, monkeypatch):
    from backend.config import settings

    monkeypatch.setattr(settings, "REQUIRE_EMAIL_VERIFICATION", False)
    owner, team = _owner_with_team(db_session)
    invitee = _user(db_session, "fx-unv2", verified=False)
    inv = team_invite_service.create_or_refresh(db_session, team.id, invitee.email, "viewer", owner)
    with pytest.raises(team_invite_service.InviteForbidden):
        team_invite_service.accept(db_session, inv.id, invitee)


# ── I3: the IntegrityError behind the 409 is logged ─────────────────────────────


def test_accept_logs_the_integrity_error_before_the_409(db_session, monkeypatch, caplog):
    owner, team = _owner_with_team(db_session)
    invitee = _user(db_session, "fx-ie")
    inv = team_invite_service.create_or_refresh(db_session, team.id, invitee.email, "viewer", owner)

    def boom():
        raise IntegrityError("INSERT", {}, Exception("duplicate key"))

    monkeypatch.setattr(db_session, "commit", boom)
    with caplog.at_level(logging.ERROR, logger="backend.services.team_invite_service"):
        with pytest.raises(team_invite_service.InviteConflict):
            team_invite_service.accept(db_session, inv.id, invitee)
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert errors and errors[0].exc_info is not None


# ── M1: expected_team_id ────────────────────────────────────────────────────────


def test_accept_refuses_when_the_current_team_differs_from_expected(client, db_session):
    owner, _ = _owner_with_team(db_session)
    invitee = _user(db_session, "fx-et")
    inv = _invite(client, owner.id, invitee.email).json()["invite"]
    # the dialog was opened while solo, then a team was created in another tab
    new_team = team_service.create_team(db_session, invitee, "Created elsewhere")
    r = client.post(
        f"/api/teams/invites/{inv['id']}/accept",
        json={"expected_team_id": None},
        headers=_hdr(invitee.id),
    )
    assert r.status_code == 409
    assert team_service.user_team_id(db_session, invitee.id) == new_team.id
    r = client.post(
        f"/api/teams/invites/{inv['id']}/accept",
        json={"expected_team_id": "team-somewhere-else"},
        headers=_hdr(invitee.id),
    )
    assert r.status_code == 409
    r = client.post(
        f"/api/teams/invites/{inv['id']}/accept",
        json={"expected_team_id": new_team.id, "expected_disband": True},
        headers=_hdr(invitee.id),
    )
    assert r.status_code == 200, r.text


def test_accept_with_expected_null_team_from_no_team_succeeds(client, db_session):
    owner, team = _owner_with_team(db_session)
    invitee = _user(db_session, "fx-et2")
    inv = _invite(client, owner.id, invitee.email).json()["invite"]
    r = client.post(
        f"/api/teams/invites/{inv['id']}/accept",
        json={"expected_team_id": None, "expected_role": "editor"},
        headers=_hdr(invitee.id),
    )
    assert r.status_code == 200, r.text
    assert team_service.user_team_id(db_session, invitee.id) == team.id


def test_service_compares_expected_team_under_the_lock(db_session):
    owner, team = _owner_with_team(db_session)
    invitee = _user(db_session, "fx-et3")
    own = team_service.ensure_personal_team(db_session, invitee)
    inv = team_invite_service.create_or_refresh(db_session, team.id, invitee.email, "viewer", owner)
    with pytest.raises(team_invite_service.InviteConflict):
        team_invite_service.accept(db_session, inv.id, invitee, expected_team_id=None)
    # omitted (the default) skips the check
    result = team_invite_service.accept(
        db_session, inv.id, invitee, expected_team_id=own.id, expected_disband=True
    )
    assert result.invite.status == "accepted"


# ── M4: declined invites stay listed for managers ───────────────────────────────


def test_declined_invite_stays_listed_exactly_like_a_pending_one(client, db_session):
    owner, _ = _owner_with_team(db_session)
    invitee = _user(db_session, "fx-dec")
    inv = _invite(client, owner.id, invitee.email).json()["invite"]
    _invite(client, owner.id, "untouched@example.com")
    before = client.get("/api/teams/invites", headers=_hdr(owner.id)).json()["invites"]
    assert (
        client.post(f"/api/teams/invites/{inv['id']}/decline", headers=_hdr(invitee.id)).status_code
        == 200
    )
    after = client.get("/api/teams/invites", headers=_hdr(owner.id)).json()["invites"]
    assert after == before  # byte-for-byte the same listing
    row = next(i for i in after if i["id"] == inv["id"])
    assert row["status"] == "pending"
    # but the invitee no longer sees it
    assert client.get("/api/teams/invites/mine", headers=_hdr(invitee.id)).json()["invites"] == []


def test_declined_invite_drops_off_when_it_expires(client, db_session):
    owner, _ = _owner_with_team(db_session)
    invitee = _user(db_session, "fx-dec2")
    inv = _invite(client, owner.id, invitee.email).json()["invite"]
    client.post(f"/api/teams/invites/{inv['id']}/decline", headers=_hdr(invitee.id))
    row = db_session.get(TeamInvite, inv["id"])
    row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db_session.commit()
    assert client.get("/api/teams/invites", headers=_hdr(owner.id)).json()["invites"] == []


def test_declined_invite_can_be_revoked(client, db_session):
    owner, _ = _owner_with_team(db_session)
    invitee = _user(db_session, "fx-dec3")
    inv = _invite(client, owner.id, invitee.email).json()["invite"]
    client.post(f"/api/teams/invites/{inv['id']}/decline", headers=_hdr(invitee.id))
    r = client.delete(f"/api/teams/invites/{inv['id']}", headers=_hdr(owner.id))
    assert r.status_code == 200, r.text
    db_session.expire_all()
    assert db_session.get(TeamInvite, inv["id"]).status == "revoked"
    assert client.get("/api/teams/invites", headers=_hdr(owner.id)).json()["invites"] == []


def test_reinviting_a_declined_address_reuses_the_row(client, db_session):
    owner, team = _owner_with_team(db_session)
    invitee = _user(db_session, "fx-dec4")
    inv = _invite(client, owner.id, invitee.email, role="viewer").json()["invite"]
    client.post(f"/api/teams/invites/{inv['id']}/decline", headers=_hdr(invitee.id))
    again = _invite(client, owner.id, invitee.email, role="admin")
    assert again.status_code == 202
    assert again.json()["invite"]["id"] == inv["id"]
    rows = db_session.query(TeamInvite).filter_by(team_id=team.id).all()
    assert len(rows) == 1
    listing = client.get("/api/teams/invites", headers=_hdr(owner.id)).json()["invites"]
    assert [i["id"] for i in listing] == [inv["id"]]
    mine = client.get("/api/teams/invites/mine", headers=_hdr(invitee.id)).json()["invites"]
    assert [(i["id"], i["role"]) for i in mine] == [(inv["id"], "admin")]


def test_declined_invites_count_toward_the_cap(client, db_session, monkeypatch):
    monkeypatch.setattr(team_invite_service, "MAX_PENDING_PER_TEAM", 2)
    owner, _ = _owner_with_team(db_session)
    invitee = _user(db_session, "fx-dec5")
    inv = _invite(client, owner.id, invitee.email).json()["invite"]
    _invite(client, owner.id, "cap-b@example.com")
    client.post(f"/api/teams/invites/{inv['id']}/decline", headers=_hdr(invitee.id))
    # a decline doesn't free a slot, or the cap would reveal it
    assert _invite(client, owner.id, "cap-c@example.com").status_code == 409
    # re-inviting the declined address is not a new row
    assert _invite(client, owner.id, invitee.email).status_code == 202


# ── M9: audit entries ───────────────────────────────────────────────────────────


def test_accept_that_disbands_a_solo_team_audits_the_disband(client, db_session):
    owner, _ = _owner_with_team(db_session)
    invitee = _user(db_session, "fx-aud")
    old_team = team_service.ensure_personal_team(db_session, invitee)
    old_team_id, old_name = old_team.id, old_team.name
    inv = _invite(client, owner.id, invitee.email).json()["invite"]
    r = client.post(
        f"/api/teams/invites/{inv['id']}/accept",
        json={"expected_team_id": old_team_id, "expected_disband": True},
        headers=_hdr(invitee.id),
    )
    assert r.status_code == 200, r.text
    db_session.expire_all()
    rows = (
        db_session.query(AuditLog)
        .filter_by(resource_type="team", action="Deleted team", resource_id=old_team_id)
        .all()
    )
    assert len(rows) == 1
    assert rows[0].user_id == invitee.id
    assert rows[0].resource_name == old_name
    assert inv["id"] in (rows[0].details or "")


def test_accept_from_no_team_audits_no_disband(client, db_session):
    owner, _ = _owner_with_team(db_session)
    invitee = _user(db_session, "fx-aud2")
    inv = _invite(client, owner.id, invitee.email).json()["invite"]
    client.post(f"/api/teams/invites/{inv['id']}/accept", headers=_hdr(invitee.id))
    db_session.expire_all()
    assert (
        db_session.query(AuditLog).filter_by(resource_type="team", action="Deleted team").count()
        == 0
    )


def test_revoke_and_decline_audits_record_the_team(client, db_session):
    owner, team = _owner_with_team(db_session)
    invitee = _user(db_session, "fx-aud3")
    a = _invite(client, owner.id, "revoked@example.com").json()["invite"]
    b = _invite(client, owner.id, invitee.email).json()["invite"]
    client.delete(f"/api/teams/invites/{a['id']}", headers=_hdr(owner.id))
    client.post(f"/api/teams/invites/{b['id']}/decline", headers=_hdr(invitee.id))
    db_session.expire_all()
    for action, invite_id in (("Revoked team invite", a["id"]), ("Declined team invite", b["id"])):
        row = (
            db_session.query(AuditLog)
            .filter_by(resource_type="team_invite", action=action, resource_id=invite_id)
            .one()
        )
        assert f"team={team.id}" in (row.details or "")
