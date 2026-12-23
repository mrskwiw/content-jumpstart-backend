"""request_records concurrency guarantees, exercised directly on real Postgres (BUGS #289).

``claim`` serializes a user's claims with a row lock, and ``check_duplicate`` refuses
the later of two identical requests. SQLite serializes the whole database, so these
only mean something on Postgres: they skip unless ``TEST_POSTGRES_URL`` points at a
scratch database with ``backend/schema/schema.sql`` applied (the same switch the
image-posts and stale-posting Postgres tests use). The nightly full-suite workflow
provides one.
"""

import os
import threading
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from backend.models import RequestRecord, User
from backend.services import request_records as rr

PG_URL = os.getenv("TEST_POSTGRES_URL")
needs_postgres = pytest.mark.skipif(
    not PG_URL,
    reason=(
        "Needs real Postgres row locking (SQLite serializes the whole database): set "
        "TEST_POSTGRES_URL to a scratch database with backend/schema/schema.sql applied."
    ),
)

SCOPE = "image_posts"


@pytest.fixture
def pg():
    engine = create_engine(PG_URL)
    yield sessionmaker(bind=engine, autocommit=False, autoflush=False)
    engine.dispose()


@pytest.fixture
def user_id(pg):
    """A throwaway user, removed with its records afterwards."""
    uid = f"rr-pg-{uuid.uuid4().hex[:10]}"
    db = pg()
    db.add(User(id=uid, email=f"{uid}@example.com", hashed_password="x"))
    db.commit()
    db.close()
    yield uid
    db = pg()
    db.execute(text("DELETE FROM request_records WHERE user_id = :u"), {"u": uid})
    db.execute(text("DELETE FROM users WHERE id = :u"), {"u": uid})
    db.commit()
    db.close()


def _race(pg, jobs):
    """Run each job(db) in its own thread and session, all released together."""
    barrier = threading.Barrier(len(jobs))
    results = [None] * len(jobs)

    def go(i, job):
        db = pg()
        try:
            barrier.wait()
            results[i] = job(db)
        except Exception as e:  # recorded for the assertions
            results[i] = e
        finally:
            db.close()

    threads = [threading.Thread(target=go, args=(i, j)) for i, j in enumerate(jobs)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    return results


def _rows(pg, user_id):
    db = pg()
    try:
        return db.query(RequestRecord).filter(RequestRecord.user_id == user_id).all()
    finally:
        db.close()


@needs_postgres
@pytest.mark.parametrize("attempt", range(3))
def test_one_key_claimed_by_many_threads_is_won_exactly_once(pg, user_id, attempt):
    def claim(db):
        return rr.claim_attempt(
            db, user_id=user_id, scope=SCOPE, key="shared-key", req_hash="h", result_ref="run-1"
        )

    results = _race(pg, [claim] * 8)
    won = [r for r in results if isinstance(r, tuple)]
    refused = [r for r in results if isinstance(r, rr.InProgress)]
    assert len(won) == 1, results
    assert len(refused) == 7, results
    rows = _rows(pg, user_id)
    assert len(rows) == 1 and rows[0].status == rr.IN_PROGRESS


@needs_postgres
@pytest.mark.parametrize("attempt", range(3))
def test_identical_requests_under_two_keys_only_the_later_claimer_is_refused(pg, user_id, attempt):
    def request(key):
        def run(db):
            rr.claim(
                db, user_id=user_id, scope=SCOPE, key=key, req_hash="same", result_ref=f"run-{key}"
            )
            rr.check_duplicate(db, user_id=user_id, scope=SCOPE, req_hash="same", exclude_key=key)
            return key

        return run

    results = _race(pg, [request("tab-one"), request("tab-two")])
    proceeded = [r for r in results if isinstance(r, str)]
    refused = [r for r in results if isinstance(r, rr.Duplicate)]
    assert len(proceeded) == 1 and len(refused) == 1, results
    # The one refused is pointed at the one that went ahead, never at itself.
    assert refused[0].result_ref == f"run-{proceeded[0]}"


@needs_postgres
def test_a_stale_attempt_cannot_complete_a_newer_claim(pg, user_id):
    db = pg()
    try:
        _, first = rr.claim_attempt(db, user_id=user_id, scope=SCOPE, key="k-stale", req_hash="h")
        rr.fail(db, rr.record_id(user_id, SCOPE, "k-stale"), attempt=first)
        _, second = rr.claim_attempt(db, user_id=user_id, scope=SCOPE, key="k-stale", req_hash="h")
        assert second != first
        with pytest.raises(rr.ClaimLost):
            rr.complete(db, rr.record_id(user_id, SCOPE, "k-stale"), "run-x", attempt=first)
        db.rollback()
        rr.complete(db, rr.record_id(user_id, SCOPE, "k-stale"), "run-x", attempt=second)
        db.commit()
    finally:
        db.close()
    assert _rows(pg, user_id)[0].status == rr.COMPLETED
