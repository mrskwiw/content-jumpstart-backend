"""Event helpers that turn a domain event into personal notifications (NOTIFICATIONS spec §7).

Each helper never raises: a notification problem must not break the caller.
"""

import logging

from sqlalchemy.orm import Session

from backend.models import CreditLot, User
from backend.services.notification_copy import render
from backend.services.notifications import notify

logger = logging.getLogger(__name__)

#: Where an expiring-credit alert opens (Settings → Credits tab).
CREDITS_LINK = "/dashboard/settings?tab=credits"


def notify_credits_expiring(db: Session, lot: CreditLot) -> None:
    """Alert every active administrator that ``lot`` is about to expire.

    The dedupe key is per lot, so scanning the same lot again is a no-op.

    Args:
        db: Session to write through.
        lot: The expiring credit lot (``expires_at`` set, ``remaining`` > 0).
    """
    try:
        expires = lot.expires_at
        date_text = f"{expires:%B} {expires.day}, {expires.year}" if expires else "soon"
        title, body = render("credits_expiring", amount=lot.remaining, date=date_text)
        admin_ids = [
            uid
            for (uid,) in db.query(User.id)
            .filter(
                User.is_superuser.is_(True),
                User.is_active.is_(True),
                User.is_deleted.is_(False),
            )
            .all()
        ]
        for uid in admin_ids:
            notify(
                db,
                user_id=uid,
                event_type="credits_expiring",
                dedupe_key=f"credits_expiring:{lot.id}",
                title=title,
                body=body,
                link=CREDITS_LINK,
            )
    except Exception:  # noqa: BLE001 - alerts must never break the caller
        logger.exception("notify_credits_expiring failed for lot %s", getattr(lot, "id", "?"))
