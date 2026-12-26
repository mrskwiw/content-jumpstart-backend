"""Personal notifications (NOTIFICATIONS spec §8.1).

``Notification`` is one in-app alert for one user. ``NotificationEmailOutbox`` is the
queue the background loop drains to email the urgent ones. ``NotificationPreference``
holds a person's per-event email choice; a missing row means the event's default.
"""

import uuid

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.sql import func

from backend.database import Base

OUTBOX_PENDING = "pending"
OUTBOX_SENDING = "sending"
OUTBOX_SENT = "sent"
OUTBOX_FAILED = "failed"


class Notification(Base):
    """One alert for one user, unique per (user, dedupe_key)."""

    __tablename__ = "notifications"
    __table_args__ = (
        UniqueConstraint("user_id", "dedupe_key", name="uq_notifications_user_dedupe"),
        Index("ix_notifications_user_created", "user_id", text("created_at DESC")),
        Index(
            "ix_notifications_user_unread",
            "user_id",
            postgresql_where=text("read_at IS NULL"),
            sqlite_where=text("read_at IS NULL"),
        ),
    )

    id = Column(String, primary_key=True, default=lambda: f"nt-{uuid.uuid4().hex[:12]}")
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    event_type = Column(String(50), nullable=False)
    title = Column(String(255), nullable=False)
    body = Column(Text, nullable=False)
    link = Column(String(500), nullable=False)  # app-relative path
    read_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    dedupe_key = Column(String(255), nullable=False)


class NotificationEmailOutbox(Base):
    """A queued email for a notification (``pending`` → ``sending`` → ``sent``/``failed``)."""

    __tablename__ = "notification_email_outbox"
    __table_args__ = (
        Index("ix_notification_outbox_status_next", "status", "next_attempt_at"),
        Index("ix_notification_outbox_notification", "notification_id"),
    )

    id = Column(String, primary_key=True, default=lambda: f"no-{uuid.uuid4().hex[:12]}")
    notification_id = Column(
        String, ForeignKey("notifications.id", ondelete="CASCADE"), nullable=False
    )
    to_email = Column(String(255), nullable=False)
    status = Column(String(16), nullable=False, default=OUTBOX_PENDING)
    attempts = Column(Integer, nullable=False, default=0)
    next_attempt_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    lease_until = Column(DateTime(timezone=True), nullable=True)
    sent_at = Column(DateTime(timezone=True), nullable=True)
    last_error_code = Column(String(64), nullable=True)  # short code, never provider text


class NotificationPreference(Base):
    """A person's email choice for one event type."""

    __tablename__ = "notification_preferences"

    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    event_type = Column(String(50), primary_key=True)
    email_enabled = Column(Boolean, nullable=False)
