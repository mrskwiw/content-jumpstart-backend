"""FEFO credit-lot engine (S-01.4b-i).

Pure lot mechanics — grant, balance, first-expiring-first-out consumption, and an
expiry sweep — with no coupling to the existing credit_service mutators yet
(that integration is S-01.4b-ii). Kept standalone so the tricky ordering/expiry
logic is unit-tested in isolation before it touches the live money path.

Consumption order: soonest ``expires_at`` first, nulls (never-expire top-ups)
last, ties broken by ``created_at`` — so rolling-over allowance is spent before it
lapses and permanent credits are preserved. Expired lots are never spent.

**Transaction-agnostic:** these helpers ``flush`` but never ``commit``/``rollback``
— the *caller* owns the transaction. This is required so the integration
(S-01.4b-ii) can compose a credit op atomically with surrounding work (mirroring
the existing ``purchase_credits(commit=False)`` webhook pattern, Bug #177) instead
of a low-level helper silently committing or wiping unrelated pending changes.

**Concurrency:** the helpers do NOT self-lock lot rows. Per-user credit
operations are serialized by the **caller holding the ``User`` row ``FOR UPDATE``
lock** — the established credit_service pattern (deduct/refund/purchase/admin all
do ``db.query(User).with_for_update()``). ``consume_fefo`` therefore MUST be
called while that lock is held. This deliberately avoids a lot-level ``FOR
UPDATE``, which — combined with caller-owned transactions — would pin lock rows
until the caller's transaction ends on the failure path (BUGS.md Decision #201).
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import case, update
from sqlalchemy.orm import Session

from ..models.credit_lot import CreditLot
from ..models.user import User


class InsufficientCreditsError(Exception):
    """Raised when live lots can't cover a requested consumption."""


def _now(now: datetime | None) -> datetime:
    return now if now is not None else datetime.utcnow()


def _is_live(lot: CreditLot, now: datetime) -> bool:
    return lot.remaining > 0 and (lot.expires_at is None or lot.expires_at > now)


def grant(
    db: Session,
    user_id: str,
    amount: int,
    source: str,
    expires_at: datetime | None = None,
) -> CreditLot:
    """Create a new credit lot. ``expires_at=None`` means never expires."""
    if amount <= 0:
        raise ValueError("grant amount must be positive")
    lot = CreditLot(
        id=str(uuid.uuid4()),
        user_id=user_id,
        source=source,
        amount=amount,
        remaining=amount,
        expires_at=expires_at,
    )
    db.add(lot)
    db.flush()  # persist within the caller's transaction; caller commits
    return lot


def available_balance(db: Session, user_id: str, now: datetime | None = None) -> int:
    """Sum of ``remaining`` across live (non-expired) lots."""
    at = _now(now)
    lots = db.query(CreditLot).filter(CreditLot.user_id == user_id).all()
    return sum(lot.remaining for lot in lots if _is_live(lot, at))


def _fefo_lots(db: Session, user_id: str) -> list[CreditLot]:
    """Lots in FEFO order: soonest expiry first, nulls last, then oldest first.

    ``expires_at IS NULL`` sorts 0/1 so non-null (real expiries) come first and
    never-expire lots come last — portable across SQLite and Postgres (avoids
    relying on NULLS LAST).

    No ``FOR UPDATE`` here: concurrency is serialized by the caller's ``User`` row
    lock (see module docstring / Decision #201), so self-locking lots would only
    pin rows across a failed spend without adding safety.
    """
    null_last = case((CreditLot.expires_at.is_(None), 1), else_=0)
    return (
        db.query(CreditLot)
        .filter(CreditLot.user_id == user_id)
        .order_by(null_last, CreditLot.expires_at, CreditLot.created_at)
        .all()
    )


def consume_fefo(db: Session, user_id: str, amount: int, now: datetime | None = None) -> None:
    """Draw ``amount`` credits from live lots, soonest-expiring first.

    Must be called while the caller holds the ``User`` row ``FOR UPDATE`` lock
    (the credit_service pattern) — that serializes concurrent spends. Raises
    :class:`InsufficientCreditsError` (without mutating) if live lots can't cover
    it; since no lot lock is taken and no mutation occurs before the check, a
    raise leaves state clean and holds nothing.
    """
    if amount <= 0:
        raise ValueError("consume amount must be positive")
    at = _now(now)
    lots = [lot for lot in _fefo_lots(db, user_id) if _is_live(lot, at)]

    available = sum(lot.remaining for lot in lots)
    if available < amount:
        raise InsufficientCreditsError(f"insufficient credits: need {amount}, have {available}")

    outstanding = amount
    for lot in lots:
        if outstanding <= 0:
            break
        take = min(lot.remaining, outstanding)
        lot.remaining -= take
        outstanding -= take
    db.flush()  # surface within the caller's transaction; caller commits


def pool_available(db: Session, now: datetime | None = None) -> int:
    """Sum of ``remaining`` across every user's live lots (the instance pool)."""
    at = _now(now)
    lots = (
        db.query(CreditLot)
        .join(User, User.id == CreditLot.user_id)
        .filter(CreditLot.remaining > 0, User.is_active.is_(True))
        .all()
    )
    return sum(lot.remaining for lot in lots if _is_live(lot, at))


def consume_pool(db: Session, amount: int, now: datetime | None = None) -> None:
    """Draw ``amount`` credits from the instance-wide pool, FEFO across ALL users.

    Credits are one shared pool per instance (Bug #316), so whose lot is drawn
    down is an accounting detail. Each lot is debited with a guarded atomic
    ``UPDATE ... SET remaining = remaining - :take WHERE remaining >= :take`` so
    the pool can never go negative even when two spends race outside any common
    row lock (the lot rows are also read ``FOR UPDATE`` on Postgres). If a guard
    loses a race, the debits already applied by this call are put back and the
    spend is retried against fresh state. Raises :class:`InsufficientCreditsError`
    without leaving any partial debit behind.
    """
    if amount <= 0:
        raise ValueError("consume amount must be positive")
    at = _now(now)
    null_last = case((CreditLot.expires_at.is_(None), 1), else_=0)
    for _attempt in range(5):
        lots = [
            lot
            for lot in db.query(CreditLot)
            .join(User, User.id == CreditLot.user_id)
            .filter(CreditLot.remaining > 0, User.is_active.is_(True))
            .order_by(null_last, CreditLot.expires_at, CreditLot.created_at, CreditLot.id)
            .with_for_update(of=CreditLot)
            .all()
            if _is_live(lot, at)
        ]
        available = sum(lot.remaining for lot in lots)
        if available < amount:
            raise InsufficientCreditsError(f"insufficient credits: need {amount}, have {available}")
        applied: list[tuple[str, int]] = []
        outstanding = amount
        lost_race = False
        for lot in lots:
            if outstanding <= 0:
                break
            take = min(lot.remaining, outstanding)
            res = db.execute(
                update(CreditLot)
                .where(CreditLot.id == lot.id, CreditLot.remaining >= take)
                .values(remaining=CreditLot.remaining - take)
                .execution_options(synchronize_session=False)
            )
            if res.rowcount != 1:
                lost_race = True
                break
            applied.append((lot.id, take))
            outstanding -= take
        if not lost_race:
            db.flush()
            for lot in lots:  # Core UPDATEs bypassed the identity map
                db.expire(lot)
            return
        for lot_id, take in applied:  # undo this attempt's partial debits
            db.execute(
                update(CreditLot)
                .where(CreditLot.id == lot_id)
                .values(remaining=CreditLot.remaining + take)
                .execution_options(synchronize_session=False)
            )
        for lot in lots:
            db.expire(lot)
    raise InsufficientCreditsError("credit pool is busy; retry")


def expire_lots(db: Session, now: datetime | None = None) -> int:
    """Zero out ``remaining`` on lapsed lots so cached balances stay honest.

    Returns the number of lots swept. (FEFO already refuses to spend expired
    lots; this makes the persisted state match by reclaiming stranded remainders.)

    Uses a single **atomic UPDATE** rather than an ORM read-modify-write: the
    sweep is the one credit actor that runs OUTSIDE the caller's User-row lock
    (it's a cross-user background job), so a Python RMW here could race a
    concurrent spend and last-writer-wins over it (Decision #201). An atomic
    ``UPDATE ... WHERE expires_at <= now AND remaining > 0`` cannot: it never
    loads stale state, and its WHERE only matches **expired** lots while a spend
    only mutates **live** lots — disjoint sets, so they never fight over a row
    except a just-expiring boundary lot (benign: at worst a few credits linger
    one extra sweep cycle; no charge is lost).
    """
    at = _now(now)
    result = db.execute(
        update(CreditLot)
        .where(
            CreditLot.expires_at.isnot(None),
            CreditLot.expires_at <= at,
            CreditLot.remaining > 0,
        )
        .values(remaining=0)
        .execution_options(synchronize_session="fetch")
    )
    db.flush()  # caller owns commit
    return int(result.rowcount or 0)
