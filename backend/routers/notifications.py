"""Personal notifications API (NOTIFICATIONS spec §8.4).

Every route is scoped to the signed-in user. Responses carry one person's alerts, so
they are marked ``Cache-Control: no-store`` like the other per-user session routes.
"""

import base64
import binascii
from datetime import datetime, timezone
from typing import Dict, Optional, Tuple, cast

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import StrictBool
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth_dependency import get_current_user
from backend.models import Notification, NotificationPreference, User
from backend.schemas.notifications import (
    NotificationListOut,
    NotificationOut,
    PreferenceOut,
    PreferencesOut,
    UnreadCountOut,
)
from backend.services.notifications import EVENT_LABELS, EVENT_TYPES, URGENT, email_enabled
from backend.utils.http_rate_limiter import READ_LIMIT, WRITE_LIMIT, standard_limiter
from backend.utils.no_store_route import NoStoreRoute

router = APIRouter(route_class=NoStoreRoute)

DEFAULT_LIMIT = 30
MAX_LIMIT = 100


def _as_utc(value: datetime) -> datetime:
    """Treat a naive datetime (SQLite) as UTC."""
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def encode_cursor(created_at: datetime, row_id: str) -> str:
    """Opaque cursor for the row after which the next page starts."""
    raw = f"{_as_utc(created_at).isoformat()}|{row_id}"
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii")


def decode_cursor(cursor: str) -> Tuple[datetime, str]:
    """Parse a cursor from :func:`encode_cursor`; 422 when it is anything else."""
    try:
        raw = base64.urlsafe_b64decode(cursor.encode("ascii")).decode("utf-8")
        stamp, row_id = raw.split("|", 1)
        if not row_id:
            raise ValueError("empty id")
        return _as_utc(datetime.fromisoformat(stamp)), row_id
    except (ValueError, UnicodeError, binascii.Error) as exc:
        raise HTTPException(status_code=422, detail="Invalid cursor") from exc


@router.get("", response_model=NotificationListOut)
@standard_limiter.limit(READ_LIMIT)
def list_notifications(
    request: Request,
    limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
    before: Optional[str] = Query(None, description="Cursor from a previous page"),
    unread_only: bool = Query(False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> NotificationListOut:
    """The caller's alerts, newest first, ``limit`` at a time."""
    query = db.query(Notification).filter(Notification.user_id == current_user.id)
    if unread_only:
        query = query.filter(Notification.read_at.is_(None))
    if before is not None:
        at, row_id = decode_cursor(before)
        query = query.filter(
            or_(
                Notification.created_at < at,
                and_(Notification.created_at == at, Notification.id < row_id),
            )
        )
    rows = (
        query.order_by(Notification.created_at.desc(), Notification.id.desc())
        .limit(limit + 1)
        .all()
    )
    page = rows[:limit]
    next_cursor = (
        encode_cursor(cast(datetime, page[-1].created_at), cast(str, page[-1].id))
        if len(rows) > limit
        else None
    )
    return NotificationListOut(
        items=[NotificationOut.model_validate(r) for r in page], next_cursor=next_cursor
    )


@router.get("/unread-count", response_model=UnreadCountOut)
@standard_limiter.limit(READ_LIMIT)
def unread_count(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> UnreadCountOut:
    """How many of the caller's alerts are unread."""
    count = (
        db.query(Notification)
        .filter(Notification.user_id == current_user.id, Notification.read_at.is_(None))
        .count()
    )
    return UnreadCountOut(count=count)


@router.post("/read-all", status_code=status.HTTP_204_NO_CONTENT)
@standard_limiter.limit(WRITE_LIMIT)
def mark_all_read(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Response:
    """Mark every unread alert of the caller read."""
    db.query(Notification).filter(
        Notification.user_id == current_user.id, Notification.read_at.is_(None)
    ).update({Notification.read_at: datetime.now(timezone.utc)}, synchronize_session=False)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _preferences_out(db: Session, user_id: str) -> PreferencesOut:
    return PreferencesOut(
        events=[
            PreferenceOut(
                event_type=event,
                label=EVENT_LABELS[event],
                email_enabled=email_enabled(db, user_id, event),
                default=event in URGENT,
            )
            for event in EVENT_TYPES
        ]
    )


@router.get("/preferences", response_model=PreferencesOut)
@standard_limiter.limit(READ_LIMIT)
def get_preferences(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> PreferencesOut:
    """The caller's email choice for every event type."""
    return _preferences_out(db, cast(str, current_user.id))


@router.put("/preferences", response_model=PreferencesOut)
@standard_limiter.limit(WRITE_LIMIT)
def put_preferences(
    request: Request,
    body: Dict[str, StrictBool],
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> PreferencesOut:
    """Set email on or off per event type; unknown event types are a 422 (nothing saved)."""
    unknown = sorted(set(body) - set(EVENT_TYPES))
    if unknown:
        raise HTTPException(status_code=422, detail=f"Unknown event type: {', '.join(unknown)}")
    user_id = cast(str, current_user.id)
    existing = {
        p.event_type: p
        for p in db.query(NotificationPreference).filter(NotificationPreference.user_id == user_id)
    }
    for event, enabled in body.items():
        pref = existing.get(event)
        if pref is None:
            db.add(NotificationPreference(user_id=user_id, event_type=event, email_enabled=enabled))
        else:
            pref.email_enabled = enabled
    db.commit()
    return _preferences_out(db, user_id)


@router.post("/{notification_id}/read", status_code=status.HTTP_204_NO_CONTENT)
@standard_limiter.limit(WRITE_LIMIT)
def mark_read(
    request: Request,
    notification_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Response:
    """Mark one alert read (keeps the first read time). 404 for another user's or a missing id."""
    row = (
        db.query(Notification)
        .filter(Notification.id == notification_id, Notification.user_id == current_user.id)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Notification not found")
    if row.read_at is None:
        row.read_at = datetime.now(timezone.utc)  # type: ignore[assignment]
        db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
