"""Credit top-ups through the control plane (BUGS #371).

Stripe signs each webhook endpoint with its own secret, and an account has at most
16 endpoints, so managed instances cannot each receive Stripe events. The control
plane owns the one webhook: an instance asks it for a Checkout URL, authenticating
with the per-org token the control plane wrote into ``instance_config`` at claim
time, and the control plane grants the credits into this instance's database when
Stripe confirms payment.
"""

import logging
from typing import Optional

import requests
from sqlalchemy.orm import Session

from backend.config import settings
from backend.services.settings_service import get_instance_config

logger = logging.getLogger(__name__)

#: Fixed top-up sizes at $1 a credit (owner decision 2027-01-01). Must match the
#: control plane's ``checkout.TOPUP_AMOUNTS``, which refuses any other size.
TOPUP_AMOUNTS: tuple[int, ...] = (100, 500, 1_000, 2_500)
PRICE_PER_CREDIT_USD = 1
TIMEOUT_SECONDS = 15.0
_CLAIM_CONFIG_NAME = "control_plane_token"


class ControlPlaneError(Exception):
    """The control plane could not start a checkout; the message is safe to show."""


def _token(db: Session) -> Optional[str]:
    return get_instance_config(db, _CLAIM_CONFIG_NAME) or None


def is_managed(db: Session) -> bool:
    """Whether a control plane manages this instance: its URL is set and it has claimed us."""
    return bool(settings.CONTROL_PLANE_URL.strip() and _token(db))


def start_topup(db: Session, credits: int) -> str:
    """Ask the control plane for a Stripe Checkout URL for ``credits`` credits.

    Args:
        db: Database session (reads the control-plane token).
        credits: One of :data:`TOPUP_AMOUNTS`; the caller validates it.

    Returns:
        The https Checkout URL to send the buyer to.

    Raises:
        ControlPlaneError: unreachable, refused, or an answer that is not an https URL.
    """
    base = settings.CONTROL_PLANE_URL.strip().rstrip("/")
    token = _token(db)
    if not base or not token:
        raise ControlPlaneError("Top-ups are not available on this workspace")
    try:
        resp = requests.post(
            f"{base}/checkout/topup",
            json={"credits": credits},
            headers={"Authorization": f"Bearer {token}"},
            timeout=TIMEOUT_SECONDS,
            allow_redirects=False,
        )
    except requests.RequestException as exc:
        logger.error("Control plane unreachable for top-up: %s", type(exc).__name__)
        raise ControlPlaneError("The billing service is unavailable; please try again") from exc
    if resp.status_code != 200:
        logger.error("Control plane refused top-up: HTTP %s", resp.status_code)
        raise ControlPlaneError("The billing service could not start checkout")
    try:
        url = resp.json().get("checkout_url")
    except (ValueError, AttributeError):
        url = None
    # Only ever redirect the buyer to an https URL we were actually given.
    if not isinstance(url, str) or not url.startswith("https://"):
        logger.error("Control plane returned no usable checkout URL")
        raise ControlPlaneError("The billing service could not start checkout")
    return url
