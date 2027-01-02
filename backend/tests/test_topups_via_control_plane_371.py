"""BUGS #371: credit top-ups on a managed instance go through the control plane.

Stripe signs each webhook endpoint with its own secret and allows 16 per account,
so instances can't each have one. The control plane owns the one webhook; the
instance asks it for a Checkout URL with the org token written at claim time.
"""

from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from backend.routers import stripe_checkout
from backend.schemas.stripe_schemas import CheckoutSessionRequest, TopupRequest
from backend.services import control_plane_billing as cpb

_topup = getattr(stripe_checkout.create_topup, "__wrapped__", stripe_checkout.create_topup)
_options = stripe_checkout.get_topup_options
_legacy = getattr(
    stripe_checkout.create_checkout_session, "__wrapped__", stripe_checkout.create_checkout_session
)

CP = "https://cp.example.com"
TOKEN = "cp-org-token"  # pragma: allowlist secret


@pytest.fixture
def managed(monkeypatch):
    """An instance the control plane manages: its URL in env, its token in the DB."""
    monkeypatch.setattr(cpb.settings, "CONTROL_PLANE_URL", CP)
    monkeypatch.setattr(
        cpb,
        "get_instance_config",
        lambda db, key, default=None: TOKEN if key == "control_plane_token" else default,
    )


@pytest.fixture
def unmanaged(monkeypatch):
    monkeypatch.setattr(cpb.settings, "CONTROL_PLANE_URL", "")
    monkeypatch.setattr(cpb, "get_instance_config", lambda db, key, default=None: default)
    monkeypatch.setattr(cpb, "_claim_recorded", lambda db: False)


def _legacy_body() -> CheckoutSessionRequest:
    return CheckoutSessionRequest(
        package_id="pkg-1",
        success_url="https://app/s",
        cancel_url="https://app/c",
        accepted_terms=True,
    )


# ── Codex round 3: ownership vs readiness, https only ────────────────────────────


@pytest.mark.parametrize(
    "url,token,row",
    [
        ("", TOKEN, True),  # claimed, but the URL never reached this deployment
        (CP, "", True),  # claimed, but the token can't be read (decrypt gave "")
        ("http://cp.example.com", TOKEN, True),  # an insecure URL
        (CP, None, False),  # provisioned by the control plane, not yet claimed
    ],
    ids=["no-url", "unreadable-token", "http-url", "unclaimed-slot"],
)
@pytest.mark.asyncio
async def test_a_control_plane_workspace_never_falls_back_to_its_own_checkout(
    monkeypatch, control_plane, audit, url, token, row
):
    monkeypatch.setattr(cpb.settings, "CONTROL_PLANE_URL", url)
    monkeypatch.setattr(
        cpb,
        "get_instance_config",
        lambda db, key, default=None: token if key == "control_plane_token" else default,
    )
    monkeypatch.setattr(cpb, "_claim_recorded", lambda db: row)
    monkeypatch.setattr(
        stripe_checkout.stripe_service.settings,
        "STRIPE_SECRET_KEY",
        "sk_test_x",  # pragma: allowlist secret
    )
    with pytest.raises(HTTPException) as ei:
        await _legacy(MagicMock(), _legacy_body(), MagicMock(), MagicMock(id="u1"))
    assert ei.value.status_code == 409
    # ...and top-ups say they're unavailable rather than half-working, sending nothing.
    opts = await _options(MagicMock(), MagicMock(id="u1"))
    assert opts.enabled is False and opts.managed is True
    with pytest.raises(HTTPException) as ei:
        await _topup(MagicMock(), _body(500), MagicMock(), MagicMock(id="u1"))
    assert ei.value.status_code == 503
    assert control_plane[0] == []


def test_the_token_is_never_sent_over_plain_http(monkeypatch, control_plane):
    monkeypatch.setattr(cpb.settings, "CONTROL_PLANE_URL", "http://cp.example.com")
    monkeypatch.setattr(cpb, "get_instance_config", lambda db, key, default=None: TOKEN)
    with pytest.raises(cpb.ControlPlaneError):
        cpb.start_topup(MagicMock(), 500)
    assert control_plane[0] == []


@pytest.fixture
def control_plane(monkeypatch):
    """Record the outbound call; answer with a Stripe Checkout URL."""
    calls: list[dict] = []
    answer = {"status": 200, "json": {"checkout_url": "https://checkout.stripe.com/c/pay/cs_1"}}

    def post(url, *, json, headers, timeout, allow_redirects):
        calls.append(
            {
                "url": url,
                "json": json,
                "headers": headers,
                "timeout": timeout,
                "redirects": allow_redirects,
            }
        )
        resp = MagicMock(status_code=answer["status"])
        resp.json.return_value = answer["json"]
        return resp

    monkeypatch.setattr(cpb.requests, "post", post)
    return calls, answer


def _body(credits: int, accepted: bool = True) -> TopupRequest:
    return TopupRequest(credits=credits, accepted_terms=accepted, consent_version="2026-07-27")


@pytest.fixture
def audit():
    with (
        patch("backend.services.audit_service.log_action") as log_action,
        patch("backend.services.audit_service.get_client_ip", return_value="1.2.3.4"),
    ):
        yield log_action


# ── options ──────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_options_offer_fixed_sizes_at_a_dollar_each(managed):
    opts = await _options(MagicMock(), MagicMock(id="u1"))
    assert opts.enabled is True
    assert opts.amounts == [100, 500, 1000, 2500]
    assert opts.price_per_credit_usd == 1


@pytest.mark.asyncio
async def test_options_are_off_on_an_instance_nobody_manages(unmanaged):
    opts = await _options(MagicMock(), MagicMock(id="u1"))
    assert opts.enabled is False and opts.managed is False


@pytest.mark.asyncio
async def test_options_are_off_before_the_instance_is_claimed(monkeypatch):
    monkeypatch.setattr(cpb.settings, "CONTROL_PLANE_URL", CP)
    monkeypatch.setattr(cpb, "get_instance_config", lambda db, key, default=None: default)
    assert (await _options(MagicMock(), MagicMock(id="u1"))).enabled is False


# ── starting a top-up ────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_topup_asks_the_control_plane_for_checkout(managed, control_plane, audit):
    calls, _ = control_plane
    resp = await _topup(MagicMock(), _body(500), MagicMock(), MagicMock(id="u1", email="u@x.com"))
    assert resp.checkout_url == "https://checkout.stripe.com/c/pay/cs_1"
    assert calls == [
        {
            "url": f"{CP}/checkout/topup",
            "json": {"credits": 500},
            "headers": {"Authorization": f"Bearer {TOKEN}"},
            "timeout": cpb.TIMEOUT_SECONDS,
            "redirects": False,
        }
    ]
    meta = audit.call_args.kwargs["metadata"]
    assert meta["accepted_terms"] is True and meta["credits"] == 500


@pytest.mark.asyncio
async def test_a_topup_needs_consent(managed, control_plane, audit):
    with pytest.raises(HTTPException) as ei:
        await _topup(MagicMock(), _body(500, accepted=False), MagicMock(), MagicMock(id="u1"))
    assert ei.value.status_code == 400
    assert control_plane[0] == []


@pytest.mark.parametrize("credits", [0, -100, 1, 250, 3000])
@pytest.mark.asyncio
async def test_only_the_offered_sizes_are_accepted(managed, control_plane, audit, credits):
    with pytest.raises(HTTPException) as ei:
        await _topup(MagicMock(), _body(credits), MagicMock(), MagicMock(id="u1"))
    assert ei.value.status_code == 400
    assert control_plane[0] == [] and not audit.called


@pytest.mark.asyncio
async def test_a_topup_on_an_unmanaged_instance_is_unavailable(unmanaged, control_plane, audit):
    with pytest.raises(HTTPException) as ei:
        await _topup(MagicMock(), _body(500), MagicMock(), MagicMock(id="u1"))
    assert ei.value.status_code == 503
    assert control_plane[0] == []


@pytest.mark.parametrize(
    "status,payload",
    [
        (200, {"checkout_url": "http://checkout.stripe.com/insecure"}),
        (200, {"checkout_url": "javascript:alert(1)"}),
        (200, {}),
        (401, {"detail": "Invalid or missing control-plane token"}),
        (503, {"detail": "Checkout is not configured"}),
        (302, {}),
    ],
)
@pytest.mark.asyncio
async def test_a_bad_answer_from_the_control_plane_is_a_502(
    managed, control_plane, audit, status, payload
):
    control_plane[1].update(status=status, json=payload)
    with pytest.raises(HTTPException) as ei:
        await _topup(MagicMock(), _body(500), MagicMock(), MagicMock(id="u1"))
    assert ei.value.status_code == 502
    assert "http" not in str(ei.value.detail).lower()  # no upstream URL or body leaks out


@pytest.mark.asyncio
async def test_an_unreachable_control_plane_is_a_502(managed, monkeypatch, audit):
    def down(*a, **k):
        raise cpb.requests.ConnectionError("no route")

    monkeypatch.setattr(cpb.requests, "post", down)
    with pytest.raises(HTTPException) as ei:
        await _topup(MagicMock(), _body(500), MagicMock(), MagicMock(id="u1"))
    assert ei.value.status_code == 502


# ── the instance's own Stripe checkout ───────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_managed_instance_refuses_its_own_stripe_checkout(managed, monkeypatch):
    # Its payments would land at no webhook it can verify (BUGS #371).
    monkeypatch.setattr(
        stripe_checkout.stripe_service.settings,
        "STRIPE_SECRET_KEY",
        "sk_test_x",  # pragma: allowlist secret
    )
    body = CheckoutSessionRequest(
        package_id="pkg-1",
        success_url="https://app/s",
        cancel_url="https://app/c",
        accepted_terms=True,
    )
    with pytest.raises(HTTPException) as ei:
        await _legacy(MagicMock(), body, MagicMock(), MagicMock(id="u1"))
    assert ei.value.status_code == 409
