"""BUGS #321: credit lots with a non-null ``expires_at`` must work with aware datetimes.

``credit_lots.expires_at`` is ``TIMESTAMP WITH TIME ZONE`` in schema.sql, so Postgres hands
back aware datetimes, and a grant made with an aware ``expires_at`` keeps the aware value
on the in-session object. Balance reads compared it with naive ``utcnow()`` and raised
``TypeError: can't compare offset-naive and offset-aware datetimes``. Every balance read
and spend check must accept aware (and legacy naive, read as UTC) expiries. The
Postgres half is ``tests/integration/test_credit_lots_expiring_postgres.py``.
"""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base
from backend.models.user import User
from backend.services import credit_lots, credit_service
from backend.services.credit_service import InsufficientCreditsError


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


def _user(db, uid):
    db.add(User(id=uid, email=f"{uid}@x.com", hashed_password="x", is_active=True))
    db.commit()


def _aware_now():
    return datetime.now(timezone.utc)


def _grant_live_and_expired(db):
    _user(db, "a")
    credit_lots.grant(db, "a", 100, "allowance", expires_at=_aware_now() + timedelta(days=30))
    credit_lots.grant(db, "a", 50, "allowance", expires_at=_aware_now() - timedelta(days=1))
    db.commit()


def test_balance_reads_accept_aware_expiries(db):
    _grant_live_and_expired(db)
    assert credit_lots.available_balance(db, "a") == 100
    assert credit_lots.pool_available(db) == 100
    assert credit_service.live_balance(db, "a") == 100
    assert credit_service.pool_balance(db) == 100


def test_balance_reads_accept_aware_expiries_before_commit(db):
    """A lot the caller still holds keeps its aware ``expires_at`` in the session.

    (The session's identity map is weak: hold the lot, or it is reloaded naive.)
    """
    _user(db, "a")
    held = [
        credit_lots.grant(db, "a", 100, "allowance", expires_at=_aware_now() + timedelta(days=30)),
        credit_lots.grant(db, "a", 50, "allowance", expires_at=_aware_now() - timedelta(days=1)),
    ]
    assert all(lot.expires_at.tzinfo is not None for lot in held)
    assert credit_lots.available_balance(db, "a") == 100
    assert credit_lots.pool_available(db) == 100
    assert credit_service.live_balance(db, "a") == 100
    assert credit_service.pool_balance(db) == 100


def test_balance_reads_accept_an_aware_now(db):
    _user(db, "a")
    credit_lots.grant(db, "a", 10, "allowance", expires_at=datetime(2030, 1, 1))  # naive = UTC
    db.commit()
    before = datetime(2029, 12, 31, 23, tzinfo=timezone.utc)
    after = datetime(2030, 1, 1, 0, 1, tzinfo=timezone.utc)
    assert credit_lots.available_balance(db, "a", now=before) == 10
    assert credit_lots.available_balance(db, "a", now=after) == 0
    assert credit_lots.pool_available(db, now=after) == 0


def test_a_non_utc_now_is_compared_as_the_same_instant(db):
    _user(db, "a")
    credit_lots.grant(
        db, "a", 10, "allowance", expires_at=datetime(2030, 1, 1, 12, tzinfo=timezone.utc)
    )
    db.commit()
    plus5 = timezone(timedelta(hours=5))
    # 16:00+05:00 is 11:00 UTC: still live. 18:00+05:00 is 13:00 UTC: expired.
    assert credit_lots.available_balance(db, "a", now=datetime(2030, 1, 1, 16, tzinfo=plus5)) == 10
    assert credit_lots.available_balance(db, "a", now=datetime(2030, 1, 1, 18, tzinfo=plus5)) == 0


def test_spend_checks_accept_aware_expiries(db):
    _grant_live_and_expired(db)
    credit_service.deduct_credits(db, "a", 30, "gen")
    assert credit_service.pool_balance(db) == 70
    with pytest.raises(InsufficientCreditsError):
        credit_service.deduct_credits(db, "a", 71, "gen")  # the expired 50 is never spent
    db.rollback()
    assert credit_service.get_balance(db, "a") == 70
    assert credit_lots.expire_lots(db) == 1
    assert credit_service.pool_balance(db) == 70


def test_credit_summary_accepts_aware_expiries(db):
    _grant_live_and_expired(db)
    summary = credit_service.get_credit_summary(db, "a")
    assert summary  # computed without a naive/aware comparison error
