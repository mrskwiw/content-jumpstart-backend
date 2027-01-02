"""
Stripe payment service.

Handles all Stripe SDK calls: customer management, checkout sessions,
and payment fulfillment via webhooks.
"""

import json
import logging
import time
from typing import Optional

import stripe
from sqlalchemy.orm import Session

from backend.config import settings
from backend.models.stripe_payment import StripeCustomer, StripePayment
from backend.services import credit_service

logger = logging.getLogger(__name__)


def is_configured() -> bool:
    """True when payments can be both taken and fulfilled on this instance.

    Needs the secret key (to open a Checkout) AND the webhook signing secret (to
    trust the completion event). With only the key, a customer could pay for credits
    that no verified webhook can ever grant, so payments report as off (BUGS #370).
    """
    return bool((settings.STRIPE_SECRET_KEY or "").strip()) and bool(
        (settings.STRIPE_WEBHOOK_SECRET or "").strip()
    )


def _get_stripe():
    """Get configured Stripe client. Logs mode on first call."""
    stripe.api_key = settings.STRIPE_SECRET_KEY
    if settings.STRIPE_SECRET_KEY.startswith("sk_test_"):
        logger.info("Stripe mode: TEST")
    elif settings.STRIPE_SECRET_KEY.startswith("sk_live_"):
        logger.info("Stripe mode: LIVE")
    return stripe


def _retrieve_checkout_session(session_id: str) -> dict:
    """Ask Stripe for a Checkout Session (the one network call fulfillment trusts).

    A separate function so tests can replace it without a Stripe account.
    """
    session = _get_stripe().checkout.Session.retrieve(session_id)
    # StripeObject stopped being a dict in stripe-python v15; to_dict() exists on both.
    to_dict = getattr(session, "to_dict", None)
    return to_dict() if callable(to_dict) else dict(session)


def get_or_create_stripe_customer(db: Session, user) -> str:
    """
    Get existing Stripe Customer ID for user, or create a new one.
    Returns stripe_customer_id string.
    """
    existing = db.query(StripeCustomer).filter(StripeCustomer.user_id == user.id).first()
    if existing:
        return existing.stripe_customer_id

    s = _get_stripe()
    customer = s.Customer.create(
        email=user.email,
        name=getattr(user, "full_name", None),
        metadata={"user_id": user.id},
    )

    sc = StripeCustomer(user_id=user.id, stripe_customer_id=customer.id)
    db.add(sc)
    db.commit()
    return customer.id


def create_checkout_session(
    db: Session,
    user,
    package,
    success_url: str,
    cancel_url: str,
    project_id: Optional[str] = None,
) -> dict:
    """
    Create a Stripe Checkout Session for a credit package purchase.
    Returns dict with checkout_url and session_id.
    """
    s = _get_stripe()
    stripe_customer_id = get_or_create_stripe_customer(db, user)

    amount_cents = int(float(package.price_usd) * 100)
    metadata = {"user_id": user.id, "package_id": package.id}
    if project_id:
        metadata["project_id"] = project_id

    session = s.checkout.Session.create(
        customer=stripe_customer_id,
        line_items=[
            {
                "price_data": {
                    "currency": "usd",
                    "product_data": {"name": package.name},
                    "unit_amount": amount_cents,
                },
                "quantity": 1,
            }
        ],
        mode="payment",
        success_url=success_url,
        cancel_url=cancel_url,
        client_reference_id=user.id,
        metadata=metadata,
        idempotency_key=f"checkout_{user.id}_{package.id}_{int(time.time() // 300)}",
    )

    payment = StripePayment(
        user_id=user.id,
        stripe_session_id=session.id,
        package_id=package.id,
        amount_usd=float(package.price_usd),
        credits=package.credits,
        status="pending",
        metadata_json=json.dumps(metadata),
    )
    db.add(payment)
    db.commit()

    return {"checkout_url": session.url, "session_id": session.id}


def _confirms_payment(session: dict, session_id: str, amount_usd: float) -> bool:
    """Whether Stripe's own record of the session shows this payment made in full.

    The expected amount uses the same conversion as ``create_checkout_session``.
    """
    expected_cents = int(float(amount_usd) * 100)
    problems = []
    if session.get("id") != session_id:
        problems.append("session id differs")
    if session.get("payment_status") != "paid":
        problems.append(f"payment_status={session.get('payment_status')!r}")
    if session.get("amount_total") != expected_cents:
        problems.append(f"amount_total={session.get('amount_total')!r}, expected {expected_cents}")
    if str(session.get("currency") or "").lower() != "usd":
        problems.append(f"currency={session.get('currency')!r}")
    if problems:
        logger.warning(f"Webhook: not granting session {session_id}: {'; '.join(problems)}")
        return False
    return True


def fulfill_payment(db: Session, session_id: str) -> bool:
    """
    Idempotent payment fulfillment. Called by the webhook on
    checkout.session.completed and checkout.session.async_payment_succeeded.
    Returns True if credits were added; False if the session is unknown, already
    fulfilled, or Stripe does not confirm it paid in full (BUGS #370).

    Bug #177: Stripe retries webhooks, and two duplicate deliveries can arrive
    concurrently. A plain status check is not atomic: both could read
    ``status == "pending"`` and double-grant. Only the delivery whose conditional
    ``UPDATE ... SET status='completed' WHERE status='pending'`` affects the row may
    grant; the grant commits with that claim. No lock is held during the Stripe
    lookup (Codex #370 round 1).
    """
    payment = db.query(StripePayment).filter(StripePayment.stripe_session_id == session_id).first()
    if not payment:
        logger.warning(f"Webhook: StripePayment not found for session {session_id}")
        return False
    if payment.status == "completed":
        logger.info(f"Webhook: Payment {session_id} already completed (idempotency guard)")
        return False
    # Keep what the claim needs, then end the read so no pooled connection waits on
    # Stripe with us (Codex #370 round 2). expire_on_commit-safe: plain values only.
    payment_id = payment.id
    user_id = payment.user_id
    package_id = payment.package_id
    credits_bought = payment.credits
    amount_usd = payment.amount_usd
    db.rollback()
    if not credits_bought or credits_bought <= 0:
        # Without the count bought at checkout we'd fall back to the package's current
        # size. Grant nothing; the row stays pending for reconciliation (Codex #370 r3).
        logger.error(f"Webhook: payment {session_id} has no recorded credits; not settling")
        return False

    # BUGS #370: never grant on the event's word alone. Ask Stripe whether this
    # session was actually paid, for this payment's amount, in USD. This happens with
    # no lock held and nothing written, so a slow Stripe call blocks nobody. A lookup
    # failure raises: the webhook answers 500 and Stripe redelivers later.
    session = _retrieve_checkout_session(session_id)
    if not _confirms_payment(session, session_id, amount_usd):
        return False

    # Claim the payment with ONE conditional update: only the delivery that moves it
    # from pending to completed may grant. A duplicate delivery, overlapping or not,
    # updates zero rows (the database serializes the two updates on the row) and
    # grants nothing, on PostgreSQL and SQLite alike (Bug #177, Codex #370 round 1).
    try:
        claimed = (
            db.query(StripePayment)
            .filter(StripePayment.id == payment_id, StripePayment.status == "pending")
            .update({"status": "completed"}, synchronize_session=False)
        )
        if claimed != 1:
            db.rollback()
            logger.info(f"Webhook: Payment {session_id} already claimed by another delivery")
            return False
        # commit=False: the grant and the claim land in ONE commit, so a failed grant
        # rolls the claim back and a redelivery can try again.
        # Grant the credits recorded at checkout, not the package's current size.
        tx = credit_service.purchase_credits(
            db=db,
            user_id=user_id,
            package_id=package_id,
            payment_reference=session_id,
            commit=False,
            credits=credits_bought,
        )
        db.query(StripePayment).filter(StripePayment.id == payment_id).update(
            {"credit_transaction_id": str(tx.id) if tx else None}, synchronize_session=False
        )
        db.commit()
        logger.info(f"Webhook: Fulfilled payment {session_id}, added {credits_bought} credits")
        return True
    except Exception as e:
        logger.error(f"Webhook: Failed to fulfill payment {session_id}: {e}")
        db.rollback()
        raise


def expire_payment(db: Session, session_id: str) -> None:
    """Mark a payment as expired (checkout.session.expired webhook)."""
    payment = db.query(StripePayment).filter(StripePayment.stripe_session_id == session_id).first()
    if payment and payment.status == "pending":
        payment.status = "expired"
        db.commit()


def fail_checkout_session(db: Session, session_id: str) -> None:
    """Mark a pending payment failed (checkout.session.async_payment_failed).

    Conditional on ``pending``, so a late failure event can never undo a completed
    grant or an expiry.
    """
    db.query(StripePayment).filter(
        StripePayment.stripe_session_id == session_id, StripePayment.status == "pending"
    ).update({"status": "failed"}, synchronize_session=False)
    db.commit()


def create_billing_portal_session(db: Session, user, return_url: str) -> str:
    """
    Create a Stripe Customer Portal session for managing billing.
    Returns the portal URL to redirect the user to.
    """
    s = _get_stripe()
    stripe_customer_id = get_or_create_stripe_customer(db, user)
    session = s.billing_portal.Session.create(
        customer=stripe_customer_id,
        return_url=return_url,
    )
    return session.url


def fail_payment(db: Session, payment_intent_id: str) -> None:
    """Mark a payment as failed (payment_intent.payment_failed webhook)."""
    payment = (
        db.query(StripePayment)
        .filter(StripePayment.stripe_payment_intent == payment_intent_id)
        .first()
    )
    if payment and payment.status == "pending":
        payment.status = "failed"
        db.commit()
