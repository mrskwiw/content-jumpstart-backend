"""BUGS #373: credits are sold only with an active subscription (owner, 2027-01-02)."""

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from backend.routers import stripe_checkout
from backend.schemas.stripe_schemas import CheckoutSessionRequest, TopupRequest
from backend.services import account_state
from backend.services import control_plane_billing as cpb

_topup = getattr(stripe_checkout.create_topup, "__wrapped__", stripe_checkout.create_topup)
_checkout = getattr(
    stripe_checkout.create_checkout_session, "__wrapped__", stripe_checkout.create_checkout_session
)


@pytest.fixture
def account(monkeypatch):
    """Set the instance's state and trial end; record any checkout that starts."""
    from backend.services import audit_service

    config: dict[str, str] = {}
    started: list[int] = []
    monkeypatch.setattr(
        account_state, "get_instance_config", lambda db, key, default=None: config.get(key, default)
    )
    monkeypatch.setattr(cpb, "topups_ready", lambda db: True)
    monkeypatch.setattr(cpb, "is_managed", lambda db: False)
    monkeypatch.setattr(
        cpb, "start_topup", lambda db, credits: started.append(credits) or "https://pay"
    )
    monkeypatch.setattr(audit_service, "log_action", lambda *a, **k: None)
    monkeypatch.setattr(audit_service, "get_client_ip", lambda request: "1.2.3.4")

    def _set(state: str, days: int) -> list[int]:
        config["account_state"] = state
        config["trial_ends_at"] = (datetime.now(UTC) + timedelta(days=days)).isoformat()
        return started

    return _set


def _buy_topup():
    body = TopupRequest(credits=100, accepted_terms=True)
    return _topup(MagicMock(), body, MagicMock(), MagicMock(id="u1", email="u@x.com"))


NOT_SUBSCRIBED = [
    ("trial", 5),
    ("trial", -1),
    ("expired", -40),
    ("past_due", -40),
    ("suspended", -40),
]


@pytest.mark.parametrize("state,days", NOT_SUBSCRIBED)
@pytest.mark.asyncio
async def test_no_checkout_starts_without_an_active_subscription(account, state, days):
    started = account(state, days)
    package = CheckoutSessionRequest(
        package_id="p", success_url="https://a/s", cancel_url="https://a/c", accepted_terms=True
    )
    for attempt in (
        _buy_topup(),
        _checkout(MagicMock(), package, MagicMock(), MagicMock(id="u1")),
    ):
        with pytest.raises(HTTPException) as ei:
            await attempt
        assert ei.value.status_code == 409
        assert "active subscription" in str(ei.value.detail)
    assert started == []
    options = await stripe_checkout.get_topup_options(MagicMock(), MagicMock(id="u1"))
    assert options.subscribed is False


@pytest.mark.asyncio
async def test_a_subscriber_can_buy(account):
    started = account("active", -40)
    assert (await _buy_topup()).checkout_url == "https://pay"
    assert started == [100]
    options = await stripe_checkout.get_topup_options(MagicMock(), MagicMock(id="u1"))
    assert options.subscribed is True


def test_a_lapsed_customer_keeps_access_until_the_credits_run_out(account, monkeypatch):
    # Owner, 2027-01-02: no sale, but credits already paid for stay usable.
    account("expired", -40)
    monkeypatch.setattr(account_state, "account_credits", lambda db: 1)
    assert account_state.is_gated(MagicMock()) is False
    assert account_state.is_spendable(MagicMock()) is True
    monkeypatch.setattr(account_state, "account_credits", lambda db: 0)
    assert account_state.is_gated(MagicMock()) is True
