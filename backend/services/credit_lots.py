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

**Concurrency:** credits are one shared pool per instance (Bug #316), so a spend
for one user draws other users' lots while holding only its own ``User`` row lock.
Every writer to ``remaining`` is therefore an atomic SQL ``UPDATE`` — never an ORM
read-modify-write, which could flush a stale value over a concurrent spend (Task 16
review). ``consume_pool`` debits relatively with a guard
(``remaining = remaining - :take WHERE remaining >= :take``); ``expire_lots`` sweeps
with one ``UPDATE``. ``grant`` only inserts new rows.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import ColumnElement, case, func, or_, update
from sqlalchemy.orm import Session

from ..models.credit_lot import CreditLot


class InsufficientCreditsError(Exception):
    """Raised when live lots can't cover a requested consumption."""


class CreditPoolBusyError(Exception):
    """Raised when a spend kept losing races for the same lots; the caller should retry."""


MAX_POOL_ATTEMPTS = 5


def _utc(at: datetime) -> datetime:
    """``at`` as an aware UTC datetime; a naive value is read as UTC (BUGS #321).

    ``expires_at`` is ``TIMESTAMP WITH TIME ZONE`` on Postgres (aware values come back)
    and zone-less on SQLite, so every value compared with it or written to it goes
    through here: aware UTC binds mean the same instant on both, whatever the Postgres
    session time zone is.
    """
    return at.replace(tzinfo=timezone.utc) if at.tzinfo is None else at.astimezone(timezone.utc)


def _now(now: datetime | None) -> datetime:
    return _utc(now) if now is not None else datetime.now(timezone.utc)


def _live(at: datetime) -> list[ColumnElement[bool]]:
    """SQL filters for a live lot at ``at``: credits left and not yet expired.

    Liveness is decided in SQL, never by comparing loaded datetimes in Python, so a lot's
    expiry is compared by the database whether the driver returns it aware or naive.
    """
    return [
        CreditLot.remaining > 0,
        or_(CreditLot.expires_at.is_(None), CreditLot.expires_at > at),
    ]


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
        expires_at=_utc(expires_at) if expires_at is not None else None,
    )
    db.add(lot)
    db.flush()  # persist within the caller's transaction; caller commits
    return lot


def available_balance(db: Session, user_id: str, now: datetime | None = None) -> int:
    """Sum of ``remaining`` across the user's live (non-expired) lots."""
    total = (
        db.query(func.coalesce(func.sum(CreditLot.remaining), 0))
        .filter(CreditLot.user_id == user_id, *_live(_now(now)))
        .scalar()
    )
    return int(total or 0)


def pool_available(db: Session, now: datetime | None = None) -> int:
    """Sum of ``remaining`` across every user's live lots (the instance pool)."""
    total = (
        db.query(func.coalesce(func.sum(CreditLot.remaining), 0)).filter(*_live(_now(now))).scalar()
    )
    return int(total or 0)


def consume_pool(db: Session, amount: int, now: datetime | None = None) -> int:
    """Draw ``amount`` credits from the instance-wide pool, FEFO across ALL users.

    Credits are one shared pool per instance (Bug #316), so whose lot is drawn
    down is an accounting detail. Each lot is debited with a guarded atomic
    ``UPDATE ... SET remaining = remaining - :take WHERE remaining >= :take`` so
    the pool can never go negative even when two spends race outside any common
    row lock (the lot rows are also read ``FOR UPDATE`` on Postgres). If a guard
    loses a race, the debits already applied by this call are put back and the
    spend is retried against fresh state. Raises :class:`InsufficientCreditsError`
    when the pool cannot cover ``amount``, or :class:`CreditPoolBusyError` after
    ``MAX_POOL_ATTEMPTS`` lost races; neither leaves a partial debit behind.

    Returns:
        The live-lot pool total the successful attempt drew from (before this debit),
        read under the lots' row locks (NOTIFICATIONS ``credits_low``).
    """
    if amount <= 0:
        raise ValueError("consume amount must be positive")
    at = _now(now)
    null_last = case((CreditLot.expires_at.is_(None), 1), else_=0)
    for _attempt in range(MAX_POOL_ATTEMPTS):
        # populate_existing: a lot already in this session's identity map is
        # refreshed from the row just read, not left at a stale ``remaining``.
        # Expired lots are filtered in SQL so they are never locked.
        lots = (
            db.query(CreditLot)
            .filter(*_live(at))
            .order_by(null_last, CreditLot.expires_at, CreditLot.created_at, CreditLot.id)
            .with_for_update()
            .populate_existing()
            .all()
        )
        available = sum(int(lot.remaining) for lot in lots)
        if available < amount:
            raise InsufficientCreditsError(f"insufficient credits: need {amount}, have {available}")
        applied: list[tuple[str, int]] = []
        outstanding = amount
        lost_race = False
        for lot in lots:
            if outstanding <= 0:
                break
            take = min(int(lot.remaining), outstanding)
            res = db.execute(
                update(CreditLot)
                .where(CreditLot.id == lot.id, CreditLot.remaining >= take)
                .values(remaining=CreditLot.remaining - take)
                .execution_options(synchronize_session=False)
            )
            if res.rowcount != 1:
                lost_race = True
                break
            applied.append((str(lot.id), take))
            outstanding -= take
        if not lost_race:
            db.flush()
            for lot in lots:  # Core UPDATEs bypassed the identity map
                db.expire(lot)
            return available
        for lot_id, take in applied:  # undo this attempt's partial debits
            db.execute(
                update(CreditLot)
                .where(CreditLot.id == lot_id)
                .values(remaining=CreditLot.remaining + take)
                .execution_options(synchronize_session=False)
            )
        for lot in lots:
            db.expire(lot)
    raise CreditPoolBusyError("credit pool is busy; retry")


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
