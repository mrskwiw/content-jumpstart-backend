"""Shared credit pool (Bug #316) concurrency on real Postgres: the pool total is conserved.

A spend for user A draws user B's lots while holding only A's row lock, so an admin
clawback on B (holding B's lock) must not write a stale ``remaining`` back over it. SQLite
serializes the whole database, so the threaded race only means something on Postgres: these
skip unless ``TEST_POSTGRES_URL`` points at a scratch database with
``backend/schema/schema.sql`` applied (the same switch as the other Postgres tests). The
pool spans every lot in the database (other tests leave lots behind), so the assertions
compare the instance pool before and after rather than one user's lots.
"""

import os
import threading
import uuid
from datetime import datetime

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from backend.models import CreditLot, User
from backend.services import credit_lots, credit_service

PG_URL = os.getenv("TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(
    not PG_URL,
    reason=(
        "Needs real Postgres row locking (SQLite serializes the whole database): set "
        "TEST_POSTGRES_URL to a scratch database with backend/schema/schema.sql applied."
    ),
)


@pytest.fixture
def pg():
    engine = create_engine(PG_URL)
    yield sessionmaker(bind=engine, autocommit=False, autoflush=False)
    engine.dispose()


@pytest.fixture
def users(pg):
    """Two throwaway users: A (no lots) and B (one 100-credit lot).

    B's lot is back-dated to be the oldest, so FEFO spends it before any never-expiring lot
    other tests left behind:
    every spend below really does draw B's lot while holding only A's lock.
    """
    tag = uuid.uuid4().hex[:10]
    a, b = f"pool-pg-a-{tag}", f"pool-pg-b-{tag}"
    db = pg()
    for uid in (a, b):
        db.add(User(id=uid, email=f"{uid}@example.com", hashed_password="x", is_active=True))
    db.commit()
    lot = credit_lots.grant(db, b, 100, "topup")
    lot.created_at = datetime(2000, 1, 1)
    db.commit()
    db.close()
    yield a, b
    db = pg()
    for table in ("credit_transactions", "credit_lots"):
        db.execute(text(f"DELETE FROM {table} WHERE user_id IN (:a, :b)"), {"a": a, "b": b})
    db.execute(text("DELETE FROM users WHERE id IN (:a, :b)"), {"a": a, "b": b})
    db.commit()
    db.close()


def _pool(pg):
    db = pg()
    try:
        return credit_service.pool_balance(db)
    finally:
        db.close()


def test_stale_admin_session_cannot_erase_a_pool_spend(pg, users):
    a, b = users
    before = _pool(pg)
    admin = pg()
    held = admin.query(CreditLot).filter_by(user_id=b).all()  # stale copy: remaining=100
    assert held[0].remaining == 100
    spender = pg()
    credit_service.deduct_credits(spender, a, 30, "gen")
    spender.close()
    credit_service.admin_adjust_credits(admin, b, -10, "clawback", "admin-1")
    admin.close()
    assert _pool(pg) == before - 30 - 10  # the stale copy did not undo the spend


def test_concurrent_spends_and_clawbacks_conserve_the_pool(pg, users):
    a, b = users
    before = _pool(pg)
    jobs = [lambda db: credit_service.deduct_credits(db, a, 7, "gen")] * 6 + [
        lambda db: credit_service.admin_adjust_credits(db, b, -5, "clawback", "admin-1")
    ] * 4
    barrier = threading.Barrier(len(jobs))
    errors: list[Exception] = []

    def go(job):
        db = pg()
        try:
            barrier.wait()
            job(db)
        except Exception as e:  # recorded for the assertion
            errors.append(e)
            db.rollback()
        finally:
            db.close()

    threads = [threading.Thread(target=go, args=(j,)) for j in jobs]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert not errors
    assert _pool(pg) == before - 6 * 7 - 4 * 5
