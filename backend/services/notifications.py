"""Personal notifications: the never-raising ``notify()`` call (NOTIFICATIONS spec §8.2).

``notify()`` writes one in-app alert and, when the person wants email for that event and
has a verified address, queues an outbox row for the background loop. A notification
problem must never fail a publish, a generation or a spend, so every error is logged
and swallowed here — the one deliberate exception to "never swallow errors".
"""

import logging
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.models.notification import (
    OUTBOX_PENDING,
    Notification,
    NotificationEmailOutbox,
    NotificationPreference,
)
from backend.models.user import User

logger = logging.getLogger(__name__)

#: Event types, in spec §7 order.
EVENT_TYPES: tuple[str, ...] = (
    "publish_failed",
    "publish_outcome_unknown",
    "publish_succeeded",
    "generation_finished",
    "generation_failed",
    "media_finished",
    "media_failed",
    "credits_low",
    "credits_expiring",
)

#: Events emailed by default (spec §7 "Urgent" column).
URGENT: frozenset[str] = frozenset({"publish_failed", "publish_outcome_unknown", "credits_low"})

#: Settings labels, one per event type.
EVENT_LABELS: dict[str, str] = {
    "publish_failed": "A scheduled post didn't publish",
    "publish_outcome_unknown": "A post may not have gone out",
    "publish_succeeded": "A post was published",
    "generation_finished": "Content is ready",
    "generation_failed": "Generation didn't finish",
    "media_finished": "Image or video is ready",
    "media_failed": "Image or video couldn't be made",
    "credits_low": "Credits are running low",
    "credits_expiring": "Credits expire soon",
}


def email_enabled(db: Session, user_id: str, event_type: str) -> bool:
    """Whether ``user_id`` wants email for ``event_type``.

    The stored preference wins; with no row, the event's default (urgent → on).
    """
    pref = (
        db.query(NotificationPreference)
        .filter(
            NotificationPreference.user_id == user_id,
            NotificationPreference.event_type == event_type,
        )
        .first()
    )
    if pref is not None:
        return bool(pref.email_enabled)
    return event_type in URGENT


def notify(
    db: Session,
    *,
    user_id: str,
    event_type: str,
    dedupe_key: str,
    title: str,
    body: str,
    link: str,
) -> Optional[Notification]:
    """Record an alert for a user; never raises.

    Inserts the notification inside a savepoint. A clash on the unique
    ``(user_id, dedupe_key)`` returns ``None`` and does nothing else. When the person
    wants email for this event and is an active user with a verified address, a
    ``pending`` outbox row is queued in the same savepoint. The session is committed
    afterwards. Any other error rolls back only the savepoint, is logged at ERROR, and
    returns ``None``, leaving the caller's session usable.

    Args:
        db: Session to write through.
        user_id: Recipient.
        event_type: One of ``EVENT_TYPES``.
        dedupe_key: Unique per user; a repeat is a no-op.
        title: Fixed title (see ``notification_copy.render``).
        body: Fixed body.
        link: App-relative path the alert opens.

    Returns:
        The new ``Notification``, or ``None`` if it was a duplicate or failed.
    """
    try:
        with db.begin_nested():
            notification = Notification(
                user_id=user_id,
                event_type=event_type,
                title=title,
                body=body,
                link=link,
                dedupe_key=dedupe_key,
            )
            db.add(notification)
            db.flush()
            if email_enabled(db, user_id, event_type):
                user = db.get(User, user_id)
                if (
                    user is not None
                    and user.is_active
                    and not user.is_deleted
                    and user.email_verified
                    and user.email
                ):
                    db.add(
                        NotificationEmailOutbox(
                            notification_id=notification.id,
                            to_email=user.email,
                            status=OUTBOX_PENDING,
                            attempts=0,
                            next_attempt_at=datetime.now(timezone.utc),
                        )
                    )
    except IntegrityError:
        if not db.is_active:
            # The savepoint's own flush failed on the caller's pending rows, before the
            # savepoint opened: the whole transaction is dead, and only a full rollback
            # makes the session usable again (Codex review of be06de0).
            logger.exception("notify() flush of pending rows failed for event %s", event_type)
            try:
                db.rollback()
            except Exception:
                logger.exception("notify() rollback failed for event %s", event_type)
            return None
        # The savepoint is already rolled back. Only a clash on (user_id, dedupe_key)
        # is a quiet no-op; any other integrity failure is a real error.
        # The lookup gets its own savepoint: on Postgres a failed read aborts the
        # transaction, and rolling back to the savepoint recovers it without discarding
        # the caller's own pending work.
        try:
            with db.no_autoflush, db.begin_nested():
                duplicate = (
                    db.query(Notification.id)
                    .filter(Notification.user_id == user_id, Notification.dedupe_key == dedupe_key)
                    .first()
                )
        except Exception:
            logger.exception("notify() duplicate lookup failed for event %s", event_type)
            duplicate = None
        if duplicate is None:
            logger.exception("notify() integrity error for event %s", event_type)
        return None
    except Exception:
        logger.exception("notify() failed for event %s", event_type)
        return None
    try:
        db.commit()
    except Exception:
        # A failed commit leaves the session unusable until rolled back.
        try:
            db.rollback()
        except Exception:
            logger.exception("notify() rollback failed for event %s", event_type)
        logger.exception("notify() commit failed for event %s", event_type)
        return None
    return notification
