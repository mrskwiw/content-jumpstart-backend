"""BUGS #320: Codex adversarial review of 23a483d (invite fix round 1).

- A confirmed team exit must not become an unconfirmed team deletion: the dialog sends
  ``expected_disband`` (whether it warned that accepting disbands the current team) and
  the server compares it under the lock.
- Re-inviting after expiry must not reveal a decline: an expired declined row is reused
  exactly like an expired unanswered one (same id, same created_at).
"""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from backend.main import app
from backend.models import Team, User
from backend.models.team import TeamInvite
from backend.services import team_invite_service, team_service
from backend.utils.auth import create_access_token, get_password_hash


@pytest.fixture
def client(db_session):
    return TestClient(app)


def _user(db, uid):
    u = User(
        id=uid,
        email=f"{uid}@example.com",
        hashed_password=get_password_hash("Password123!"),  # pragma: allowlist secret
        full_name=f"Name {uid}",
        is_active=True,
        email_verified=True,
    )
    db.add(u)
    db.commit()
    db.refresh(u)
    return u


def _hdr(uid):
    return {"Authorization": f"Bearer {create_access_token(data={'sub': uid})}"}


def _invite(client, owner_id, email, role="editor"):
    return client.post(
        "/api/teams/invites", json={"email": email, "role": role}, headers=_hdr(owner_id)
    )


def _accept(client, uid, invite_id, **body):
    return client.post(f"/api/teams/invites/{invite_id}/accept", json=body, headers=_hdr(uid))


# ── disband consent ─────────────────────────────────────────────────────────────


def _member_who_becomes_sole_owner(client, db):
    """B joins A's team as editor and is invited elsewhere; then B is made owner and A
    leaves, so B is now alone in the team. Returns (b, b_team_id, invite_id)."""
    a = _user(db, "rv-a")
    b = _user(db, "rv-b")
    other_owner = _user(db, "rv-x")
    team = team_service.create_team(db, a, "Shared")
    team_service._add_member(db, team.id, b, "editor")
    target = team_service.create_team(db, other_owner, "Target")
    inv = _invite(client, other_owner.id, b.email).json()["invite"]
    assert target.id
    # the dialog is opened now: B is an editor, so it warns only about leaving
    team_service.transfer_ownership(db, team.id, a.id, b.id)
    team_service.remove_member(db, team.id, a.id)
    return b, team.id, inv["id"]


def test_accept_refuses_to_disband_a_team_the_dialog_did_not_warn_about(client, db_session):
    b, team_id, invite_id = _member_who_becomes_sole_owner(client, db_session)
    r = _accept(client, b.id, invite_id, expected_team_id=team_id, expected_disband=False)
    assert r.status_code == 409, r.text
    assert "disband" in r.json()["detail"].lower()
    db_session.expire_all()
    assert db_session.get(Team, team_id) is not None
    assert team_service.user_team_id(db_session, b.id) == team_id


def test_accept_disbands_when_the_dialog_warned_about_it(client, db_session):
    b, team_id, invite_id = _member_who_becomes_sole_owner(client, db_session)
    r = _accept(client, b.id, invite_id, expected_team_id=team_id, expected_disband=True)
    assert r.status_code == 200, r.text
    db_session.expire_all()
    assert db_session.get(Team, team_id) is None


def test_accept_refuses_when_a_warned_disband_would_no_longer_happen(client, db_session):
    owner = _user(db_session, "rv-o")
    solo = _user(db_session, "rv-s")
    team_service.create_team(db_session, owner, "Target")
    own = team_service.ensure_personal_team(db_session, solo)
    inv = _invite(client, owner.id, solo.email).json()["invite"]
    # warned "accepting disbands your team", but a teammate joined meanwhile
    team_service._add_member(db_session, own.id, _user(db_session, "rv-t"), "editor")
    r = _accept(client, solo.id, inv["id"], expected_team_id=own.id, expected_disband=True)
    assert r.status_code == 409, r.text


def test_disbanding_needs_explicit_consent_even_without_a_body(client, db_session):
    # an older dashboard (or any client) that sends no flag can't delete a team
    owner = _user(db_session, "rv-o2")
    solo = _user(db_session, "rv-s2")
    team_service.create_team(db_session, owner, "Target")
    own = team_service.ensure_personal_team(db_session, solo)
    inv = _invite(client, owner.id, solo.email).json()["invite"]
    r = client.post(f"/api/teams/invites/{inv['id']}/accept", headers=_hdr(solo.id))
    assert r.status_code == 409, r.text
    db_session.expire_all()
    assert db_session.get(Team, own.id) is not None
    with pytest.raises(team_invite_service.InviteConflict):
        team_invite_service.accept(db_session, inv["id"], solo)


def test_a_non_destructive_switch_still_works_without_a_body(client, db_session):
    owner = _user(db_session, "rv-o3")
    editor = _user(db_session, "rv-e3")
    other = _user(db_session, "rv-x3")
    team = team_service.create_team(db_session, owner, "Shared")
    team_service._add_member(db_session, team.id, editor, "editor")
    target = team_service.create_team(db_session, other, "Target")
    inv = _invite(client, other.id, editor.email).json()["invite"]
    r = client.post(f"/api/teams/invites/{inv['id']}/accept", headers=_hdr(editor.id))
    assert r.status_code == 200, r.text
    assert team_service.user_team_id(db_session, editor.id) == target.id


# ── re-invite after expiry: decline must not change the answer ──────────────────


def _expire(db, invite_id):
    row = db.get(TeamInvite, invite_id)
    row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db.commit()


@pytest.mark.parametrize("declined", [False, True])
def test_reinvite_after_expiry_reuses_the_row_whether_or_not_it_was_declined(
    client, db_session, declined
):
    owner = _user(db_session, "rv-m")
    invitee = _user(db_session, "rv-i")
    team = team_service.create_team(db_session, owner, "Acme")
    first = _invite(client, owner.id, invitee.email).json()["invite"]
    if declined:
        client.post(f"/api/teams/invites/{first['id']}/decline", headers=_hdr(invitee.id))
    _expire(db_session, first["id"])
    again = _invite(client, owner.id, invitee.email).json()["invite"]
    assert again["id"] == first["id"]
    assert again["created_at"] == first["created_at"]
    assert again["status"] == "pending"
    assert db_session.query(TeamInvite).filter_by(team_id=team.id).count() == 1


# ── review of b0e4001: disband consent is bound to the reviewed team ────────────


def test_disband_consent_without_the_team_id_is_refused(client, db_session):
    owner = _user(db_session, "rv-o4")
    solo = _user(db_session, "rv-s4")
    team_service.create_team(db_session, owner, "Target")
    own = team_service.ensure_personal_team(db_session, solo)
    inv = _invite(client, owner.id, solo.email).json()["invite"]
    r = _accept(client, solo.id, inv["id"], expected_disband=True)
    assert r.status_code == 409, r.text
    db_session.expire_all()
    assert db_session.get(Team, own.id) is not None
    assert db_session.get(TeamInvite, inv["id"]).status == "pending"


def test_consent_to_disband_team_a_cannot_delete_its_replacement_b(client, db_session):
    owner = _user(db_session, "rv-o5")
    solo = _user(db_session, "rv-s5")
    team_service.create_team(db_session, owner, "Target")
    team_a = team_service.create_team(db_session, solo, "A")
    team_a_id = team_a.id
    inv = _invite(client, owner.id, solo.email).json()["invite"]
    # the dialog was confirmed for A; meanwhile A is deleted and B created elsewhere
    team_service.delete_team(db_session, team_a_id)
    team_b = team_service.create_team(db_session, solo, "B")
    r = _accept(client, solo.id, inv["id"], expected_team_id=team_a_id, expected_disband=True)
    assert r.status_code == 409, r.text
    db_session.expire_all()
    assert db_session.get(Team, team_b.id) is not None
    assert db_session.get(TeamInvite, inv["id"]).status == "pending"
