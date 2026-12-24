"""QA #335 issue-023 / issue-052: leave-team is audited; team and invite rows carry IP + masked invitee."""

import pytest
from fastapi.testclient import TestClient

from backend.main import app
from backend.models.audit_log import AuditLog
from backend.schemas.audit import AuditLogResponse
from tests.integration.test_team_invites import _hdr, _invite, _owner_with_team, _user


@pytest.fixture
def client(db_session):
    return TestClient(app)


def _rows(db, action):
    db.expire_all()
    return db.query(AuditLog).filter_by(action=action).all()


def _join(db, client, owner, uid):
    member = _user(db, uid)
    inv = _invite(client, owner.id, member.email).json()["invite"]
    client.post(f"/api/teams/invites/{inv['id']}/accept", headers=_hdr(member.id))
    return member


def test_leave_team_is_audited(client, db_session):
    owner, team = _owner_with_team(db_session, "qa-lt-owner")
    member = _join(db_session, client, owner, "qa-lt-member")
    r = client.delete(f"/api/teams/members/{member.id}", headers=_hdr(member.id))
    assert r.status_code == 200
    rows = _rows(db_session, "Left team")
    assert len(rows) == 1
    assert rows[0].user_id == member.id
    assert rows[0].resource_type == "team"
    assert rows[0].resource_id == team.id
    assert rows[0].action_type == "delete"
    assert rows[0].ip_address


def test_manager_removal_is_audited_as_removal(client, db_session):
    owner, _ = _owner_with_team(db_session, "qa-rm-owner")
    member = _join(db_session, client, owner, "qa-rm-member")
    client.delete(f"/api/teams/members/{member.id}", headers=_hdr(owner.id))
    assert _rows(db_session, "Left team") == []
    rows = _rows(db_session, "Removed team member")
    assert [r.user_id for r in rows] == [owner.id]
    assert member.id in (rows[0].details or "")


def test_failed_leave_is_not_audited(client, db_session):
    owner, _ = _owner_with_team(db_session, "qa-ow-owner")
    r = client.delete(f"/api/teams/members/{owner.id}", headers=_hdr(owner.id))
    assert r.status_code == 400
    assert _rows(db_session, "Left team") == []


def test_team_create_and_delete_record_ip(client, db_session):
    owner = _user(db_session, "qa-ip-owner")
    r = client.post("/api/teams", json={"name": "IP Team"}, headers=_hdr(owner.id))
    assert r.status_code == 201
    created = _rows(db_session, "Created team")
    assert len(created) == 1 and created[0].ip_address
    client.delete("/api/teams", headers=_hdr(owner.id))
    deleted = _rows(db_session, "Deleted team")
    assert len(deleted) == 1 and deleted[0].ip_address


def test_invite_rows_show_masked_invitee_only(client, db_session):
    owner, _ = _owner_with_team(db_session, "qa-mk-owner")
    inv = _invite(client, owner.id, "jane.doe@example.com").json()["invite"]
    client.delete(f"/api/teams/invites/{inv['id']}", headers=_hdr(owner.id))
    invited = _rows(db_session, "Invited to team")[0]
    revoked = _rows(db_session, "Revoked team invite")[0]
    assert "invitee=j***@example.com" in invited.details
    assert "invitee=j***@example.com" in revoked.details
    for row in (invited, revoked):
        blob = f"{row.details} {row.resource_name} {row.extra_metadata}"
        assert "jane.doe" not in blob


def test_declined_row_masks_invitee(client, db_session):
    owner, _ = _owner_with_team(db_session, "qa-dc-owner")
    b = _user(db_session, "qa-dc-b", email="bella@example.com")
    inv = _invite(client, owner.id, b.email).json()["invite"]
    client.post(f"/api/teams/invites/{inv['id']}/decline", headers=_hdr(b.id))
    row = _rows(db_session, "Declined team invite")[0]
    assert "invitee=b***@example.com" in row.details
    assert "bella@" not in row.details


def test_resource_label_is_humanized():
    class E:
        id = "x"
        created_at = None
        user_id = "u"
        user_name = "U"
        user_email = "u@example.com"
        action = "Invited to team"
        action_type = "create"
        resource_type = "team_invite"
        resource_name = "Acme"
        details = ""
        ip_address = "1.2.3.4"
        status = "success"
        extra_metadata = None

    assert AuditLogResponse.from_orm_entry(E()).resource == "Team invite: Acme"
    E.resource_name = None
    assert AuditLogResponse.from_orm_entry(E()).resource == "Team invite"
