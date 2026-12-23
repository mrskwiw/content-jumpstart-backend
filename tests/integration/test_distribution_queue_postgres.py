"""Queue idempotency under real concurrency on Postgres (BUGS #308).

Six requests race one idempotency key into ``schedule_post``; exactly one post may be
created, and every other request either replays it or is told it is in progress. SQLite
serializes the whole database, so this only means something on Postgres: it skips unless
``TEST_POSTGRES_URL`` points at a scratch database with ``backend/schema/schema.sql``
applied (the same switch ``test_request_records_postgres.py`` uses).
"""

import os
import threading
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from backend.models import User
from backend.models.distribution import ScheduledPost
from backend.services import request_records as rr
from backend.services.distribution import orchestrator

PG_URL = os.getenv("TEST_POSTGRES_URL")
needs_postgres = pytest.mark.skipif(
    not PG_URL,
    reason="Needs real Postgres row locking: set TEST_POSTGRES_URL to a scratch database.",
)


@pytest.fixture
def pg():
    engine = create_engine(PG_URL)
    yield sessionmaker(bind=engine, autocommit=False, autoflush=False)
    engine.dispose()


@pytest.fixture
def user_id(pg):
    uid = f"q-pg-{uuid.uuid4().hex[:10]}"
    db = pg()
    db.add(User(id=uid, email=f"{uid}@example.com", hashed_password="x"))
    db.commit()
    db.close()
    yield uid
    db = pg()
    db.execute(text("DELETE FROM request_records WHERE user_id = :u"), {"u": uid})
    db.execute(text("DELETE FROM scheduled_posts WHERE user_id = :u"), {"u": uid})
    db.execute(text("DELETE FROM users WHERE id = :u"), {"u": uid})
    db.commit()
    db.close()


@needs_postgres
def test_one_key_raced_by_many_requests_queues_one_post(pg, user_id):
    when = datetime.now(timezone.utc) + timedelta(days=30)
    barrier = threading.Barrier(6)
    results: list = [None] * 6

    def go(i: int) -> None:
        db = pg()
        try:
            barrier.wait()
            results[i] = orchestrator.schedule_post(
                db, user_id, "stub", "raced", when, idempotency_key="race-key-0001"
            ).id
        except rr.InProgress as e:  # the loser told to retry
            results[i] = e
        finally:
            db.close()

    threads = [threading.Thread(target=go, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)

    db = pg()
    try:
        rows = db.query(ScheduledPost).filter(ScheduledPost.user_id == user_id).all()
    finally:
        db.close()
    assert len(rows) == 1
    ids = {r for r in results if isinstance(r, str)}
    assert ids == {rows[0].id}
    assert all(isinstance(r, (str, rr.InProgress)) for r in results), results
