"""notify() — in-app alert + email outbox, never raises (NOTIFICATIONS spec §8.2)."""

import logging
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base
from backend.models import Client, Notification, NotificationEmailOutbox, NotificationPreference
from backend.models import User
from backend.services.notifications import (
    EVENT_LABELS,
    EVENT_TYPES,
    URGENT,
    email_enabled,
    notify,
)


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()
    Base.metadata.drop_all(engine)


def _user(db, uid="u1", *, verified=True, active=True, deleted=False):
    u = User(
        id=uid,
        email=f"{uid}@example.com",
        hashed_password="x",
        is_active=active,
        email_verified=verified,
        is_deleted=deleted,
    )
    db.add(u)
    db.commit()
    return u


def _send(db, event="publish_failed", key="k1", uid="u1"):
    return notify(db, user_id=uid, event_type=event, dedupe_key=key, title="T", body="B", link="/x")


def test_constants():
    assert len(EVENT_TYPES) == 9 and set(EVENT_LABELS) == set(EVENT_TYPES)
    assert URGENT == {"publish_failed", "publish_outcome_unknown", "credits_low"}
    assert EVENT_LABELS["publish_outcome_unknown"] == "A post may not have gone out"


def test_notify_urgent_writes_row_and_outbox(db):
    _user(db)
    n = _send(db)
    assert n is not None and n.title == "T" and n.link == "/x"
    box = db.query(NotificationEmailOutbox).one()
    assert box.notification_id == n.id
    assert (box.status, box.attempts, box.to_email) == ("pending", 0, "u1@example.com")
    assert box.next_attempt_at is not None


def test_notify_non_urgent_no_outbox(db):
    _user(db)
    assert _send(db, "publish_succeeded") is not None
    assert db.query(Notification).count() == 1
    assert db.query(NotificationEmailOutbox).count() == 0


def test_notify_email_off_pref_no_outbox(db):
    _user(db)
    db.add(NotificationPreference(user_id="u1", event_type="publish_failed", email_enabled=False))
    db.commit()
    assert _send(db) is not None
    assert db.query(NotificationEmailOutbox).count() == 0


def test_notify_email_on_pref_for_non_urgent(db):
    _user(db)
    db.add(NotificationPreference(user_id="u1", event_type="publish_succeeded", email_enabled=True))
    db.commit()
    assert email_enabled(db, "u1", "publish_succeeded") is True
    _send(db, "publish_succeeded")
    assert db.query(NotificationEmailOutbox).count() == 1


@pytest.mark.parametrize("kw", [dict(verified=False), dict(active=False), dict(deleted=True)])
def test_notify_unverified_or_inactive_no_outbox(db, kw):
    _user(db, **kw)
    assert _send(db) is not None  # the in-app alert is still written
    assert db.query(Notification).count() == 1
    assert db.query(NotificationEmailOutbox).count() == 0


def test_notify_same_dedupe_key_noop(db):
    _user(db)
    assert _send(db) is not None
    assert _send(db) is None
    assert db.query(Notification).count() == 1
    assert db.query(NotificationEmailOutbox).count() == 1
    # the session is still usable after the clash
    assert _send(db, key="k2") is not None


def test_notify_same_key_different_user_ok(db):
    _user(db, "u1")
    _user(db, "u2")
    assert _send(db, uid="u1") is not None and _send(db, uid="u2") is not None


def test_notify_db_error_swallowed_and_logged(db, caplog):
    _user(db)
    db.add(Client(id="c-kept", name="Kept", user_id="u1"))
    db.commit()
    with patch.object(db, "add", side_effect=RuntimeError("boom")):
        with caplog.at_level(logging.ERROR):
            assert _send(db) is None
    assert any(r.levelno == logging.ERROR for r in caplog.records)
    assert db.query(Client).filter_by(id="c-kept").count() == 1
    assert db.query(Notification).count() == 0
    # session still usable
    assert _send(db, key="after") is not None


def test_notify_commit_failure_swallowed(db, caplog):
    _user(db)
    with patch.object(db, "commit", side_effect=RuntimeError("down")):
        with caplog.at_level(logging.ERROR):
            assert _send(db) is None
    assert any(r.levelno == logging.ERROR for r in caplog.records)
    assert _send(db, key="after") is not None


def test_notify_non_dedupe_integrity_error_logged(db, caplog):
    from sqlalchemy.exc import IntegrityError

    _user(db)
    err = IntegrityError("INSERT", {}, Exception("FOREIGN KEY constraint failed"))
    with patch.object(db, "flush", side_effect=err):
        with caplog.at_level(logging.ERROR):
            assert _send(db) is None
    assert any(r.levelno == logging.ERROR for r in caplog.records)


def test_notify_dedupe_clash_logs_no_error(db, caplog):
    _user(db)
    assert _send(db) is not None
    with caplog.at_level(logging.ERROR):
        assert _send(db) is None
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_notify_rollback_failure_in_commit_handler_swallowed(db, caplog):
    _user(db)
    with (
        patch.object(db, "commit", side_effect=RuntimeError("down")),
        patch.object(db, "rollback", side_effect=RuntimeError("rollback down")),
    ):
        with caplog.at_level(logging.ERROR):
            assert _send(db) is None
    assert any(r.levelno == logging.ERROR for r in caplog.records)
