"""Notifications REST API (NOTIFICATIONS spec §8.4)."""

import base64
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from backend.main import app
from backend.models import Notification, NotificationPreference, User
from backend.services.notifications import EVENT_LABELS, EVENT_TYPES, URGENT
from backend.utils.auth import create_access_token, get_password_hash
from backend.utils.auth_cookies import CSRF_COOKIE, CSRF_HEADER
from tests.helpers.auth_tokens import bearer, login_bearer

_PW = "Zx9!qWmp7Kt#"  # pragma: allowlist secret
BASE = "/api/notifications"
T0 = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)


def _user(db, uid):
    user = User(
        id=uid,
        email=f"{uid}@example.com",
        hashed_password=get_password_hash(_PW),
        full_name=uid,
        is_active=True,
        is_superuser=False,
        email_verified=True,
    )
    db.add(user)
    db.commit()
    return user


def _hdr(uid):
    return bearer(create_access_token(data={"sub": uid}))


def _note(db, uid, n, *, read=False, at=None):
    row = Notification(
        id=f"nt-{uid}-{n:03d}",
        user_id=uid,
        event_type="publish_failed",
        title=f"t{n}",
        body="b",
        link="/calendar",
        dedupe_key=f"k-{uid}-{n}",
        created_at=at or (T0 + timedelta(minutes=n)),
        read_at=T0 if read else None,
    )
    db.add(row)
    db.commit()
    return row


@pytest.fixture
def alice(db_session):
    _user(db_session, "na-alice")
    return _hdr("na-alice")


@pytest.fixture
def bob(db_session):
    _user(db_session, "na-bob")
    return _hdr("na-bob")


def test_list_scoped_newest_first_and_cursor(client, db_session, alice, bob):
    for n in range(5):
        _note(db_session, "na-alice", n)
    _note(db_session, "na-bob", 9)
    first = client.get(BASE, params={"limit": 2}, headers=alice).json()
    assert [i["title"] for i in first["items"]] == ["t4", "t3"]
    assert set(first["items"][0]) == {
        "id", "event_type", "title", "body", "link", "read_at", "created_at",
    }  # fmt: skip
    assert first["next_cursor"]
    second = client.get(
        BASE, params={"limit": 2, "before": first["next_cursor"]}, headers=alice
    ).json()
    assert [i["title"] for i in second["items"]] == ["t2", "t1"]
    third = client.get(
        BASE, params={"limit": 2, "before": second["next_cursor"]}, headers=alice
    ).json()
    assert [i["title"] for i in third["items"]] == ["t0"]
    assert third["next_cursor"] is None


def test_cursor_breaks_ties_by_id_and_rejects_garbage(client, db_session, alice):
    for n in range(3):
        _note(db_session, "na-alice", n, at=T0)
    page = client.get(BASE, params={"limit": 2}, headers=alice).json()
    assert [i["id"] for i in page["items"]] == ["nt-na-alice-002", "nt-na-alice-001"]
    rest = client.get(
        BASE, params={"limit": 2, "before": page["next_cursor"]}, headers=alice
    ).json()
    assert [i["id"] for i in rest["items"]] == ["nt-na-alice-000"]
    for bad in ("!!!", base64.urlsafe_b64encode(b"nopipe").decode(), "a" * 10):
        assert client.get(BASE, params={"before": bad}, headers=alice).status_code == 422


def test_limit_capped_at_100(client, alice):
    assert client.get(BASE, params={"limit": 101}, headers=alice).status_code == 422
    assert client.get(BASE, params={"limit": 0}, headers=alice).status_code == 422
    assert client.get(BASE, params={"limit": 100}, headers=alice).status_code == 200


def test_unread_only_filter(client, db_session, alice):
    _note(db_session, "na-alice", 1, read=True)
    _note(db_session, "na-alice", 2)
    items = client.get(BASE, params={"unread_only": "true"}, headers=alice).json()["items"]
    assert [i["title"] for i in items] == ["t2"]
    assert len(client.get(BASE, headers=alice).json()["items"]) == 2


def test_read_other_users_id_404(client, db_session, alice, bob):
    row = _note(db_session, "na-bob", 1)
    other = client.post(f"{BASE}/{row.id}/read", headers=alice)
    missing = client.post(f"{BASE}/nt-nope/read", headers=alice)
    assert other.status_code == missing.status_code == 404
    assert other.json() == missing.json()
    db_session.refresh(row)
    assert row.read_at is None
    assert client.post(f"{BASE}/{row.id}/read", headers=bob).status_code == 204


def test_mark_read_keeps_original_read_at(client, db_session, alice):
    row = _note(db_session, "na-alice", 1, read=True)
    assert client.post(f"{BASE}/{row.id}/read", headers=alice).status_code == 204
    db_session.refresh(row)
    assert row.read_at.replace(tzinfo=timezone.utc) == T0


def test_read_all_and_unread_count(client, db_session, alice, bob):
    for n in range(3):
        _note(db_session, "na-alice", n)
    _note(db_session, "na-alice", 7, read=True)
    _note(db_session, "na-bob", 1)
    assert client.get(f"{BASE}/unread-count", headers=alice).json() == {"count": 3}
    assert client.post(f"{BASE}/read-all", headers=alice).status_code == 204
    assert client.get(f"{BASE}/unread-count", headers=alice).json() == {"count": 0}
    assert client.get(f"{BASE}/unread-count", headers=bob).json() == {"count": 1}


def test_read_all_with_cookie_auth_needs_csrf(db_session):
    _user(db_session, "na-cookie")
    _note(db_session, "na-cookie", 1)
    https = TestClient(app, base_url="https://testserver")
    login = https.post("/api/auth/login", json={"email": "na-cookie@example.com", "password": _PW})
    assert login.status_code == 200
    assert https.post(f"{BASE}/read-all").status_code == 403
    token = https.cookies.get(CSRF_COOKIE)
    assert https.post(f"{BASE}/read-all", headers={CSRF_HEADER: token}).status_code == 204
    assert https.get(f"{BASE}/unread-count").json() == {"count": 0}
    assert "no-store" in https.get(f"{BASE}/unread-count").headers.get("cache-control", "")


def test_preferences_defaults_match_urgent(client, alice):
    body = client.get(f"{BASE}/preferences", headers=alice).json()
    events = body["events"]
    assert [e["event_type"] for e in events] == list(EVENT_TYPES)
    for e in events:
        assert e["label"] == EVENT_LABELS[e["event_type"]]
        assert e["default"] is (e["event_type"] in URGENT)
        assert e["email_enabled"] is e["default"]


def test_put_preferences_roundtrip(client, db_session, alice):
    resp = client.put(
        f"{BASE}/preferences",
        json={"publish_failed": False, "media_finished": True},
        headers=alice,
    )
    assert resp.status_code == 200
    by = {e["event_type"]: e for e in resp.json()["events"]}
    assert by["publish_failed"]["email_enabled"] is False
    assert by["publish_failed"]["default"] is True
    assert by["media_finished"]["email_enabled"] is True
    assert by["credits_low"]["email_enabled"] is True  # untouched default
    assert client.get(f"{BASE}/preferences", headers=alice).json() == resp.json()
    # Second PUT updates the same row rather than adding one.
    client.put(f"{BASE}/preferences", json={"publish_failed": True}, headers=alice)
    rows = db_session.query(NotificationPreference).filter_by(user_id="na-alice").all()
    assert sorted(r.event_type for r in rows) == ["media_finished", "publish_failed"]
    assert {r.event_type: r.email_enabled for r in rows}["publish_failed"] is True


def test_put_unknown_key_422(client, db_session, alice):
    for body in ({"nope": True}, {"publish_failed": "yes"}, {"publish_failed": 1}, [True]):
        assert client.put(f"{BASE}/preferences", json=body, headers=alice).status_code == 422
    # A rejected request writes nothing, even beside a valid key.
    resp = client.put(
        f"{BASE}/preferences", json={"credits_low": False, "nope": True}, headers=alice
    )
    assert resp.status_code == 422
    assert db_session.query(NotificationPreference).count() == 0


def test_all_routes_401_unauthenticated(client):
    for method, path in (
        ("get", BASE),
        ("get", f"{BASE}/unread-count"),
        ("post", f"{BASE}/nt-x/read"),
        ("post", f"{BASE}/read-all"),
        ("get", f"{BASE}/preferences"),
        ("put", f"{BASE}/preferences"),
    ):
        kwargs = {"json": {}} if method == "put" else {}
        assert getattr(client, method)(path, **kwargs).status_code == 401, (method, path)


def test_login_bearer_helper_works(client, db_session):
    _user(db_session, "na-login")
    assert (
        client.get(BASE, headers=login_bearer(client, "na-login@example.com", _PW)).status_code
        == 200
    )


def test_cursor_pages_rows_with_whole_second_timestamps(client, db_session, alice):
    """SQLite's CURRENT_TIMESTAMP default stores no fraction; paging must not repeat rows."""
    from sqlalchemy import text

    for n in range(4):
        db_session.execute(
            text(
                "INSERT INTO notifications (id, user_id, event_type, title, body, link,"
                " dedupe_key, created_at) VALUES (:id, 'na-alice', 'publish_failed', 't', 'b',"
                " '/x', :k, :ts)"
            ),
            {"id": f"nt-ws-{n}", "k": f"ws{n}", "ts": f"2026-12-20 12:00:0{n // 2}"},
        )
    db_session.commit()
    seen: list[str] = []
    cursor = None
    for _ in range(6):
        params = {"limit": 1, **({"before": cursor} if cursor else {})}
        page = client.get(BASE, params=params, headers=alice).json()
        seen += [i["id"] for i in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert seen == ["nt-ws-3", "nt-ws-2", "nt-ws-1", "nt-ws-0"]


def test_put_preferences_is_an_atomic_upsert(client, db_session, alice):
    """A row inserted after the request started (a racing PUT) is updated, not a 500."""
    db_session.add(
        NotificationPreference(user_id="na-alice", event_type="credits_low", email_enabled=True)
    )
    db_session.commit()
    resp = client.put(
        f"{BASE}/preferences", json={"credits_low": False, "media_failed": True}, headers=alice
    )
    assert resp.status_code == 200
    by = {e["event_type"]: e["email_enabled"] for e in resp.json()["events"]}
    assert by["credits_low"] is False and by["media_failed"] is True


def test_cursor_survives_deleting_the_anchor_row(client, db_session, alice):
    """If the row a cursor points at is deleted, paging neither repeats nor skips rows."""
    from sqlalchemy import text

    for n, name in enumerate("abc"):
        db_session.execute(
            text(
                "INSERT INTO notifications (id, user_id, event_type, title, body, link,"
                " dedupe_key, created_at) VALUES (:id, 'na-alice', 'publish_failed', 't', 'b',"
                " '/x', :k, '2026-12-20 12:00:00')"
            ),
            {"id": f"nt-del-{name}", "k": f"del{n}"},
        )
    db_session.commit()
    page = client.get(BASE, params={"limit": 2}, headers=alice).json()
    assert [i["id"] for i in page["items"]] == ["nt-del-c", "nt-del-b"]
    db_session.execute(text("DELETE FROM notifications WHERE id = 'nt-del-b'"))
    db_session.commit()
    rest = client.get(
        BASE, params={"limit": 2, "before": page["next_cursor"]}, headers=alice
    ).json()
    assert [i["id"] for i in rest["items"]] == ["nt-del-a"]
