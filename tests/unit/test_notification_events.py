"""notify_credits_expiring: one alert per active superuser per lot (ruling P1)."""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base
from backend.models import CreditLot, Notification, User
from backend.services.notification_events import notify_credits_expiring

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)


def _db():
    engine = create_engine(
        "sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def test_notifies_each_active_superuser_once_and_never_raises():
    db = _db()
    for uid, kw in (
        ("a", {"is_superuser": True}),
        ("b", {"is_superuser": True}),
        ("c", {"is_superuser": True, "is_active": False}),
        ("d", {"is_superuser": True, "is_deleted": True}),
        ("e", {}),
    ):
        db.add(User(id=uid, email=f"{uid}@x.com", hashed_password="x", **kw))
    lot = CreditLot(
        id="L1",
        user_id="e",
        source="allowance",
        amount=9,
        remaining=9,
        expires_at=NOW + timedelta(days=2),
    )
    db.add(lot)
    db.commit()
    notify_credits_expiring(db, lot)
    notify_credits_expiring(db, lot)
    rows = db.query(Notification).order_by(Notification.user_id).all()
    assert [r.user_id for r in rows] == ["a", "b"]
    assert all(r.dedupe_key == "credits_expiring:L1" for r in rows)
    assert "December 27, 2026" in rows[0].body and "9 credits" in rows[0].body
    with patch("backend.services.notification_events.notify", side_effect=RuntimeError):
        notify_credits_expiring(db, lot)  # must not raise
