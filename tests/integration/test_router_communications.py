"""
Client communications log works with real (string) ids (BUGS #270).

Client and user ids are strings (`client-…`, `user-…`), but the router typed them
as `int`, so every real request was rejected with 422 before reaching the
handler, and `created_at: str` could not validate the model's datetime. The
Communications tab and the Send Email dialog on Client Detail never worked.
"""

import pytest

from backend.models import Communication


@pytest.fixture
def client_email(db_session, test_client):
    test_client.email = "client@example.com"
    db_session.commit()
    return test_client


def test_log_list_and_delete_a_communication(client, test_user_headers, test_client, test_user):
    created = client.post(
        "/api/communications",
        json={
            "client_id": test_client.id,
            "type": "call",
            "subject": "Kickoff call",
            "content": "Discussed goals",
            "duration": "30m",
        },
        headers=test_user_headers,
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["client_id"] == test_client.id
    assert body["user_id"] == test_user.id
    assert body["created_at"]  # serialized datetime, not a validation error

    listed = client.get(f"/api/clients/{test_client.id}/communications", headers=test_user_headers)
    assert listed.status_code == 200, listed.text
    assert [c["subject"] for c in listed.json()] == ["Kickoff call"]

    deleted = client.delete(f"/api/communications/{body['id']}", headers=test_user_headers)
    assert deleted.status_code == 204, deleted.text
    after = client.get(f"/api/clients/{test_client.id}/communications", headers=test_user_headers)
    assert after.json() == []


def test_list_rejects_another_users_client(client, test_user_headers, db_session, test_user):
    from backend.models import Client, User

    other = User(
        id="user-other270",
        email="other270@example.com",
        hashed_password="x",
        full_name="Other",
        is_active=True,
    )
    db_session.add(other)
    db_session.add(Client(id="client-other270", user_id=other.id, name="Theirs"))
    db_session.commit()

    resp = client.get("/api/clients/client-other270/communications", headers=test_user_headers)
    assert resp.status_code == 403, resp.text


def test_unknown_client_is_404_not_422(client, test_user_headers):
    resp = client.get("/api/clients/client-doesnotexist/communications", headers=test_user_headers)
    assert resp.status_code == 404, resp.text


def test_send_email_accepts_a_string_client_id(
    client, test_user_headers, client_email, db_session, monkeypatch
):
    from backend.routers import communications as comm_router

    class _FakeEmailSystem:
        def send_email(self, message):
            message.status = "logged"
            return True, "logged for test"

    monkeypatch.setattr(comm_router, "EmailSystem", _FakeEmailSystem)

    resp = client.post(
        f"/api/clients/{client_email.id}/send-email",
        json={"subject": "Your posts", "content": "Attached."},
        headers=test_user_headers,
    )
    assert resp.status_code == 200, resp.text
    comm_id = resp.json()["communication_id"]
    logged = db_session.query(Communication).filter(Communication.id == comm_id).one()
    assert logged.client_id == client_email.id
