"""MEDIA-FOLLOWUPS C: one row per claimed request, for idempotency and duplicates.

A request claims its (user, scope, idempotency key) before doing any work, so a
key is never worked on twice; ``request_hash`` lets an identical request sent
under another key be refused for a short window. See
``backend/services/request_records.py``.
"""

from sqlalchemy import Column, DateTime, ForeignKey, Index, String, UniqueConstraint

from backend.database import Base

#: Lifecycle of a record.
STATUSES = ("in_progress", "completed", "failed")


class RequestRecord(Base):
    """A claimed request: in progress, completed (with its result), or failed."""

    __tablename__ = "request_records"
    __table_args__ = (
        UniqueConstraint("user_id", "scope", "idempotency_key", name="uq_request_records_key"),
        Index("ix_request_records_hash", "user_id", "scope", "request_hash", "created_at"),
        {"extend_existing": True},
    )

    id = Column(String, primary_key=True)
    user_id = Column(String, ForeignKey("users.id"), nullable=False)
    scope = Column(String, nullable=False)  # image_posts (visuals later)
    idempotency_key = Column(String, nullable=True)
    request_hash = Column(String, nullable=False)  # sha256 of the canonical request
    status = Column(String, nullable=False, default="in_progress")
    result_ref = Column(String, nullable=True)  # the run id
    # Set explicitly in UTC by the service (claim time / last change), never by
    # the server, so the stale and window comparisons share one clock.
    # created_at is also the attempt token: complete / fail / release_completed
    # match it by equality, so its precision and timezone must round-trip exactly
    # (microseconds, UTC); never truncate it or let the database default it.
    created_at = Column(DateTime(timezone=True), nullable=False)
    updated_at = Column(DateTime(timezone=True), nullable=False)
