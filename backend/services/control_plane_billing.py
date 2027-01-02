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
from urllib.parse import urlsplit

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


def _claim_recorded(db: Session) -> bool:
    """Whether a claim token row exists, readable or not (durable ownership marker)."""
    from backend.models.instance_config import InstanceConfig

    row = db.query(InstanceConfig).filter(InstanceConfig.key == _CLAIM_CONFIG_NAME).first()
    return row is not None and bool(row.value)


def _base_url() -> Optional[str]:
    """The configured control-plane URL if it is https with a host, else None.

    The org token rides on the first request, so a plain-http URL would send it in
    the clear whatever the server does next; it is never used.
    """
    base = settings.CONTROL_PLANE_URL.strip().rstrip("/")
    parts = urlsplit(base)
    return base if parts.scheme == "https" and parts.hostname else None


def is_managed(db: Session) -> bool:
    """Whether the control plane owns this instance's billing (Codex on #371).

    Ownership, not readiness: a control-plane URL is configured, or a claim token
    was written. Either way Stripe events for this instance go to the control plane,
    so its own checkout must stay closed even if the URL or token is unusable.
    """
    return bool(settings.CONTROL_PLANE_URL.strip()) or bool(_token(db)) or _claim_recorded(db)


def topups_ready(db: Session) -> bool:
    """Whether a top-up can actually be started: an https control-plane URL and a token."""
    return bool(_base_url() and _token(db))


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
    base = _base_url()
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
