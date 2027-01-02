"""
Stripe payment router.

Endpoints:
  POST   /api/stripe/checkout              — create checkout session
  GET    /api/stripe/payment-status/{id}   — poll payment status
  POST   /api/stripe/webhook               — Stripe webhook (no auth, sig verified)
  GET    /api/stripe/topup-options         — fixed top-up sizes (control-plane instances)
  POST   /api/stripe/topup                 — start a top-up through the control plane
"""

import json
import logging

import stripe
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from backend.config import settings
from backend.database import get_db
from backend.middleware.auth_dependency import get_current_user
from backend.models import User
from backend.models.stripe_payment import StripePayment
from backend.schemas.stripe_schemas import (
    BillingPortalRequest,
    BillingPortalResponse,
    CheckoutSessionRequest,
    CheckoutSessionResponse,
    PaymentHistoryItem,
    PaymentStatusResponse,
    StripeConfigResponse,
    TopupOptionsResponse,
    TopupRequest,
    TopupResponse,
)
from backend.services import account_state, control_plane_billing, stripe_service
from backend.utils.http_rate_limiter import standard_limiter

router = APIRouter()
logger = logging.getLogger(__name__)


def _require_subscription(db: Session) -> None:
    """Credits are sold only with an active subscription (owner rule, BUGS #373)."""
    if not account_state.has_active_subscription(db):
        raise HTTPException(
            status_code=409,
            detail="Credits can only be bought with an active subscription. Choose a plan first.",
        )


@router.get("/config", response_model=StripeConfigResponse)
async def get_stripe_config(current_user: User = Depends(get_current_user)):
    """Whether payments are available on this instance (no secrets are exposed)."""
    return StripeConfigResponse(enabled=stripe_service.is_configured())


@router.post("/checkout", response_model=CheckoutSessionResponse)
@standard_limiter.limit("20/hour")
async def create_checkout_session(
    request: Request,
    body: CheckoutSessionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Create a Stripe Checkout Session for a credit package."""
    from backend.models.credit import CreditPackage
    from backend.services import audit_service

    # Refund/Terms consent is enforced HERE (not just via the client checkbox,
    # which is trivially bypassable) so no purchase can proceed without it.
    if not body.accepted_terms:
        raise HTTPException(
            status_code=400,
            detail="You must accept the Terms of Service and Refund Policy to purchase.",
        )

    _require_subscription(db)
    # A control-plane instance buys through /topup: a payment here would be reported
    # to the control plane's webhook, never to this instance, and never credited.
    if control_plane_billing.is_managed(db):
        raise HTTPException(
            status_code=409,
            detail="Buy credits with the top-up options on the Credits tab.",
        )

    # Payments off (no STRIPE_SECRET_KEY): say so plainly instead of a misleading 502.
    if not stripe_service.is_configured():
        raise HTTPException(status_code=503, detail="Payments are not configured on this server")

    package = (
        db.query(CreditPackage)
        .filter(
            CreditPackage.id == body.package_id,
            CreditPackage.is_active.is_(True),
        )
        .first()
    )
    if not package:
        raise HTTPException(status_code=404, detail="Credit package not found")

    # Persist the accepted-terms consent (immutable audit trail) BEFORE creating
    # the session, so acceptance is provable independent of the client. This is
    # FAIL-CLOSED (raise_on_error): if we cannot record consent, the purchase does
    # not proceed — otherwise the audit trail could silently disappear.
    try:
        audit_service.log_action(
            db,
            user_id=current_user.id,
            user_email=getattr(current_user, "email", None),
            action="Accepted Terms & Refund Policy at checkout",
            action_type="system",
            resource_type="payment",
            resource_id=body.package_id,
            details=f"Consent version: {body.consent_version or 'unspecified'}",
            ip_address=audit_service.get_client_ip(request),
            metadata={
                "accepted_terms": True,
                "consent_version": body.consent_version,
                "package_id": body.package_id,
            },
            raise_on_error=True,
        )
    except Exception as e:
        logger.error(f"Failed to record checkout consent: {e}")
        raise HTTPException(
            status_code=503,
            detail="Could not record your consent; purchase not started. Please try again.",
        )

    try:
        result = stripe_service.create_checkout_session(
            db=db,
            user=current_user,
            package=package,
            success_url=body.success_url,
            cancel_url=body.cancel_url,
            project_id=body.project_id,
        )
        return CheckoutSessionResponse(**result)
    except stripe.error.StripeError as e:
        logger.error(f"Stripe error creating checkout session: {e}")
        raise HTTPException(status_code=502, detail="Payment service unavailable")


@router.get("/topup-options", response_model=TopupOptionsResponse)
async def get_topup_options(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """The fixed top-up sizes, and whether this instance can sell them (BUGS #371)."""
    return TopupOptionsResponse(
        enabled=control_plane_billing.topups_ready(db),
        managed=control_plane_billing.is_managed(db),
        subscribed=account_state.has_active_subscription(db),
        amounts=list(control_plane_billing.TOPUP_AMOUNTS),
        price_per_credit_usd=control_plane_billing.PRICE_PER_CREDIT_USD,
    )


@router.post("/topup", response_model=TopupResponse)
@standard_limiter.limit("20/hour")
async def create_topup(
    request: Request,
    body: TopupRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Start a credit top-up: the control plane creates the Stripe Checkout and, once
    Stripe confirms payment, grants the credits into this instance (BUGS #371)."""
    from backend.services import audit_service

    if not body.accepted_terms:
        raise HTTPException(
            status_code=400,
            detail="You must accept the Terms of Service and Refund Policy to purchase.",
        )
    _require_subscription(db)
    if body.credits not in control_plane_billing.TOPUP_AMOUNTS:
        sizes = ", ".join(f"{n:,}" for n in control_plane_billing.TOPUP_AMOUNTS)
        raise HTTPException(status_code=400, detail=f"Top-ups come in {sizes} credits.")
    if not control_plane_billing.topups_ready(db):
        raise HTTPException(status_code=503, detail="Top-ups are not available on this workspace")

    # Consent is recorded before checkout starts, fail-closed, as for /checkout.
    try:
        audit_service.log_action(
            db,
            user_id=current_user.id,
            user_email=getattr(current_user, "email", None),
            action="Accepted Terms & Refund Policy at checkout",
            action_type="system",
            resource_type="payment",
            resource_id=f"topup-{body.credits}",
            details=f"Consent version: {body.consent_version or 'unspecified'}",
            ip_address=audit_service.get_client_ip(request),
            metadata={
                "accepted_terms": True,
                "consent_version": body.consent_version,
                "credits": body.credits,
            },
            raise_on_error=True,
        )
    except Exception as e:
        logger.error(f"Failed to record top-up consent: {e}")
        raise HTTPException(
            status_code=503,
            detail="Could not record your consent; purchase not started. Please try again.",
        )

    try:
        url = await run_in_threadpool(control_plane_billing.start_topup, db, body.credits)
    except control_plane_billing.ControlPlaneError as e:
        raise HTTPException(status_code=502, detail=str(e))
    return TopupResponse(checkout_url=url)


@router.get("/payment-status/{session_id}", response_model=PaymentStatusResponse)
@standard_limiter.limit("60/hour")
async def get_payment_status(
    request: Request,
    session_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Poll payment status for a checkout session. Used by success page."""
    payment = (
        db.query(StripePayment)
        .filter(
            StripePayment.stripe_session_id == session_id,
            StripePayment.user_id == current_user.id,  # IDOR protection
        )
        .first()
    )
    if not payment:
        raise HTTPException(status_code=404, detail="Payment session not found")

    project_id = None
    if payment.metadata_json:
        try:
            project_id = json.loads(payment.metadata_json).get("project_id")
        except Exception:
            pass

    return PaymentStatusResponse(
        session_id=session_id,
        status=payment.status,
        credits=payment.credits,
        project_id=project_id,
    )


@router.post("/webhook", status_code=200)
async def stripe_webhook(request: Request, db: Session = Depends(get_db)):
    """
    Stripe webhook endpoint. Verifies signature and processes events.
    IMPORTANT: Must receive raw bytes — do NOT use a Pydantic body parameter.
    """
    body = await request.body()
    sig_header = request.headers.get("stripe-signature", "")

    # BUGS #370: an unsigned event is never trusted. Without a signing secret there
    # is no way to tell Stripe from anyone else, so refuse rather than guess.
    if not (settings.STRIPE_WEBHOOK_SECRET or "").strip():
        logger.error("Stripe webhook refused: STRIPE_WEBHOOK_SECRET is not configured")
        raise HTTPException(status_code=503, detail="Stripe webhooks are not configured")
    try:
        stripe.Webhook.construct_event(body, sig_header, settings.STRIPE_WEBHOOK_SECRET)
        # Read the event from the exact bytes just verified. construct_event's return
        # value is a StripeObject, which from stripe-python v15 has no dict .get(), so
        # every genuine event used to crash here with a 500 (found with BUGS #370).
        event = json.loads(body)
    except stripe.error.SignatureVerificationError:
        logger.warning("Stripe webhook signature verification failed")
        raise HTTPException(status_code=400, detail="Invalid signature")
    except Exception as e:
        logger.error(f"Webhook payload error: {e}")
        raise HTTPException(status_code=400, detail="Invalid payload")

    event_type = event.get("type", "")
    event_data = event.get("data", {}).get("object", {})

    logger.info(f"Stripe webhook received: {event_type}")

    # A delayed method (e.g. bank debit) completes the session unpaid and succeeds
    # later; fulfill_payment checks payment_status with Stripe either way.
    if event_type in ("checkout.session.completed", "checkout.session.async_payment_succeeded"):
        session_id = event_data.get("id")
        if session_id:
            try:
                # fulfill_payment makes a blocking Stripe call; keep it off the event
                # loop so a slow Stripe doesn't stall other requests (Codex #370).
                await run_in_threadpool(stripe_service.fulfill_payment, db, session_id)
            except Exception as e:
                logger.error(f"Failed to fulfill payment for session {session_id}: {e}")
                raise HTTPException(status_code=500, detail="Fulfillment failed")

    elif event_type == "checkout.session.async_payment_failed":
        session_id = event_data.get("id")
        if session_id:
            await run_in_threadpool(stripe_service.fail_checkout_session, db, session_id)

    elif event_type == "checkout.session.expired":
        session_id = event_data.get("id")
        if session_id:
            stripe_service.expire_payment(db, session_id)

    elif event_type == "payment_intent.payment_failed":
        pi_id = event_data.get("id")
        if pi_id:
            stripe_service.fail_payment(db, pi_id)

    return {"received": True}


@router.get("/payments", response_model=list[PaymentHistoryItem])
async def list_payments(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return Stripe payment history for the current user."""
    payments = (
        db.query(StripePayment)
        .filter(StripePayment.user_id == current_user.id)
        .order_by(StripePayment.created_at.desc())
        .limit(50)
        .all()
    )
    return [
        PaymentHistoryItem(
            id=p.id,
            session_id=p.stripe_session_id,
            amount_usd=p.amount_usd,
            credits=p.credits,
            status=p.status,
            package_id=p.package_id,
            created_at=p.created_at,
        )
        for p in payments
    ]


@router.post("/portal", response_model=BillingPortalResponse)
@standard_limiter.limit("10/hour")
async def create_billing_portal(
    request: Request,
    body: BillingPortalRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Create a Stripe Customer Portal session and return the URL."""
    try:
        portal_url = stripe_service.create_billing_portal_session(
            db=db,
            user=current_user,
            return_url=body.return_url,
        )
        return BillingPortalResponse(portal_url=portal_url)
    except stripe.error.StripeError as e:
        logger.error(f"Stripe error creating billing portal: {e}")
        raise HTTPException(status_code=502, detail="Payment service unavailable")
