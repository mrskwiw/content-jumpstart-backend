"""Outbox claim under real row locking on Postgres (NOTIFICATIONS spec §8.3).

``claim_outbox`` relies on ``SELECT ... FOR UPDATE SKIP LOCKED`` so two workers never take
the same row. SQLite ignores that clause, so this only means something on Postgres: it
skips unless ``TEST_POSTGRES_URL`` points at a scratch database with
``backend/schema/schema.sql`` applied (the same switch as the other Postgres tests).
"""

import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from backend.config import settings
from backend.models import Notification, NotificationEmailOutbox, User
from backend.services import notification_loop as nl

PG_URL = os.getenv("TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(
    not PG_URL,
    reason=(
        "Needs real Postgres row locking (SQLite ignores SKIP LOCKED): set "
        "TEST_POSTGRES_URL to a scratch database with backend/schema/schema.sql applied."
    ),
)


@pytest.fixture
def pg():
    engine = create_engine(PG_URL)
    yield sessionmaker(bind=engine, autocommit=False, autoflush=False)
    engine.dispose()


@pytest.fixture
def outbox_ids(pg):
    """Three long-overdue pending outbox rows for a throwaway user; removed afterwards."""
    uid = f"ob-pg-{uuid.uuid4().hex[:10]}"
    db = pg()
    db.add(User(id=uid, email=f"{uid}@example.com", hashed_password="x", is_active=True))
    db.commit()
    ids: set[str] = set()
    for i in range(3):
        note = Notification(
            user_id=uid,
            event_type="publish_failed",
            title="t",
            body="b",
            link="/dashboard/calendar",
            dedupe_key=f"{uid}-{i}",
        )
        db.add(note)
        db.flush()
        row = NotificationEmailOutbox(
            notification_id=note.id,
            to_email=f"{uid}@example.com",
            status="pending",
            next_attempt_at=datetime(2000, 1, 1, tzinfo=timezone.utc),
        )
        db.add(row)
        db.flush()
        ids.add(str(row.id))
    db.commit()
    db.close()
    yield ids
    db = pg()
    db.execute(
        text(
            "DELETE FROM notification_email_outbox WHERE notification_id IN "
            "(SELECT id FROM notifications WHERE user_id = :u)"
        ),
        {"u": uid},
    )
    db.execute(text("DELETE FROM notifications WHERE user_id = :u"), {"u": uid})
    db.execute(text("DELETE FROM users WHERE id = :u"), {"u": uid})
    db.commit()
    db.close()


def test_claim_skips_rows_locked_by_another_session(pg, outbox_ids):
    now = datetime.now(timezone.utc)
    s1, s2 = pg(), pg()
    try:
        # Session 1 selects the rows FOR UPDATE and holds the locks (no commit yet).
        rows = nl._select_due(s1, now, 100)
        held = {str(r.id) for r in rows}
        assert outbox_ids <= held

        # Session 2 must skip the locked rows at once rather than wait; a short
        # lock_timeout turns a (wrong) block into a failure instead of a hang.
        s2.execute(text("SET lock_timeout = '2s'"))
        second = {str(r.id) for r in nl.claim_outbox(s2, now, 100)}
        assert second.isdisjoint(held)

        # Session 1 finishes its claim (sending + lease) and commits; session 2 asking
        # again still gets none of those rows.
        lease = now + timedelta(minutes=settings.NOTIFICATION_LEASE_MINUTES)
        for r in rows:
            r.status = "sending"
            r.lease_until = lease
        s1.commit()
        third = {str(r.id) for r in nl.claim_outbox(s2, now, 100)}
        assert third.isdisjoint(held) and third.isdisjoint(second)
    finally:
        s1.rollback()
        s1.close()
        s2.close()
