"""Pydantic schemas for Stripe payment endpoints."""

from datetime import datetime
from typing import Optional
from pydantic import BaseModel, ConfigDict


class CheckoutSessionRequest(BaseModel):
    package_id: str
    success_url: str
    cancel_url: str
    project_id: Optional[str] = None
    # Refund/Terms consent — enforced server-side (a client-only checkbox is
    # bypassable). Must be True; the accepted version is persisted for audit.
    accepted_terms: bool = False
    consent_version: Optional[str] = None

    model_config = ConfigDict(extra="forbid")


class CheckoutSessionResponse(BaseModel):
    checkout_url: str
    session_id: str


class PaymentStatusResponse(BaseModel):
    session_id: str
    status: str  # pending | completed | failed | expired
    credits: Optional[int] = None
    project_id: Optional[str] = None


class PaymentHistoryItem(BaseModel):
    id: str
    session_id: str
    amount_usd: Optional[float] = None
    credits: Optional[int] = None
    status: str
    package_id: Optional[str] = None
    created_at: datetime


class BillingPortalRequest(BaseModel):
    return_url: str

    model_config = ConfigDict(extra="forbid")


class BillingPortalResponse(BaseModel):
    portal_url: str


class TopupRequest(BaseModel):
    """Buy a fixed-size credit top-up through the control plane (BUGS #371)."""

    credits: int
    accepted_terms: bool = False
    consent_version: Optional[str] = None

    model_config = ConfigDict(extra="forbid")


class TopupOptionsResponse(BaseModel):
    """What this instance can sell as a top-up. ``enabled`` False hides the offer.

    ``managed``: the control plane owns billing here, so the instance's own packages
    can't be sold even when top-ups are not ready. ``subscribed``: False means no
    credits are sold at all until there is an active subscription (BUGS #373).
    """

    enabled: bool
    managed: bool
    subscribed: bool
    amounts: list[int]
    price_per_credit_usd: int


class TopupResponse(BaseModel):
    checkout_url: str


class StripeConfigResponse(BaseModel):
    """Public payments availability flag; never carries keys."""

    enabled: bool
