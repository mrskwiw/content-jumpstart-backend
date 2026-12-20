"""Bug #316 -- credits are ONE shared pool per instance.

A deduction draws from every user's live lots (FEFO across the instance), so a
user whose own balance is 0 can still spend while the pool has credits, and a
deduction lowers the pool seen by everyone. The pool never goes negative.
"""

from datetime import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base
from backend.models import CreditLot, CreditTransaction
from backend.models.user import User
from backend.services import credit_lots, credit_service
from backend.services.credit_service import InsufficientCreditsError

_PAST = datetime(2020, 1, 1)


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


def _user(db, uid, cached=0):
    u = User(
        id=uid, email=f"{uid}@x.com", hashed_password="x", is_active=True, credit_balance=cached
    )
    db.add(u)
    db.commit()
    return u


def test_pool_balance_sums_every_user_and_excludes_expired(db):
    _user(db, "a")
    _user(db, "b")
    _user(db, "legacy", cached=40)  # flat balance, no lots yet
    credit_lots.grant(db, "b", 100, "topup")
    credit_lots.grant(db, "b", 999, "allowance", expires_at=_PAST)
    db.commit()
    assert credit_service.pool_balance(db) == 140


def test_user_at_zero_can_spend_from_pool(db):
    _user(db, "a")
    _user(db, "b")
    credit_lots.grant(db, "b", 100, "topup")
    db.commit()
    assert credit_service.live_balance(db, "a") == 0
    tx = credit_service.deduct_credits(db, "a", 30, "gen")
    assert tx.user_id == "a" and tx.amount == -30
    # the pool dropped for both users; B's lot was the one drawn down
    assert credit_service.pool_balance(db) == 70
    assert credit_service.live_balance(db, "b") == 70
    assert db.get(User, "a").total_credits_used == 30


def test_deduction_spans_users_and_never_goes_negative(db):
    _user(db, "a")
    _user(db, "b")
    credit_lots.grant(db, "a", 10, "topup")
    credit_lots.grant(db, "b", 20, "topup")
    db.commit()
    credit_service.deduct_credits(db, "a", 25, "gen")
    assert credit_service.pool_balance(db) == 5
    with pytest.raises(InsufficientCreditsError):
        credit_service.deduct_credits(db, "b", 6, "gen")
    assert credit_service.pool_balance(db) == 5  # untouched by the refusal
    assert all(lot.remaining >= 0 for lot in db.query(CreditLot).all())


def test_legacy_flat_balance_of_another_user_is_spendable(db):
    _user(db, "a")
    _user(db, "legacy", cached=50)
    credit_service.deduct_credits(db, "a", 20, "gen")
    assert credit_service.pool_balance(db) == 30
    assert db.query(CreditTransaction).filter_by(user_id="a").count() == 1


def test_get_balance_endpoint_helpers_report_pool(db):
    _user(db, "a")
    _user(db, "b")
    credit_lots.grant(db, "b", 100, "topup")
    db.commit()
    assert credit_service.get_credit_summary(db, "a")["balance"] == 100


def test_inactive_accounts_do_not_inflate_the_pool(db):
    _user(db, "a")
    _user(db, "b")
    credit_lots.grant(db, "b", 10, "topup")
    pending = _user(db, "pending", cached=1000)  # self-registered, not approved
    pending.is_active = False
    db.commit()
    assert credit_service.pool_balance(db) == 10
    with pytest.raises(InsufficientCreditsError):
        credit_service.deduct_credits(db, "a", 11, "gen")


def test_deactivating_an_owner_does_not_strand_their_lots(db):
    _user(db, "a")
    b = _user(db, "b")
    credit_lots.grant(db, "b", 50, "topup")
    b.is_active = False
    db.commit()
    assert credit_service.pool_balance(db) == 50
    credit_service.deduct_credits(db, "a", 20, "gen")
    assert credit_service.pool_balance(db) == 30
