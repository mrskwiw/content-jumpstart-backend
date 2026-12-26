"""Request/response models for the notifications API (NOTIFICATIONS spec §8.4)."""

from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, ConfigDict


class NotificationOut(BaseModel):
    """One alert as the bell and the notifications page show it."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    event_type: str
    title: str
    body: str
    link: str
    read_at: Optional[datetime] = None
    created_at: datetime


class NotificationListOut(BaseModel):
    """A page of alerts, newest first; ``next_cursor`` is null on the last page."""

    items: List[NotificationOut]
    next_cursor: Optional[str] = None


class UnreadCountOut(BaseModel):
    """How many unread alerts the caller has."""

    count: int


class PreferenceOut(BaseModel):
    """One event's email choice, with the default it falls back to."""

    event_type: str
    label: str
    email_enabled: bool
    default: bool


class PreferencesOut(BaseModel):
    """Every event type, in display order, with the caller's effective email choice."""

    events: List[PreferenceOut]
