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


# ── Task 16 fix round 1: no lost updates, lost-race retry, busy error ─────────


def _file_db(tmp_path):
    """Two independent sessions on one SQLite file, to interleave real transactions."""
    engine = create_engine(f"sqlite:///{tmp_path / 'pool.db'}")
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine)


def test_admin_clawback_cannot_erase_a_concurrent_pool_spend(tmp_path):
    engine, make = _file_db(tmp_path)
    setup = make()
    _user(setup, "a")
    _user(setup, "b")
    credit_lots.grant(setup, "b", 100, "topup")
    setup.commit()
    setup.close()

    admin = make()
    held = admin.query(CreditLot).all()  # the admin session holds B's lot at remaining=100
    assert held[0].remaining == 100
    spender = make()
    credit_service.deduct_credits(spender, "a", 30, "gen")  # draws B's lot -> 70, commits
    spender.close()

    credit_service.admin_adjust_credits(admin, "b", -10, "clawback", "admin-1")
    admin.close()

    check = make()
    # 100 - 30 - 10: the stale 100 must not be written back over A's spend
    assert credit_service.pool_balance(check) == 60
    check.close()
    engine.dispose()


def test_admin_clawback_draws_from_the_pool_and_reports_the_pool(db):
    _user(db, "a")
    _user(db, "b")  # holds no lots of its own
    credit_lots.grant(db, "a", 100, "topup")
    db.commit()
    credit_service.admin_adjust_credits(db, "b", -30, "clawback", "admin-1")
    assert credit_service.pool_balance(db) == 70
    with pytest.raises(ValueError) as exc:
        credit_service.admin_adjust_credits(db, "b", -71, "too much", "admin-1")
    assert "70" in str(exc.value) and "pool" in str(exc.value).lower()
    assert credit_service.pool_balance(db) == 70


def _fail_guarded_debits(monkeypatch, db, fail_calls):
    """Make chosen guarded debits (``remaining >= take``) report a lost race (rowcount 0)."""
    real = db.execute
    seen = {"debits": 0}

    class _Lost:
        rowcount = 0

    def fake(stmt, *args, **kwargs):
        if getattr(stmt, "is_update", False) and ">=" in str(stmt):
            seen["debits"] += 1
            if fail_calls(seen["debits"]):
                return _Lost()
        return real(stmt, *args, **kwargs)

    monkeypatch.setattr(db, "execute", fake)
    return seen


def test_lost_race_undoes_the_partial_debit_and_retries(db, monkeypatch):
    _user(db, "a")
    credit_lots.grant(db, "a", 10, "allowance", expires_at=datetime(2099, 1, 1))  # spent first
    credit_lots.grant(db, "a", 100, "topup")
    db.commit()
    # debit #1 (allowance, 10) lands, debit #2 (topup, 40) loses -> undo #1, retry
    seen = _fail_guarded_debits(monkeypatch, db, lambda n: n == 2)
    credit_lots.consume_pool(db, 50)
    assert seen["debits"] == 4  # two in the lost attempt, two in the retry
    by_source = {lot.source: lot.remaining for lot in db.query(CreditLot).all()}
    assert by_source == {"allowance": 0, "topup": 60}  # 50 drawn exactly once
    assert credit_service.pool_balance(db) == 60


def test_five_lost_races_raise_busy_not_insufficient(db, monkeypatch):
    _user(db, "a")
    credit_lots.grant(db, "a", 100, "topup")
    db.commit()
    _fail_guarded_debits(monkeypatch, db, lambda n: True)
    with pytest.raises(credit_lots.CreditPoolBusyError):
        credit_lots.consume_pool(db, 10)
    with pytest.raises(credit_service.CreditPoolBusyError) as exc:
        credit_service.deduct_credits(db, "a", 10, "gen")
    assert not isinstance(exc.value, InsufficientCreditsError)
    monkeypatch.undo()
    db.rollback()
    assert credit_service.pool_balance(db) == 100  # no partial debit left behind


def test_expired_lots_are_not_locked_or_spent(db):
    _user(db, "a")
    credit_lots.grant(db, "a", 500, "allowance", expires_at=_PAST)
    credit_lots.grant(db, "a", 20, "topup")
    db.commit()
    credit_lots.consume_pool(db, 20)
    by_source = {lot.source: lot.remaining for lot in db.query(CreditLot).all()}
    assert by_source == {"allowance": 500, "topup": 0}
