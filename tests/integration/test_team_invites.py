"""BUGS #320 — pending team invites (spec: docs/spec-team-invites.md v1.0; v1.1 changes in
test_team_invites_fix1.py).

Inviting never reveals whether an address is registered: every valid invite answers
``202 {"status": "invited", "invite": {...}}`` and the member list only changes once the
invitee accepts in-app. Covers the manager side (invite / list / revoke, cap, refresh),
the invitee side (mine / accept / decline), the account-privacy rule for accepting
(Decision #213: an accepter's old solo work stays theirs and private), auditing, the
best-effort email task and aware-datetime expiry on SQLite.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from backend.main import app
from backend.middleware.authorization import filter_user_clients, filter_user_projects
from backend.models import Client, Team, User
from backend.models.audit_log import AuditLog
from backend.models.team import ROLE_EDITOR, TeamInvite
from backend.schemas.client import ClientCreate
from backend.schemas.project import ProjectCreate
from backend.services import crud, team_invite_service, team_service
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


def _owner_with_team(db, uid="inv-owner", name="Acme"):
    owner = _user(db, uid)
    team = team_service.create_team(db, owner, name)
    return owner, team


def _invite(client, owner_id, email, role="editor"):
    return client.post(
        "/api/teams/invites", json={"email": email, "role": role}, headers=_hdr(owner_id)
    )


def _member_ids(client, uid):
    team = client.get("/api/teams/me", headers=_hdr(uid)).json()["team"]
    return sorted(m["user_id"] for m in team["members"])


def _mk_client(db, owner):
    return crud.create_client(
        db,
        ClientCreate(
            name=f"C-{owner.id}",
            email=f"c-{owner.id}@example.com",
            business_description="A sufficiently long business description for the client model.",
            ideal_customer="Customers",
            main_problem_solved="Problems",
        ),
        user_id=owner.id,
    )


def _audit(db, action):
    return db.query(AuditLog).filter_by(resource_type="team_invite", action=action).all()


# ── manager: invite ─────────────────────────────────────────────────────────────


def test_invite_answers_identically_for_every_kind_of_email(client, db_session):
    owner, team = _owner_with_team(db_session)
    _user(db_session, "inv-free")  # registered, team-free
    _invite(client, owner.id, "inv-again@example.com")  # already invited
    before = _member_ids(client, owner.id)

    responses = [
        _invite(client, owner.id, email)
        for email in (
            "inv-free@example.com",  # registered
            "nobody-here@example.com",  # unknown
            "inv-again@example.com",  # already invited
        )
    ]
    assert {r.status_code for r in responses} == {202}
    shapes = {(tuple(sorted(r.json())), tuple(sorted(r.json()["invite"]))) for r in responses}
    assert len(shapes) == 1
    for r in responses:
        assert r.json()["status"] == "invited"
        assert r.json()["invite"]["role"] == "editor"
        assert r.json()["invite"]["status"] == "pending"
    # the invite echoes what was typed (normalised), nothing about the account
    assert responses[0].json()["invite"]["email"] == "inv-free@example.com"
    # nobody joined: the member list is unchanged
    assert _member_ids(client, owner.id) == before


def test_inviting_a_member_of_your_own_team_is_409_already_a_member(client, db_session):
    """issue-049: only an address already on the inviter's own team is told so; no invite row."""
    owner, team = _owner_with_team(db_session)
    member = _user(db_session, "inv-member", email="Inv-Member@example.com")
    team_service._add_member(db_session, team.id, member, ROLE_EDITOR)
    r = _invite(client, owner.id, "  inv-member@EXAMPLE.com".strip())
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == "Already a member"
    assert db_session.query(TeamInvite).filter_by(team_id=team.id).count() == 0
    # the owner's own address too
    assert _invite(client, owner.id, owner.email).status_code == 409


def test_member_of_another_team_still_gets_the_neutral_202(client, db_session):
    """#320: an address on someone else's team is indistinguishable from an unknown one."""
    owner, _team = _owner_with_team(db_session)
    other_owner, other_team = _owner_with_team(db_session, uid="inv-other", name="Other")
    elsewhere = _user(db_session, "inv-elsewhere")
    team_service._add_member(db_session, other_team.id, elsewhere, ROLE_EDITOR)
    for email in (elsewhere.email, "nobody-at-all@example.com"):
        r = _invite(client, owner.id, email)
        assert r.status_code == 202, r.text
        assert r.json()["status"] == "invited"


def test_members_alias_has_the_new_behaviour(client, db_session):
    owner, _ = _owner_with_team(db_session)
    free = _user(db_session, "inv-alias")
    before = _member_ids(client, owner.id)
    r = client.post(
        "/api/teams/members",
        json={"email": free.email, "role": "viewer"},
        headers=_hdr(owner.id),
    )
    assert r.status_code == 202, r.text
    assert r.json()["status"] == "invited"
    assert _member_ids(client, owner.id) == before
    assert team_service.get_membership(db_session, free.id) is None


def test_invite_normalises_email(client, db_session):
    owner, team = _owner_with_team(db_session)
    r = _invite(client, owner.id, "  Mixed.Case@Example.COM ")
    # EmailStr rejects surrounding whitespace in some versions; accept either answer
    # but when accepted, the stored address must be normalised.
    if r.status_code == 202:
        assert r.json()["invite"]["email"] == "mixed.case@example.com"
    r = _invite(client, owner.id, "Mixed.Case@Example.COM")
    assert r.status_code == 202
    assert r.json()["invite"]["email"] == "mixed.case@example.com"
    rows = db_session.query(TeamInvite).filter_by(team_id=team.id).all()
    assert [row.email for row in rows] == ["mixed.case@example.com"]


@pytest.mark.parametrize("role", ["owner", "godmode", ""])
def test_invalid_role_is_400(client, db_session, role):
    owner, _ = _owner_with_team(db_session)
    _user(db_session, "inv-bad")
    for email in ("inv-bad@example.com", "unknown-bad@example.com"):
        r = _invite(client, owner.id, email, role=role)
        assert r.status_code == 400
    assert db_session.query(TeamInvite).count() == 0


def test_non_manager_cannot_invite(client, db_session):
    owner, team = _owner_with_team(db_session)
    viewer = _user(db_session, "inv-viewer")
    team_service._add_member(db_session, team.id, viewer, "viewer")
    assert _invite(client, viewer.id, "x@example.com").status_code == 403
    solo = _user(db_session, "inv-solo")
    assert _invite(client, solo.id, "x@example.com").status_code == 404


def test_reinvite_refreshes_the_existing_row(client, db_session):
    owner, team = _owner_with_team(db_session)
    first = _invite(client, owner.id, "again@example.com", role="viewer").json()["invite"]
    row = db_session.query(TeamInvite).one()
    row.expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
    db_session.commit()

    second = _invite(client, owner.id, "AGAIN@example.com", role="admin").json()["invite"]
    db_session.expire_all()
    rows = db_session.query(TeamInvite).filter_by(team_id=team.id).all()
    assert len(rows) == 1
    assert second["id"] == first["id"]
    assert rows[0].role == "admin"
    expires = team_invite_service.as_utc(rows[0].expires_at)
    assert expires > datetime.now(timezone.utc) + timedelta(days=6, hours=23)


def test_pending_cap(client, db_session, monkeypatch):
    monkeypatch.setattr(team_invite_service, "MAX_PENDING_PER_TEAM", 3)
    owner, _ = _owner_with_team(db_session)
    for i in range(3):
        assert _invite(client, owner.id, f"cap{i}@example.com").status_code == 202
    r = _invite(client, owner.id, "cap-over@example.com")
    assert r.status_code == 409
    # refreshing an invite already on the list is not a new pending row
    assert _invite(client, owner.id, "cap1@example.com").status_code == 202
    # a revoked one frees a slot
    inv = client.get("/api/teams/invites", headers=_hdr(owner.id)).json()["invites"][0]
    client.delete(f"/api/teams/invites/{inv['id']}", headers=_hdr(owner.id))
    assert _invite(client, owner.id, "cap-over@example.com").status_code == 202


def test_invite_queues_the_email_with_the_right_arguments(
    client, db_session, mock_background_tasks
):
    from backend.routers import teams as teams_router

    owner, team = _owner_with_team(db_session)
    r = _invite(client, owner.id, "Mail.Me@example.com", role="admin")
    assert r.status_code == 202
    calls = [
        c
        for c in mock_background_tasks.call_args_list
        if c.args and c.args[0] is teams_router._send_team_invite_email
    ]
    assert len(calls) == 1
    kwargs = calls[0].kwargs
    assert kwargs["to_email"] == "mail.me@example.com"
    assert kwargs["inviter_name"] == "Name inv-owner"
    assert kwargs["team_name"] == "Acme"
    assert kwargs["role"] == "admin"
    assert isinstance(kwargs["expires_at"], datetime)


# ── manager: list + revoke ──────────────────────────────────────────────────────


def test_list_pending_invites(client, db_session):
    owner, _ = _owner_with_team(db_session)
    _invite(client, owner.id, "list-a@example.com", role="viewer")
    _invite(client, owner.id, "list-b@example.com", role="admin")
    r = client.get("/api/teams/invites", headers=_hdr(owner.id))
    assert r.status_code == 200
    invites = r.json()["invites"]
    assert sorted(i["email"] for i in invites) == ["list-a@example.com", "list-b@example.com"]
    for i in invites:
        assert set(i) >= {"id", "email", "role", "invited_by", "created_at", "expires_at"}
        assert i["invited_by"] == "Name inv-owner"
        # aware UTC on the wire, even though SQLite hands back naive values
        assert i["expires_at"].endswith(("Z", "+00:00"))


def test_list_requires_manager(client, db_session):
    owner, team = _owner_with_team(db_session)
    viewer = _user(db_session, "inv-lv")
    team_service._add_member(db_session, team.id, viewer, "viewer")
    assert client.get("/api/teams/invites", headers=_hdr(viewer.id)).status_code == 403


def test_revoke_own_team_and_404_for_another_team(client, db_session):
    owner, _ = _owner_with_team(db_session)
    other_owner, _ = _owner_with_team(db_session, "inv-other", "Other")
    mine = _invite(client, owner.id, "rv@example.com").json()["invite"]
    theirs = _invite(client, other_owner.id, "rv@example.com").json()["invite"]

    assert (
        client.delete(f"/api/teams/invites/{theirs['id']}", headers=_hdr(owner.id)).status_code
        == 404
    )
    assert client.delete("/api/teams/invites/tinv-nope", headers=_hdr(owner.id)).status_code == 404
    r = client.delete(f"/api/teams/invites/{mine['id']}", headers=_hdr(owner.id))
    assert r.status_code == 200, r.text
    db_session.expire_all()
    assert db_session.get(TeamInvite, mine["id"]).status == "revoked"
    assert db_session.get(TeamInvite, theirs["id"]).status == "pending"
    assert client.get("/api/teams/invites", headers=_hdr(owner.id)).json()["invites"] == []
    # revoking twice is a 404 (it is no longer pending)
    assert (
        client.delete(f"/api/teams/invites/{mine['id']}", headers=_hdr(owner.id)).status_code == 404
    )


# ── invitee: mine ───────────────────────────────────────────────────────────────


def test_mine_matches_email_case_insensitively(client, db_session):
    owner, _ = _owner_with_team(db_session)
    invitee = _user(db_session, "inv-case", email="Case.User@Example.com")
    _invite(client, owner.id, "case.user@EXAMPLE.com", role="viewer")
    _invite(client, owner.id, "someone-else@example.com")
    r = client.get("/api/teams/invites/mine", headers=_hdr(invitee.id))
    assert r.status_code == 200
    mine = r.json()["invites"]
    assert len(mine) == 1
    assert mine[0]["team_name"] == "Acme"
    assert mine[0]["role"] == "viewer"
    assert mine[0]["invited_by"] == "Name inv-owner"
    assert set(mine[0]) >= {"id", "team_name", "role", "invited_by", "expires_at"}


def test_mine_hides_expired_revoked_and_declined(client, db_session):
    owner, team = _owner_with_team(db_session)
    invitee = _user(db_session, "inv-hide")
    inv = _invite(client, owner.id, invitee.email).json()["invite"]
    row = db_session.get(TeamInvite, inv["id"])
    row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db_session.commit()
    assert client.get("/api/teams/invites/mine", headers=_hdr(invitee.id)).json()["invites"] == []
    # nor does the manager list show it
    assert client.get("/api/teams/invites", headers=_hdr(owner.id)).json()["invites"] == []


# ── invitee: accept ─────────────────────────────────────────────────────────────


def test_accept_from_a_solo_personal_team_keeps_old_work_private(client, db_session):
    owner, team = _owner_with_team(db_session)
    teammate = _user(db_session, "inv-tm")
    team_service._add_member(db_session, team.id, teammate, ROLE_EDITOR)

    invitee = _user(db_session, "inv-acc")
    old_team = team_service.ensure_personal_team(db_session, invitee)
    old_client = _mk_client(db_session, invitee)
    old_project = crud.create_project(
        db_session,
        ProjectCreate(name="Old", client_id=old_client.id, num_posts=30),
        user_id=invitee.id,
    )
    assert old_client.team_id == old_team.id
    old_team_id = old_team.id

    inv = _invite(client, owner.id, invitee.email, role="editor").json()["invite"]
    r = client.post(
        f"/api/teams/invites/{inv['id']}/accept",
        json={"expected_team_id": old_team.id, "expected_disband": True},
        headers=_hdr(invitee.id),
    )
    assert r.status_code == 200, r.text

    db_session.expire_all()
    # the old (solo) team is gone and the invitee is an editor of the new team
    assert db_session.get(Team, old_team_id) is None
    m = team_service.get_membership(db_session, invitee.id)
    assert m is not None and m.team_id == team.id and m.role == "editor"
    assert db_session.get(TeamInvite, inv["id"]).status == "accepted"
    assert db_session.get(TeamInvite, inv["id"]).responded_at is not None
    # their old resources are still theirs, and private
    c = db_session.get(Client, old_client.id)
    assert c.team_id is None and c.user_id == invitee.id
    assert old_client.id in {x.id for x in filter_user_clients(db_session, invitee).all()}
    assert old_project.id in {x.id for x in filter_user_projects(db_session, invitee).all()}
    for colleague in (owner, teammate):
        assert old_client.id not in {x.id for x in filter_user_clients(db_session, colleague).all()}
        assert old_project.id not in {
            x.id for x in filter_user_projects(db_session, colleague).all()
        }
    # through the API too: a teammate gets 403/404 on the invitee's old client
    assert client.get(f"/api/clients/{old_client.id}", headers=_hdr(teammate.id)).status_code in (
        403,
        404,
    )
    assert client.get(f"/api/clients/{old_client.id}", headers=_hdr(invitee.id)).status_code == 200
    # and the member list now shows them
    assert invitee.id in _member_ids(client, owner.id)


def test_accept_from_no_team_and_from_a_non_owner_membership(client, db_session):
    owner, team = _owner_with_team(db_session)
    solo = _user(db_session, "inv-nt")
    inv = _invite(client, owner.id, solo.email, role="viewer").json()["invite"]
    assert (
        client.post(f"/api/teams/invites/{inv['id']}/accept", headers=_hdr(solo.id)).status_code
        == 200
    )
    assert team_service.user_team_id(db_session, solo.id) == team.id

    other_owner, other_team = _owner_with_team(db_session, "inv-o2", "Other")
    mover = _user(db_session, "inv-mover")
    team_service._add_member(db_session, other_team.id, mover, "admin")
    inv2 = _invite(client, owner.id, mover.email).json()["invite"]
    assert (
        client.post(f"/api/teams/invites/{inv2['id']}/accept", headers=_hdr(mover.id)).status_code
        == 200
    )
    db_session.expire_all()
    assert team_service.user_team_id(db_session, mover.id) == team.id
    assert db_session.get(Team, other_team.id) is not None  # their old team carries on


def test_accept_invalidates_resource_caches(client, db_session, monkeypatch):
    import backend.services.crud as crud_mod

    owner, _ = _owner_with_team(db_session)
    invitee = _user(db_session, "inv-cache")
    own = team_service.ensure_personal_team(db_session, invitee)
    inv = _invite(client, owner.id, invitee.email).json()["invite"]
    calls = []
    monkeypatch.setattr(crud_mod, "invalidate_related_caches", lambda *a, **k: calls.append(a))
    assert (
        client.post(
            f"/api/teams/invites/{inv['id']}/accept",
            json={"expected_team_id": own.id, "expected_disband": True},
            headers=_hdr(invitee.id),
        ).status_code
        == 200
    )
    assert calls


def test_owner_of_a_team_with_other_members_gets_409(client, db_session):
    owner, _ = _owner_with_team(db_session)
    busy, busy_team = _owner_with_team(db_session, "inv-busy", "Busy")
    helper = _user(db_session, "inv-helper")
    team_service._add_member(db_session, busy_team.id, helper, "viewer")
    inv = _invite(client, owner.id, busy.email).json()["invite"]
    r = client.post(f"/api/teams/invites/{inv['id']}/accept", headers=_hdr(busy.id))
    assert r.status_code == 409
    assert r.json()["detail"] == "Transfer ownership of your current team first"
    db_session.expire_all()
    assert team_service.user_team_id(db_session, busy.id) == busy_team.id
    assert db_session.get(TeamInvite, inv["id"]).status == "pending"


def test_accept_is_404_for_expired_revoked_and_wrong_user(client, db_session):
    owner, _ = _owner_with_team(db_session)
    invitee = _user(db_session, "inv-404")
    stranger = _user(db_session, "inv-stranger")

    expired = _invite(client, owner.id, invitee.email).json()["invite"]
    row = db_session.get(TeamInvite, expired["id"])
    row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
    db_session.commit()
    assert (
        client.post(
            f"/api/teams/invites/{expired['id']}/accept", headers=_hdr(invitee.id)
        ).status_code
        == 404
    )

    other = _invite(client, owner.id, "someone@example.com").json()["invite"]
    assert (
        client.post(
            f"/api/teams/invites/{other['id']}/accept", headers=_hdr(stranger.id)
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/teams/invites/{other['id']}/decline", headers=_hdr(stranger.id)
        ).status_code
        == 404
    )

    revoked = _invite(client, owner.id, "inv-stranger@example.com").json()["invite"]
    client.delete(f"/api/teams/invites/{revoked['id']}", headers=_hdr(owner.id))
    assert (
        client.post(
            f"/api/teams/invites/{revoked['id']}/accept", headers=_hdr(stranger.id)
        ).status_code
        == 404
    )
    assert (
        client.post("/api/teams/invites/tinv-missing/accept", headers=_hdr(stranger.id)).status_code
        == 404
    )
    assert team_service.get_membership(db_session, stranger.id) is None
    assert team_service.get_membership(db_session, invitee.id) is None


def test_accept_is_403_for_unverified_email_when_gate_on(client, db_session, monkeypatch):
    from backend.config import settings

    owner, _ = _owner_with_team(db_session)
    invitee = _user(db_session, "inv-unv", verified=False)
    inv = _invite(client, owner.id, invitee.email).json()["invite"]
    monkeypatch.setattr(settings, "REQUIRE_EMAIL_VERIFICATION", True)
    r = client.post(f"/api/teams/invites/{inv['id']}/accept", headers=_hdr(invitee.id))
    assert r.status_code == 403
    assert team_service.get_membership(db_session, invitee.id) is None


def test_service_refuses_unverified_accept_when_gate_on(db_session, monkeypatch):
    """Defence in depth: the service checks the gate itself, not only the auth dependency."""
    from backend.config import settings

    owner, team = _owner_with_team(db_session)
    invitee = _user(db_session, "inv-unv2", verified=False)
    inv = team_invite_service.create_or_refresh(db_session, team.id, invitee.email, "viewer", owner)
    monkeypatch.setattr(settings, "REQUIRE_EMAIL_VERIFICATION", True)
    with pytest.raises(team_invite_service.InviteForbidden):
        team_invite_service.accept(db_session, inv.id, invitee)


def test_accept_when_already_on_that_team_is_409(client, db_session):
    owner, team = _owner_with_team(db_session)
    member = _user(db_session, "inv-already")
    inv = _invite(client, owner.id, member.email, role="admin").json()["invite"]
    team_service._add_member(db_session, team.id, member, "viewer")
    r = client.post(f"/api/teams/invites/{inv['id']}/accept", headers=_hdr(member.id))
    assert r.status_code == 409
    assert team_service.user_role(db_session, member.id) == "viewer"


# ── invitee: decline ────────────────────────────────────────────────────────────


def test_decline(client, db_session):
    owner, _ = _owner_with_team(db_session)
    invitee = _user(db_session, "inv-dec")
    inv = _invite(client, owner.id, invitee.email).json()["invite"]
    r = client.post(f"/api/teams/invites/{inv['id']}/decline", headers=_hdr(invitee.id))
    assert r.status_code == 200, r.text
    db_session.expire_all()
    row = db_session.get(TeamInvite, inv["id"])
    assert row.status == "declined" and row.responded_at is not None
    assert team_service.get_membership(db_session, invitee.id) is None
    assert client.get("/api/teams/invites/mine", headers=_hdr(invitee.id)).json()["invites"] == []
    # a declined invite can't then be accepted
    assert (
        client.post(f"/api/teams/invites/{inv['id']}/accept", headers=_hdr(invitee.id)).status_code
        == 404
    )


# ── auditing ────────────────────────────────────────────────────────────────────


def test_every_action_is_audited(client, db_session):
    owner, _ = _owner_with_team(db_session)
    a = _user(db_session, "inv-aud-a")
    b = _user(db_session, "inv-aud-b")
    inv_a = _invite(client, owner.id, a.email).json()["invite"]
    inv_b = _invite(client, owner.id, b.email).json()["invite"]
    inv_c = _invite(client, owner.id, "c-aud@example.com").json()["invite"]
    client.delete(f"/api/teams/invites/{inv_c['id']}", headers=_hdr(owner.id))
    client.post(f"/api/teams/invites/{inv_a['id']}/accept", headers=_hdr(a.id))
    client.post(f"/api/teams/invites/{inv_b['id']}/decline", headers=_hdr(b.id))
    db_session.expire_all()
    assert len(_audit(db_session, "Invited to team")) == 3
    assert [r.resource_id for r in _audit(db_session, "Revoked team invite")] == [inv_c["id"]]
    accepted = _audit(db_session, "Accepted team invite")
    assert [(r.resource_id, r.user_id) for r in accepted] == [(inv_a["id"], a.id)]
    declined = _audit(db_session, "Declined team invite")
    assert [(r.resource_id, r.user_id) for r in declined] == [(inv_b["id"], b.id)]
    # the typed address is not copied into the audit trail
    for row in db_session.query(AuditLog).filter_by(resource_type="team_invite").all():
        assert "c-aud@example.com" not in (row.resource_name or "") + (row.details or "")


# ── email task ──────────────────────────────────────────────────────────────────


def test_email_task_calls_send_team_invite(monkeypatch):
    from backend.routers import teams as teams_router

    fake = MagicMock()
    fake.can_deliver.return_value = True
    monkeypatch.setattr("agent.email_system.EmailSystem", lambda: fake)
    monkeypatch.setenv("FRONTEND_URL", "https://app.example.test/")
    expires = datetime(2026, 12, 30, 15, 0, tzinfo=timezone.utc)
    teams_router._send_team_invite_email(
        to_email="x@example.com",
        inviter_name="Ann",
        team_name="Acme",
        role="editor",
        expires_at=expires,
    )
    fake.send_team_invite.assert_called_once_with(
        to_email="x@example.com",
        inviter_name="Ann",
        team_name="Acme",
        role="editor",
        team_link="https://app.example.test/dashboard/team",
        expires_on="December 30, 2026 at 15:00 (UTC)",
    )


def test_email_task_skips_when_email_is_not_configured(monkeypatch):
    from backend.routers import teams as teams_router

    fake = MagicMock()
    fake.can_deliver.return_value = False
    monkeypatch.setattr("agent.email_system.EmailSystem", lambda: fake)
    teams_router._send_team_invite_email(
        to_email="x@example.com",
        inviter_name="Ann",
        team_name="Acme",
        role="editor",
        expires_at=datetime.now(timezone.utc),
    )
    fake.send_team_invite.assert_not_called()


@pytest.mark.parametrize("where", ["construct", "send"])
def test_email_task_swallows_failures(monkeypatch, where):
    from backend.routers import teams as teams_router

    def boom():
        raise RuntimeError("smtp down")

    if where == "construct":
        monkeypatch.setattr("agent.email_system.EmailSystem", boom)
    else:
        fake = MagicMock()
        fake.can_deliver.return_value = True
        fake.send_team_invite.side_effect = RuntimeError("smtp down")
        monkeypatch.setattr("agent.email_system.EmailSystem", lambda: fake)
    teams_router._send_team_invite_email(
        to_email="x@example.com",
        inviter_name="Ann",
        team_name="Acme",
        role="editor",
        expires_at=datetime.now(timezone.utc),
    )


def test_email_system_team_invite_content(monkeypatch):
    from agent.email_system import EmailSystem, EmailType

    system = EmailSystem()
    sent = []
    monkeypatch.setattr(system, "send_email", lambda msg: sent.append(msg) or (True, None))
    ok, _ = system.send_team_invite(
        to_email="x@example.com",
        inviter_name="Ann",
        team_name="Acme",
        role="editor",
        team_link="https://app.example.test/dashboard/team",
        expires_on="December 30, 2026 (UTC)",
    )
    assert ok
    msg = sent[0]
    assert msg.to_email == "x@example.com"
    assert msg.email_type == EmailType.TEAM_INVITE
    assert "Acme" in msg.subject
    for needle in (
        "Ann",
        "Acme",
        "editor",
        "https://app.example.test/dashboard/team",
        "December 30, 2026 (UTC)",
        "If you don't have an account yet, ask your administrator to create one with this email address.",
    ):
        assert needle in msg.body_text
    assert "token" not in msg.body_text.lower()


def test_email_failure_never_changes_the_response(client, db_session, monkeypatch):
    from backend.routers import teams as teams_router

    def explode(**_kw):
        raise RuntimeError("boom")

    # even if queueing itself blew up synchronously, the caller still gets the generic 202
    monkeypatch.setattr(teams_router, "_send_team_invite_email", explode)
    owner, _ = _owner_with_team(db_session)
    assert _invite(client, owner.id, "z@example.com").status_code == 202


# ── expiry on SQLite (naive storage, aware comparisons) ─────────────────────────


def test_expiry_uses_aware_utc_on_sqlite(db_session):
    owner, team = _owner_with_team(db_session)
    invitee = _user(db_session, "inv-exp")
    inv = team_invite_service.create_or_refresh(db_session, team.id, invitee.email, "viewer", owner)
    assert team_invite_service.as_utc(inv.expires_at).tzinfo is not None
    now = datetime.now(timezone.utc)
    assert [i.id for i in team_invite_service.list_mine(db_session, invitee, now=now)] == [inv.id]
    later = now + timedelta(days=7, minutes=1)
    assert team_invite_service.list_mine(db_session, invitee, now=later) == []
    assert team_invite_service.list_pending(db_session, team.id, now=later) == []
    with pytest.raises(team_invite_service.InviteNotFound):
        team_invite_service.accept(db_session, inv.id, invitee, now=later)
    # a naive "now" is read as UTC, not local time
    naive_later = later.replace(tzinfo=None)
    assert team_invite_service.list_mine(db_session, invitee, now=naive_later) == []


# ── lifecycle interactions ──────────────────────────────────────────────────────


def test_deleting_a_team_removes_its_invites(client, db_session):
    owner, team = _owner_with_team(db_session)
    _invite(client, owner.id, "gone@example.com")
    assert client.delete("/api/teams", headers=_hdr(owner.id)).status_code == 200
    assert db_session.query(TeamInvite).filter_by(team_id=team.id).count() == 0


def test_account_erasure_drops_invites_addressed_to_the_user(db_session):
    from backend.services import account_erasure

    owner, team = _owner_with_team(db_session)
    leaving = _user(db_session, "inv-erase")
    team_invite_service.create_or_refresh(db_session, team.id, leaving.email, "viewer", owner)
    team_invite_service.create_or_refresh(db_session, team.id, "keep@example.com", "viewer", owner)
    account_erasure._erase_one(db_session, leaving)
    assert [i.email for i in db_session.query(TeamInvite).all()] == ["keep@example.com"]


# ── review round 1 (Codex on 02d4112) ───────────────────────────────────────────


def test_removing_a_member_revokes_their_pending_invites(client, db_session):
    """A stale invite must not let a removed member back in without a new decision."""
    owner, team = _owner_with_team(db_session)
    member = _user(db_session, "inv-rm")
    inv = _invite(client, owner.id, member.email, role="admin").json()["invite"]
    team_service._add_member(db_session, team.id, member, "viewer")
    assert (
        client.delete(f"/api/teams/members/{member.id}", headers=_hdr(owner.id)).status_code == 200
    )
    db_session.expire_all()
    assert db_session.get(TeamInvite, inv["id"]).status == "revoked"
    r = client.post(f"/api/teams/invites/{inv['id']}/accept", headers=_hdr(member.id))
    assert r.status_code == 404
    assert team_service.get_membership(db_session, member.id) is None


def test_leaving_a_team_revokes_your_pending_invites_to_it(client, db_session):
    owner, team = _owner_with_team(db_session)
    member = _user(db_session, "inv-leave")
    inv = _invite(client, owner.id, member.email, role="admin").json()["invite"]
    team_service._add_member(db_session, team.id, member, "viewer")
    assert (
        client.delete(f"/api/teams/members/{member.id}", headers=_hdr(member.id)).status_code == 200
    )
    db_session.expire_all()
    assert db_session.get(TeamInvite, inv["id"]).status == "revoked"


def test_service_rechecks_manager_role_under_the_lock(db_session):
    """The router's role check can be stale; the service re-reads it after locking."""
    owner, team = _owner_with_team(db_session)
    demoted = _user(db_session, "inv-demoted")
    team_service._add_member(db_session, team.id, demoted, "admin")
    inv = team_invite_service.create_or_refresh(
        db_session, team.id, "a@example.com", "viewer", demoted
    )
    team_service.change_role(db_session, team.id, demoted.id, "viewer")
    with pytest.raises(team_invite_service.InviteForbidden):
        team_invite_service.create_or_refresh(
            db_session, team.id, "b@example.com", "admin", demoted
        )
    with pytest.raises(team_invite_service.InviteForbidden):
        team_invite_service.revoke(db_session, team.id, inv.id, demoted)
    outsider, _ = _owner_with_team(db_session, "inv-outsider", "Elsewhere")
    with pytest.raises(team_invite_service.InviteForbidden):
        team_invite_service.create_or_refresh(
            db_session, team.id, "c@example.com", "viewer", outsider
        )
    assert db_session.query(TeamInvite).filter_by(team_id=team.id).count() == 1


def test_refreshing_an_expired_invite_respects_the_cap(client, db_session, monkeypatch):
    monkeypatch.setattr(team_invite_service, "MAX_PENDING_PER_TEAM", 2)
    owner, team = _owner_with_team(db_session)
    _invite(client, owner.id, "old@example.com")
    old = db_session.query(TeamInvite).filter_by(email="old@example.com").one()
    old.expires_at = datetime.now(timezone.utc) - timedelta(days=1)
    db_session.commit()
    _invite(client, owner.id, "live1@example.com")
    _invite(client, owner.id, "live2@example.com")
    # at the cap: refreshing a live invite is fine, reviving an expired one is not
    assert _invite(client, owner.id, "live1@example.com").status_code == 202
    assert _invite(client, owner.id, "old@example.com").status_code == 409


def test_leaving_by_accepting_elsewhere_revokes_invites_from_the_old_team(client, db_session):
    owner, team = _owner_with_team(db_session)
    old_owner, old_team = _owner_with_team(db_session, "inv-oldo", "Old")
    mover = _user(db_session, "inv-mv2")
    stale = _invite(client, old_owner.id, mover.email, role="admin").json()["invite"]
    team_service._add_member(db_session, old_team.id, mover, "viewer")
    inv = _invite(client, owner.id, mover.email).json()["invite"]
    assert (
        client.post(f"/api/teams/invites/{inv['id']}/accept", headers=_hdr(mover.id)).status_code
        == 200
    )
    db_session.expire_all()
    assert db_session.get(TeamInvite, stale["id"]).status == "revoked"


# ── review round 3 (Codex on 5127532) ───────────────────────────────────────────


def test_accept_refuses_when_the_role_changed_since_it_was_shown(client, db_session):
    owner, team = _owner_with_team(db_session)
    invitee = _user(db_session, "inv-role")
    inv = _invite(client, owner.id, invitee.email, role="editor").json()["invite"]
    _invite(client, owner.id, invitee.email, role="viewer")  # manager changes it meanwhile
    r = client.post(
        f"/api/teams/invites/{inv['id']}/accept",
        json={"expected_role": "editor"},
        headers=_hdr(invitee.id),
    )
    assert r.status_code == 409
    assert "changed" in r.json()["detail"]
    assert team_service.get_membership(db_session, invitee.id) is None
    r = client.post(
        f"/api/teams/invites/{inv['id']}/accept",
        json={"expected_role": "viewer"},
        headers=_hdr(invitee.id),
    )
    assert r.status_code == 200, r.text
    assert team_service.user_role(db_session, invitee.id) == "viewer"
