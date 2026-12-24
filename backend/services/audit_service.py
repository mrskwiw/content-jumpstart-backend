"""Audit logging service — write immutable AuditLog entries after successful operations."""

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from fastapi import Request
from sqlalchemy.orm import Session

from backend.models.audit_log import AuditLog
from backend.utils.http_rate_limiter import get_real_ip

logger = logging.getLogger(__name__)

# An identical event (same actor, action, resource, status) inside this window is the
# same event reported twice (a double-submit or a route that logs on two paths): keep one.
_DEDUPE_WINDOW = timedelta(seconds=2)


def get_client_ip(request: Request) -> str:
    """Client IP for an audit entry, by the rate limiter's rule (``get_real_ip``).

    CF-Connecting-IP, then the right-most X-Forwarded-For hop, then the socket peer;
    never the client-forgeable left-most hop. Empty when there is nothing to report.
    """
    headers = request.headers
    if not (headers.get("CF-Connecting-IP") or headers.get("X-Forwarded-For") or request.client):
        return ""
    return get_real_ip(request)


def mask_email(address: str) -> str:
    """Mask an address for an audit row: first character, ``***``, then ``@domain``.

    ``jane@example.com`` becomes ``j***@example.com``. Anything that is not a usable
    ``local@domain`` (blank, no ``@``, empty local part or domain) becomes ``***`` so a
    malformed value is never echoed back.
    """
    local, sep, domain = (address or "").strip().partition("@")
    if not sep or not local or not domain:
        return "***"
    return f"{local[0]}***@{domain}"


def _is_duplicate(
    db: Session,
    user_id: Optional[str],
    action: str,
    resource_type: str,
    resource_id: Optional[str],
    status: str,
    details: Optional[str] = None,
) -> bool:
    """True when the same event was already written within ``_DEDUPE_WINDOW`` (Bug #314)."""
    since = datetime.now(tz=timezone.utc) - _DEDUPE_WINDOW
    q = db.query(AuditLog.id).filter(
        AuditLog.action == action,
        AuditLog.resource_type == resource_type,
        AuditLog.status == status,
        AuditLog.created_at >= since,
    )
    q = (
        q.filter(AuditLog.details == details)
        if details is not None
        else q.filter(AuditLog.details.is_(None))
    )
    q = q.filter(AuditLog.user_id == user_id) if user_id else q.filter(AuditLog.user_id.is_(None))
    q = (
        q.filter(AuditLog.resource_id == resource_id)
        if resource_id
        else q.filter(AuditLog.resource_id.is_(None))
    )
    return q.first() is not None


def record(
    db: Session,
    actor: Any,
    *,
    action: str,
    action_type: str,
    resource_type: str,
    resource_id: object = None,
    resource_name: object = None,
    details: Optional[str] = None,
    request: Optional[Request] = None,
    status: str = "success",
) -> None:
    """Fire-and-forget audit entry for ``actor`` (a User), filling the user fields and IP.

    ``resource_id`` / ``resource_name`` accept ORM column values and are stringified.
    """
    log_action(
        db,
        user_id=getattr(actor, "id", None),
        user_email=getattr(actor, "email", None),
        user_name=getattr(actor, "full_name", None) or getattr(actor, "email", None),
        action=action,
        action_type=action_type,
        resource_type=resource_type,
        resource_id=None if resource_id is None else str(resource_id),
        resource_name=None if resource_name is None else str(resource_name),
        details=details,
        ip_address=get_client_ip(request) if request is not None else None,
        status=status,
    )


def log_action(
    db: Session,
    *,
    user_id: Optional[str] = None,
    user_email: Optional[str] = None,
    user_name: Optional[str] = None,
    action: str,
    action_type: str,
    resource_type: str,
    resource_id: Optional[str] = None,
    resource_name: Optional[str] = None,
    details: Optional[str] = None,
    ip_address: Optional[str] = None,
    status: str = "success",
    metadata: Optional[Dict[str, Any]] = None,
    raise_on_error: bool = False,
) -> None:
    """Write a single AuditLog entry.

    By default this is fire-and-forget: errors are caught and logged but never
    raised, so audit failures never break the underlying operation.

    Set ``raise_on_error=True`` when the audit entry is itself load-bearing and
    the operation must be **fail-closed** (e.g. recording checkout consent — if we
    cannot persist that the buyer accepted the Terms, the purchase must not
    proceed). In that mode a write failure rolls back and re-raises.

    Args:
        db: SQLAlchemy session. A new commit is issued for the audit entry.
        user_id: ID of the acting user (None for system events).
        user_email: User email — denormalised for display after account deletion.
        user_name: User full name — denormalised.
        action: Human-readable action string, e.g. "Created client".
        action_type: Enum-style string: create|update|delete|export|security|system.
        resource_type: Affected resource category: client|project|post|deliverable|brief.
        resource_id: Primary key of the affected resource.
        resource_name: Display-only label (no raw PII stored).
        details: Longer description or context.
        ip_address: Requester IP address.
        status: Outcome — success|failed|warning.
        metadata: Arbitrary JSON (before/after diffs, counts, reasons, etc.).
    """
    try:
        # A required (fail-closed) entry is the record itself: never skip it as a
        # duplicate, so it never runs the lookup. For any other entry a lookup error
        # lands in the handler below and is suppressed like a write error.
        if not raise_on_error and _is_duplicate(
            db, user_id, action, resource_type, resource_id, status, details
        ):
            return
        entry = AuditLog(
            id=f"al-{uuid.uuid4().hex[:12]}",
            user_id=user_id,
            user_email=user_email,
            user_name=user_name,
            action=action,
            action_type=action_type,
            resource_type=resource_type,
            resource_id=resource_id,
            resource_name=resource_name,
            details=details,
            ip_address=ip_address,
            status=status,
            extra_metadata=metadata,
        )
        db.add(entry)
        db.commit()
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass
        if raise_on_error:
            logger.error("audit_service.log_action: failed to write required entry — re-raising")
            raise
        logger.exception("audit_service.log_action: failed to write entry — suppressing")
