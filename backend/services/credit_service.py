"""
Credit service for managing user credits, transactions, and packages.

Handles:
- Credit deductions (post generation, research tools)
- Credit purchases (packages)
- Credit refunds (failed operations)
- Transaction history
- Package pricing
- Admin adjustments
"""

import uuid
from typing import Dict, List, Optional

from sqlalchemy import desc, func
from sqlalchemy.orm import Session

from backend.models import CreditLot, CreditPackage, CreditTransaction, User
from backend.services import credit_lots


class InsufficientCreditsError(Exception):
    """Raised when user doesn't have enough credits for an operation."""

    pass


class CreditPoolBusyError(Exception):
    """Raised when a spend kept losing races for the shared pool; retrying will work.

    Deliberately NOT an :class:`InsufficientCreditsError`: the pool has the credits,
    so the API answers 503 "try again" (main.py), not 402.
    """

    def __init__(self) -> None:
        super().__init__("Credits are busy — try again in a moment.")


# ── Credit lots (S-01.4b-ii) ──────────────────────────────────────────────────
# Credits are held as FEFO lots (backend/services/credit_lots.py): subscription
# allowance rolls over 30 days then expires; top-ups never expire. `credit_balance`
# on User is kept as a CACHED SUM of live lot remaining so the ~30 existing readers
# and the API contract are unchanged. Mutators take the User row FOR UPDATE lock;
# lot rows themselves are only ever written with atomic SQL UPDATEs (credit_lots).


def _has_lots(db: Session, user_id: str) -> bool:
    return db.query(CreditLot.id).filter(CreditLot.user_id == user_id).first() is not None


def _ensure_lots_backfilled(db: Session, user: User) -> None:
    """Lazily migrate a legacy flat balance into a single non-expiring lot.

    Existing users have a ``credit_balance`` but no lots. On the first mutation we
    seed one ``migration`` lot equal to that balance, so nothing is lost and there
    is no separate migration run to coordinate. Idempotent: only fires when the
    user has a positive balance and zero lots.
    """
    if user.credit_balance and user.credit_balance > 0 and not _has_lots(db, user.id):
        credit_lots.grant(db, user.id, user.credit_balance, source="migration", expires_at=None)


def _sync_cached_balance(db: Session, user: User) -> None:
    """Refresh the cached ``credit_balance`` field to the live lot sum."""
    user.credit_balance = credit_lots.available_balance(db, user.id)


def live_balance(db: Session, user_id: str) -> int:
    """Accurate spendable balance from live lots.

    Reads must NOT trust the cached ``credit_balance`` column alone: it is only
    refreshed on writes + the scheduled expire sweep, so an idle user whose
    allowance lot expired would otherwise report an overstated, unspendable
    balance. Once lots exist, the live lot sum is truth (expired excluded);
    legacy users with a flat balance but no lots yet fall back to the column
    until their first mutation migrates it.
    """
    if not _has_lots(db, user_id):
        user = db.query(User).filter(User.id == user_id).first()
        return user.credit_balance if user else 0
    return credit_lots.available_balance(db, user_id)


def _legacy_user_ids(db: Session) -> List[str]:
    """Active users with a flat balance but no lots yet (not migrated)."""
    return [
        uid
        for (uid,) in db.query(User.id)
        .filter(User.is_active.is_(True), User.credit_balance > 0)
        .filter(~db.query(CreditLot.id).filter(CreditLot.user_id == User.id).exists())
        .all()
    ]


def pool_balance(db: Session) -> int:
    """Spendable credits for the WHOLE instance (Bug #316: one shared pool).

    Live lot sum across every user (purchased/refunded/granted credits stay in the
    pool even if their owner is later deactivated), plus the flat
    ``credit_balance`` of ACTIVE users not migrated to lots yet. Inactive accounts
    that never transacted (self-registered, not yet approved, holding only welcome
    credits) are excluded so registering accounts cannot inflate the pool. This is the
    figure the header, Settings -> Credits and /subscribe show, and the one every
    spend is checked against.
    """
    total = credit_lots.pool_available(db)
    legacy = db.query(User.credit_balance).filter(User.id.in_(_legacy_user_ids(db))).all()
    return total + sum(int(balance or 0) for (balance,) in legacy)


def pool_totals(db: Session) -> Dict[str, int]:
    """Instance-wide lifetime ``purchased`` and ``used`` credit totals (Bug #316)."""
    purchased, used = db.query(
        func.coalesce(func.sum(User.total_credits_purchased), 0),
        func.coalesce(func.sum(User.total_credits_used), 0),
    ).one()
    return {"purchased": int(purchased or 0), "used": int(used or 0)}


def _lock_for_spend(db: Session, acting_user_id: str) -> Optional[User]:
    """Lock the acting user AND every un-migrated user in one deterministic order.

    A single ``ORDER BY id ... FOR UPDATE`` query gives every concurrent spend the
    same lock order (no deadlock), and the legacy users are re-checked under the
    lock by the caller so two spenders cannot both backfill the same user.
    """
    ids = set(_legacy_user_ids(db)) | {acting_user_id}
    locked = db.query(User).filter(User.id.in_(ids)).order_by(User.id).with_for_update().all()
    acting = None
    for u in locked:
        if u.id == acting_user_id:
            acting = u
        else:
            _ensure_lots_backfilled(db, u)
    return acting


def get_balance(db: Session, user_id: str) -> int:
    """
    Get user's current credit balance.

    Args:
        db: Database session
        user_id: User ID

    Returns:
        Current credit balance

    Raises:
        ValueError: If user not found
    """
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise ValueError(f"User not found: {user_id}")

    # Derive from live lots so expired credits are never reported as spendable
    # (the cached column can be stale for an idle user — S-01.4b-ii review).
    return live_balance(db, user_id)


def deduct_credits(
    db: Session,
    user_id: str,
    amount: int,
    description: str,
    reference_id: Optional[str] = None,
    reference_type: Optional[str] = None,
) -> CreditTransaction:
    """
    Deduct credits from user's balance (atomic operation).

    Args:
        db: Database session
        user_id: User ID
        amount: Number of credits to deduct (positive number)
        description: Human-readable description
        reference_id: Optional reference to post_id, research_result_id, etc.
        reference_type: Optional type (post_generation, research_tool)

    Returns:
        Created transaction record

    Raises:
        InsufficientCreditsError: If user doesn't have enough credits
        ValueError: If user not found or amount invalid
    """
    if amount <= 0:
        raise ValueError("Deduction amount must be positive")

    # Lock the acting user and every un-migrated user (backfilled under the lock).
    # Lots are debited by consume_pool's guarded atomic UPDATEs.
    user = _lock_for_spend(db, user_id)
    if not user:
        raise ValueError(f"User not found: {user_id}")

    # Suspension gate (S-01.4d): checked HERE — under the user lock, in this
    # transaction, right before mutating credits (the universal spend chokepoint;
    # reads/refunds/admin are intentionally NOT gated). We deliberately do NOT
    # lock the singleton instance_config row — that would serialize every spend
    # instance-wide — so the residual race (one in-flight op at the exact instant
    # of suspension) is accepted as negligible. Missing config fails OPEN (default
    # active) for backward-compat. Both are Decision #203.
    from backend.services.account_state import require_spendable

    require_spendable(db)

    _ensure_lots_backfilled(db, user)

    # Bug #316: credits are ONE shared pool per instance. Spend FEFO across every
    # user's lots (guarded atomic UPDATEs, never negative); the transaction below
    # is still attributed to the acting user. consume_pool leaves no partial
    # debit on failure; translate to this module's error for the caller contract.
    try:
        # The pool total it drew from, under the lots' row locks (credits_low below).
        balance_before = credit_lots.consume_pool(db, amount)
    except credit_lots.InsufficientCreditsError:
        raise InsufficientCreditsError(
            f"Insufficient credits. Required: {amount}, Available: {pool_balance(db)}"
        )
    except credit_lots.CreditPoolBusyError as exc:
        raise CreditPoolBusyError() from exc

    _sync_cached_balance(db, user)
    user.total_credits_used += amount

    # Create transaction record (negative amount for deduction)
    transaction = CreditTransaction(
        id=str(uuid.uuid4()),
        user_id=user_id,
        amount=-amount,  # Negative for deduction
        transaction_type="deduction",
        description=description,
        reference_id=reference_id,
        reference_type=reference_type,
    )

    db.add(transaction)
    db.commit()
    db.refresh(transaction)

    # After the spend's commit; never raises (NOTIFICATIONS spec §7.1). The before/after
    # pair comes from the debit itself (consume_pool's locked total), so the check adds
    # no read that could fail a spend and sees this spend's own crossing even when
    # another spend commits first (Codex reviews of 1debee6 and 4823687).
    from backend.services.notification_events import check_credits_low

    check_credits_low(db, balance_before, spent=amount)

    return transaction


def purchase_credits(
    db: Session,
    user_id: str,
    package_id: str,
    payment_reference: Optional[str] = None,
    commit: bool = True,
    credits: Optional[int] = None,
) -> CreditTransaction:
    """
    Purchase credits from a package.

    Args:
        db: Database session
        user_id: User ID
        package_id: Credit package ID
        payment_reference: Optional payment/invoice reference
        commit: When True (default) the credit grant is committed here. Pass False
            when the caller needs the grant to be part of a larger atomic
            transaction — e.g. the Stripe webhook, which must flip
            ``StripePayment.status`` to "completed" in the SAME commit while
            holding a ``FOR UPDATE`` lock, so a concurrent duplicate delivery
            cannot commit early, release the lock, and double-grant (Bug #177).
            With ``commit=False`` the rows are flushed but not committed, so the
            caller is responsible for committing (or rolling back).
        credits: Settle a payment already taken: grant exactly this many credits (what
            was bought at checkout), even if the package has since been resized or
            retired. None (default) sells from the package as it stands now.

    Returns:
        Created transaction record

    Raises:
        ValueError: If user or package not found, or package inactive
    """
    # Get user
    user = db.query(User).filter(User.id == user_id).with_for_update().first()
    if not user:
        raise ValueError(f"User not found: {user_id}")

    # Get package
    package = db.query(CreditPackage).filter(CreditPackage.id == package_id).first()
    if credits is None:
        if not package:
            raise ValueError(f"Package not found: {package_id}")
        if not package.is_active:
            raise ValueError(f"Package is inactive: {package.name}")
        amount = package.credits
    else:
        # Money already taken: honour what was bought (Codex #370 round 2).
        if credits <= 0:
            raise ValueError(f"credits must be positive, got {credits}")
        amount = credits
    package_name = package.name if package else package_id

    # Add credits as a non-expiring top-up lot; balance = live lot sum.
    _ensure_lots_backfilled(db, user)
    credit_lots.grant(db, user_id, amount, source="topup", expires_at=None)
    _sync_cached_balance(db, user)
    user.total_credits_purchased += amount

    # Create transaction record (positive amount for purchase)
    description = f"Purchased {package_name} ({amount} credits)"
    if payment_reference:
        description += f" - Payment: {payment_reference}"

    transaction = CreditTransaction(
        id=str(uuid.uuid4()),
        user_id=user_id,
        amount=amount,  # Positive for purchase
        transaction_type="purchase",
        description=description,
        reference_id=package_id,
        reference_type="purchase",
    )

    db.add(transaction)
    if commit:
        db.commit()
        db.refresh(transaction)
    else:
        # Persist within the caller's transaction (surfaces integrity errors now)
        # without ending it, so the caller can commit atomically with its own work.
        db.flush()

    return transaction


def refund_credits(
    db: Session,
    user_id: str,
    amount: int,
    description: str,
    reference_id: Optional[str] = None,
    reference_type: Optional[str] = None,
) -> CreditTransaction:
    """
    Refund credits to user (e.g., for failed operations).

    Args:
        db: Database session
        user_id: User ID
        amount: Number of credits to refund (positive number)
        description: Human-readable description
        reference_id: Optional reference to failed operation
        reference_type: Optional type (post_generation, research_tool)

    Returns:
        Created transaction record

    Raises:
        ValueError: If user not found or amount invalid
    """
    if amount <= 0:
        raise ValueError("Refund amount must be positive")

    # Get user
    user = db.query(User).filter(User.id == user_id).with_for_update().first()
    if not user:
        raise ValueError(f"User not found: {user_id}")

    # Add credits back as a non-expiring refund lot; balance = live lot sum.
    _ensure_lots_backfilled(db, user)
    credit_lots.grant(db, user_id, amount, source="refund", expires_at=None)
    _sync_cached_balance(db, user)
    user.total_credits_used -= amount  # Reverse the usage

    # Create transaction record (positive amount for refund)
    transaction = CreditTransaction(
        id=str(uuid.uuid4()),
        user_id=user_id,
        amount=amount,  # Positive for refund
        transaction_type="refund",
        description=description,
        reference_id=reference_id,
        reference_type=reference_type,
    )

    db.add(transaction)
    db.commit()
    db.refresh(transaction)

    return transaction


def admin_adjust_credits(
    db: Session,
    user_id: str,
    amount: int,
    description: str,
    admin_user_id: str,
) -> CreditTransaction:
    """
    Admin-only credit adjustment (positive or negative).

    Args:
        db: Database session
        user_id: Target user ID
        amount: Credits to add (positive) or remove (negative)
        description: Human-readable reason
        admin_user_id: Admin user making the adjustment

    Returns:
        Created transaction record

    Raises:
        ValueError: If user not found or the pool cannot cover a negative adjustment
        CreditPoolBusyError: If a negative adjustment kept losing races for the pool
    """
    if amount == 0:
        raise ValueError("Adjustment amount cannot be zero")

    # Same lock set as a spend: the target plus every un-migrated user (backfilled).
    user = _lock_for_spend(db, user_id)
    if not user:
        raise ValueError(f"User not found: {user_id}")

    # Positive → grant an admin lot (non-expiring). Negative → draw from the shared
    # pool through the same guarded atomic UPDATEs as a spend (Bug #316): an ORM
    # read-modify-write here could write a stale ``remaining`` back over a
    # concurrent spend that drew this user's lots while holding another user's lock.
    _ensure_lots_backfilled(db, user)
    if amount > 0:
        credit_lots.grant(db, user_id, amount, source="admin", expires_at=None)
    else:
        try:
            credit_lots.consume_pool(db, abs(amount))
        except credit_lots.InsufficientCreditsError:
            raise ValueError(f"Cannot adjust by {amount}. Pool balance: {pool_balance(db)}")
        except credit_lots.CreditPoolBusyError as exc:
            raise CreditPoolBusyError() from exc
        user.total_credits_used += abs(amount)

    _sync_cached_balance(db, user)

    # Create transaction record
    full_description = f"Admin adjustment by {admin_user_id}: {description}"

    transaction = CreditTransaction(
        id=str(uuid.uuid4()),
        user_id=user_id,
        amount=amount,
        transaction_type="admin_adjustment",
        description=full_description,
        reference_id=admin_user_id,
        reference_type="admin_adjustment",
    )

    db.add(transaction)
    db.commit()
    db.refresh(transaction)

    return transaction


def get_transactions(
    db: Session,
    user_id: str,
    limit: int = 50,
    offset: int = 0,
    transaction_type: Optional[str] = None,
) -> List[CreditTransaction]:
    """
    Get user's transaction history.

    Args:
        db: Database session
        user_id: User ID
        limit: Maximum number of transactions to return
        offset: Pagination offset
        transaction_type: Optional filter (purchase, deduction, refund, admin_adjustment)

    Returns:
        List of transactions, newest first
    """
    query = db.query(CreditTransaction).filter(CreditTransaction.user_id == user_id)

    if transaction_type:
        query = query.filter(CreditTransaction.transaction_type == transaction_type)

    transactions = (
        query.order_by(desc(CreditTransaction.created_at), desc(CreditTransaction.id))
        .limit(limit)
        .offset(offset)
        .all()
    )

    return transactions


def get_package_pricing(db: Session, package_type: Optional[str] = None) -> List[CreditPackage]:
    """
    Get available credit packages.

    Args:
        db: Database session
        package_type: Optional filter ('package' or 'additional')

    Returns:
        List of active packages, sorted by credits ascending
    """
    query = db.query(CreditPackage).filter(CreditPackage.is_active.is_(True))

    if package_type:
        query = query.filter(CreditPackage.package_type == package_type)

    packages = query.order_by(CreditPackage.credits).all()

    return packages


def get_credit_summary(db: Session, user_id: str) -> Dict:
    """
    Get comprehensive credit summary for a user.

    Args:
        db: Database session
        user_id: User ID

    Returns:
        Dictionary with balance, usage, and pricing info

    Raises:
        ValueError: If user not found
    """
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise ValueError(f"User not found: {user_id}")

    # Get transaction counts
    total_transactions = (
        db.query(CreditTransaction).filter(CreditTransaction.user_id == user_id).count()
    )

    recent_transactions = get_transactions(db, user_id, limit=10)

    # Get available packages
    standard_packages = get_package_pricing(db, package_type="package")
    additional_packages = get_package_pricing(db, package_type="additional")

    totals = pool_totals(db)
    summary = {
        "balance": pool_balance(db),  # shared instance pool (Bug #316)
        "total_purchased": totals["purchased"],
        "total_used": totals["used"],
        "is_enterprise": user.is_enterprise,
        "custom_credit_rate": user.custom_credit_rate,
        "enterprise_notes": user.enterprise_notes,
        "total_transactions": total_transactions,
        "recent_transactions": [
            {
                "id": t.id,
                "amount": t.amount,
                "type": t.transaction_type,
                "description": t.description,
                "created_at": t.created_at.isoformat() if t.created_at else None,
            }
            for t in recent_transactions
        ],
        "available_packages": {
            "standard": [
                {
                    "id": p.id,
                    "name": p.name,
                    "credits": p.credits,
                    "price_usd": p.price_usd,
                    "rate_per_credit": p.price_usd / p.credits,
                    "description": p.description,
                }
                for p in standard_packages
            ],
            "additional": [
                {
                    "id": p.id,
                    "name": p.name,
                    "credits": p.credits,
                    "price_usd": p.price_usd,
                    "rate_per_credit": p.price_usd / p.credits,
                    "description": p.description,
                }
                for p in additional_packages
            ],
        },
    }

    return summary


def estimate_cost(
    num_posts: int = 0,
    research_tools: Optional[List[str]] = None,
) -> Dict:
    """
    Estimate credit cost for a project.

    Args:
        num_posts: Number of blog posts (20 credits each)
        research_tools: List of research tool names

    Returns:
        Dictionary with breakdown and total credits

    Note:
        Research tool costs are defined in backend/pricing/credit_pricing.py
    """
    from backend.pricing.credit_pricing import (
        ADDITIONAL_CREDIT_RATE,
        RESEARCH_TOOL_COSTS,
        STANDARD_PACKAGE_RATE,
    )

    # Blog posts: 20 credits each
    post_credits = num_posts * 20

    # Research tools
    tool_credits = 0
    tool_breakdown = []

    if research_tools:
        for tool_name in research_tools:
            cost = RESEARCH_TOOL_COSTS.get(tool_name, 0)
            if cost > 0:
                tool_credits += cost
                tool_breakdown.append({"tool": tool_name, "credits": cost})

    total_credits = post_credits + tool_credits

    return {
        "posts": {
            "count": num_posts,
            "credits_each": 20,
            "total_credits": post_credits,
        },
        "research_tools": {"tools": tool_breakdown, "total_credits": tool_credits},
        "total_credits": total_credits,
        "estimated_cost_usd": {
            "standard_package": total_credits * STANDARD_PACKAGE_RATE,  # $0.50/credit
            "additional_credits": total_credits * ADDITIONAL_CREDIT_RATE,  # $1/credit
        },
    }
