"""BUGS #321 on real Postgres: expiring credit lots don't crash balance reads or spends.

``credit_lots.expires_at`` is ``TIMESTAMP WITH TIME ZONE`` in schema.sql, so psycopg2
returns aware datetimes; comparing them with naive ``utcnow()`` raised ``TypeError``.
SQLite stores no time zone, so only Postgres shows it: these skip unless
``TEST_POSTGRES_URL`` points at a scratch database with ``backend/schema/schema.sql``
applied (the same switch as the other Postgres tests). Other tests leave lots behind, so
the pool assertions compare before and after rather than absolute totals.
"""

import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from backend.models import User
from backend.services import credit_lots, credit_service

PG_URL = os.getenv("TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(
    not PG_URL,
    reason=(
        "Needs Postgres TIMESTAMPTZ columns (SQLite stores no time zone): set "
        "TEST_POSTGRES_URL to a scratch database with backend/schema/schema.sql applied."
    ),
)


@pytest.fixture
def pg():
    engine = create_engine(PG_URL)
    yield sessionmaker(bind=engine, autocommit=False, autoflush=False)
    engine.dispose()


@pytest.fixture
def user_id(pg):
    """A throwaway user, removed with its lots and transactions afterwards."""
    uid = f"lot-exp-pg-{uuid.uuid4().hex[:10]}"
    db = pg()
    # credit_balance=0: no legacy flat balance, so the pool moves only by our lots.
    db.add(
        User(
            id=uid,
            email=f"{uid}@example.com",
            hashed_password="x",
            is_active=True,
            credit_balance=0,
        )
    )
    db.commit()
    db.close()
    yield uid
    db = pg()
    for table in ("credit_transactions", "credit_lots"):
        db.execute(text(f"DELETE FROM {table} WHERE user_id = :u"), {"u": uid})
    db.execute(text("DELETE FROM users WHERE id = :u"), {"u": uid})
    db.commit()
    db.close()


def _pool(pg):
    db = pg()
    try:
        return credit_service.pool_balance(db)
    finally:
        db.close()


def _grant(pg, uid, amount, expires_at):
    db = pg()
    try:
        credit_lots.grant(db, uid, amount, "allowance", expires_at=expires_at)
        db.commit()
    finally:
        db.close()


@pytest.mark.parametrize("aware", [True, False], ids=["aware-grant", "naive-grant"])
def test_balance_reads_with_live_and_expired_lots(pg, user_id, aware):
    now = datetime.now(timezone.utc)
    if not aware:
        now = now.replace(tzinfo=None)  # a naive grant is read as UTC
    before = _pool(pg)
    _grant(pg, user_id, 100, now + timedelta(days=30))
    _grant(pg, user_id, 50, now - timedelta(days=1))

    db = pg()
    try:
        assert credit_lots.available_balance(db, user_id) == 100
        assert credit_service.live_balance(db, user_id) == 100
        assert credit_lots.available_balance(db, user_id, now=now + timedelta(days=31)) == 0
    finally:
        db.close()
    assert _pool(pg) == before + 100


def test_spend_checks_with_expiring_lots(pg, user_id):
    now = datetime.now(timezone.utc)
    _grant(pg, user_id, 100, now + timedelta(days=30))
    _grant(pg, user_id, 50, now - timedelta(days=1))
    before = _pool(pg)

    db = pg()
    try:
        credit_service.deduct_credits(db, user_id, 30, "gen")
        assert credit_service.get_balance(db, user_id) >= 0
    finally:
        db.close()
    assert _pool(pg) == before - 30

    db = pg()
    try:
        with pytest.raises(credit_service.InsufficientCreditsError):
            credit_service.deduct_credits(db, user_id, before - 30 + 1, "gen")
    finally:
        db.rollback()
        db.close()
    assert _pool(pg) == before - 30
