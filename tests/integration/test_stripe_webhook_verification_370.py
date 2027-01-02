"""BUGS #370: the instance's Stripe webhook must never grant credits on an unverified event.

Before the fix, with ``STRIPE_WEBHOOK_SECRET`` unset the webhook parsed any POST body
as a trusted event, and ``fulfill_payment`` granted the package's credits for any
pending session id without asking Stripe whether it was paid. A signed-in user could
start a checkout, skip paying, and post a fake ``checkout.session.completed``.

Now: no secret means the webhook refuses (503) and payments report as off; a signed
event is fulfilled only after Stripe confirms the session is paid for the expected
amount in USD.
"""

import hashlib
import hmac
import json
import time

import pytest

from backend.config import settings
from backend.models import User
from backend.models.credit import CreditPackage
from backend.models.stripe_payment import StripePayment
from backend.services import stripe_service
from backend.utils.auth import create_access_token, get_password_hash

WHSEC = "whsec_test_370_signing_secret"  # pragma: allowlist secret
SESSION = "cs_test_370"
PW = "Zx9!qWmp7Kt#"  # pragma: allowlist secret


@pytest.fixture
def buyer(db_session):
    user = User(
        id="user-370",
        email="buyer370@example.com",
        hashed_password=get_password_hash(PW),
        full_name="Buyer",
        is_active=True,
        is_superuser=False,
        credit_balance=0,
        total_credits_purchased=0,
    )
    db_session.add(user)
    db_session.add(
        CreditPackage(id="pkg-370", name="Top-up 100", credits=100, price_usd=100.0, is_active=True)
    )
    db_session.commit()
    db_session.refresh(user)
    return user


@pytest.fixture
def pending(db_session, buyer):
    payment = StripePayment(
        id="spay-370",
        user_id=buyer.id,
        stripe_session_id=SESSION,
        package_id="pkg-370",
        amount_usd=100.0,
        credits=100,
        status="pending",
    )
    db_session.add(payment)
    db_session.commit()
    return payment


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setattr(settings, "STRIPE_SECRET_KEY", "sk_test_370")  # pragma: allowlist secret
    monkeypatch.setattr(settings, "STRIPE_WEBHOOK_SECRET", WHSEC)


def _stripe_session(monkeypatch, **fields):
    """Replace the call that asks Stripe about a session; record what was asked."""
    asked: list[str] = []
    session = {
        "id": SESSION,
        "payment_status": "paid",
        "amount_total": 10_000,
        "currency": "usd",
        **fields,
    }

    def fake(session_id: str) -> dict:
        asked.append(session_id)
        return session

    monkeypatch.setattr(stripe_service, "_retrieve_checkout_session", fake)
    return asked


def _event(event_type: str = "checkout.session.completed") -> bytes:
    return json.dumps(
        {
            "id": "evt_370",
            "object": "event",
            "type": event_type,
            "data": {"object": {"id": SESSION, "object": "checkout.session"}},
        }
    ).encode()


def _signed(payload: bytes, secret: str = WHSEC) -> dict:
    ts = int(time.time())
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    return {"stripe-signature": f"t={ts},v1={sig}", "content-type": "application/json"}


def _balance(db_session, buyer) -> int:
    db_session.expire_all()
    return db_session.get(User, buyer.id).credit_balance


def _status(db_session) -> str:
    db_session.expire_all()
    return db_session.get(StripePayment, "spay-370").status


def test_unsigned_event_is_refused_when_no_secret_is_set(
    client, db_session, buyer, pending, monkeypatch
):
    monkeypatch.setattr(settings, "STRIPE_SECRET_KEY", "sk_test_370")  # pragma: allowlist secret
    monkeypatch.setattr(settings, "STRIPE_WEBHOOK_SECRET", "")
    _stripe_session(monkeypatch)
    r = client.post(
        "/api/stripe/webhook", content=_event(), headers={"content-type": "application/json"}
    )
    assert r.status_code == 503, r.text
    assert _balance(db_session, buyer) == 0
    assert _status(db_session) == "pending"


def test_a_bad_signature_is_rejected(client, db_session, buyer, pending, configured, monkeypatch):
    _stripe_session(monkeypatch)
    r = client.post(
        "/api/stripe/webhook", content=_event(), headers=_signed(_event(), "whsec_wrong")
    )
    assert r.status_code == 400, r.text
    assert _balance(db_session, buyer) == 0


def test_a_signed_event_for_a_paid_session_grants_once(
    client, db_session, buyer, pending, configured, monkeypatch
):
    asked = _stripe_session(monkeypatch)
    body = _event()
    assert (
        client.post("/api/stripe/webhook", content=body, headers=_signed(body)).status_code == 200
    )
    assert (
        client.post("/api/stripe/webhook", content=body, headers=_signed(body)).status_code == 200
    )
    assert asked and asked[0] == SESSION  # Stripe was asked, not the event trusted
    assert _balance(db_session, buyer) == 100  # once, not twice
    assert _status(db_session) == "completed"


@pytest.mark.parametrize(
    "fields",
    [
        {"payment_status": "unpaid"},
        {"payment_status": "no_payment_required"},
        {"amount_total": 100},  # $1 paid for a $100 package
        {"currency": "eur"},
        {"id": "cs_test_someone_else"},
    ],
    ids=["unpaid", "no-payment", "wrong-amount", "wrong-currency", "wrong-session"],
)
def test_a_signed_event_grants_nothing_unless_stripe_confirms_the_payment(
    client, db_session, buyer, pending, configured, monkeypatch, fields
):
    _stripe_session(monkeypatch, **fields)
    body = _event()
    r = client.post("/api/stripe/webhook", content=body, headers=_signed(body))
    assert r.status_code == 200, r.text  # acknowledged, so Stripe doesn't retry forever
    assert _balance(db_session, buyer) == 0
    assert _status(db_session) == "pending"


def test_a_delayed_payment_is_fulfilled_when_it_succeeds(
    client, db_session, buyer, pending, configured, monkeypatch
):
    _stripe_session(monkeypatch)
    body = _event("checkout.session.async_payment_succeeded")
    assert (
        client.post("/api/stripe/webhook", content=body, headers=_signed(body)).status_code == 200
    )
    assert _balance(db_session, buyer) == 100


def test_a_stripe_lookup_failure_is_retried_not_granted(
    client, db_session, buyer, pending, configured, monkeypatch
):
    def boom(session_id: str) -> dict:
        raise RuntimeError("stripe unavailable")

    monkeypatch.setattr(stripe_service, "_retrieve_checkout_session", boom)
    body = _event()
    r = client.post("/api/stripe/webhook", content=body, headers=_signed(body))
    assert r.status_code == 500  # Stripe retries the delivery later
    assert _balance(db_session, buyer) == 0
    assert _status(db_session) == "pending"


def test_payments_are_off_without_a_webhook_secret(client, db_session, buyer, monkeypatch):
    # A checkout that can never be fulfilled must not take money.
    monkeypatch.setattr(settings, "STRIPE_SECRET_KEY", "sk_test_370")  # pragma: allowlist secret
    monkeypatch.setattr(settings, "STRIPE_WEBHOOK_SECRET", "")
    hdr = {"Authorization": f"Bearer {create_access_token(data={'sub': buyer.id})}"}
    assert client.get("/api/stripe/config", headers=hdr).json() == {"enabled": False}
    r = client.post(
        "/api/stripe/checkout",
        json={
            "package_id": "pkg-370",
            "success_url": "https://x.test/ok",
            "cancel_url": "https://x.test/no",
            "accepted_terms": True,
        },
        headers=hdr,
    )
    assert r.status_code == 503, r.text


# ── Codex round 1 ────────────────────────────────────────────────────────────────


def test_a_delivery_that_overlaps_another_grants_once(db_session, buyer, pending, monkeypatch):
    """A second worker finishes the grant while this one waits on Stripe."""
    from sqlalchemy.orm import Session as OrmSession

    other_worker_ran = []

    def slow_lookup(session_id: str) -> dict:
        if not other_worker_ran:
            other_worker_ran.append(True)
            with OrmSession(bind=db_session.get_bind()) as other:
                assert stripe_service.fulfill_payment(other, session_id) is True
        return {"id": SESSION, "payment_status": "paid", "amount_total": 10_000, "currency": "usd"}

    monkeypatch.setattr(stripe_service, "_retrieve_checkout_session", slow_lookup)
    assert stripe_service.fulfill_payment(db_session, SESSION) is False
    assert _balance(db_session, buyer) == 100  # granted once, by the other worker


def test_the_stripe_lookup_runs_off_the_event_loop(
    client, db_session, buyer, pending, configured, monkeypatch
):
    """A blocking Stripe call on the event-loop thread would stall every request on it."""
    import asyncio

    where: list[str] = []

    def lookup(session_id: str) -> dict:
        try:
            asyncio.get_running_loop()
            where.append("event loop")
        except RuntimeError:
            where.append("worker thread")
        return {"id": SESSION, "payment_status": "paid", "amount_total": 10_000, "currency": "usd"}

    monkeypatch.setattr(stripe_service, "_retrieve_checkout_session", lookup)
    body = _event()
    assert (
        client.post("/api/stripe/webhook", content=body, headers=_signed(body)).status_code == 200
    )
    assert where == ["worker thread"]
    assert _balance(db_session, buyer) == 100


def test_a_delayed_payment_that_fails_is_marked_failed(
    client, db_session, buyer, pending, configured, monkeypatch
):
    _stripe_session(monkeypatch, payment_status="unpaid")
    body = _event()
    assert (
        client.post("/api/stripe/webhook", content=body, headers=_signed(body)).status_code == 200
    )
    assert _status(db_session) == "pending"
    body = _event("checkout.session.async_payment_failed")
    assert (
        client.post("/api/stripe/webhook", content=body, headers=_signed(body)).status_code == 200
    )
    assert _status(db_session) == "failed"
    assert _balance(db_session, buyer) == 0


def test_a_late_failure_never_undoes_a_completed_grant(
    client, db_session, buyer, pending, configured, monkeypatch
):
    _stripe_session(monkeypatch)
    body = _event()
    assert (
        client.post("/api/stripe/webhook", content=body, headers=_signed(body)).status_code == 200
    )
    body = _event("checkout.session.async_payment_failed")
    assert (
        client.post("/api/stripe/webhook", content=body, headers=_signed(body)).status_code == 200
    )
    assert _status(db_session) == "completed"
    assert _balance(db_session, buyer) == 100


# ── Codex round 2 ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("change", ["resized", "retired"])
def test_the_credits_bought_are_granted_even_if_the_package_changed(
    db_session, buyer, pending, monkeypatch, change
):
    pkg = db_session.get(CreditPackage, "pkg-370")
    if change == "resized":
        pkg.credits = 999
    else:
        pkg.is_active = False
    db_session.commit()
    _stripe_session(monkeypatch)
    assert stripe_service.fulfill_payment(db_session, SESSION) is True
    assert _balance(db_session, buyer) == 100  # what the buyer paid for, exactly once
    assert stripe_service.fulfill_payment(db_session, SESSION) is False
    assert _balance(db_session, buyer) == 100


def test_no_transaction_is_held_open_while_asking_stripe(db_session, buyer, pending, monkeypatch):
    held: list[bool] = []

    def lookup(session_id: str) -> dict:
        held.append(db_session.in_transaction())
        return {"id": SESSION, "payment_status": "paid", "amount_total": 10_000, "currency": "usd"}

    monkeypatch.setattr(stripe_service, "_retrieve_checkout_session", lookup)
    assert stripe_service.fulfill_payment(db_session, SESSION) is True
    assert held == [False]  # the pooled connection was released before the network call


# ── Codex round 3 ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("recorded", [None, 0])
def test_a_payment_with_no_recorded_credits_is_never_settled(
    db_session, buyer, pending, monkeypatch, recorded
):
    # Without the count bought at checkout, settling would fall back to the package's
    # current size: grant nothing and leave the row for reconciliation instead.
    pending.credits = recorded
    db_session.commit()
    _stripe_session(monkeypatch)
    assert stripe_service.fulfill_payment(db_session, SESSION) is False
    assert _balance(db_session, buyer) == 0
    db_session.refresh(pending)
    assert pending.status == "pending"


def test_a_delayed_failure_is_recorded_off_the_event_loop(
    client, db_session, buyer, pending, configured, monkeypatch
):
    import asyncio

    where: list[str] = []
    real = stripe_service.fail_checkout_session

    def spy(db, session_id):
        try:
            asyncio.get_running_loop()
            where.append("event loop")
        except RuntimeError:
            where.append("worker thread")
        return real(db, session_id)

    monkeypatch.setattr(stripe_service, "fail_checkout_session", spy)
    body = _event("checkout.session.async_payment_failed")
    assert (
        client.post("/api/stripe/webhook", content=body, headers=_signed(body)).status_code == 200
    )
    assert where == ["worker thread"]
