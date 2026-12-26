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


# ── credits_low (spec §7.1 "Low credits") ─────────────────────────────────────


def _pool_db(balance):
    """An admin with a legacy flat balance (backfilled into a lot on first spend)."""
    db = _db()
    db.add(
        User(
            id="adm",
            email="adm@x.com",
            hashed_password="x",
            is_superuser=True,
            email_verified=True,
            credit_balance=balance,
        )
    )
    db.add(User(id="ops", email="ops@x.com", hashed_password="x", credit_balance=0))
    db.commit()
    return db


def test_credits_low_downward_crossing_once_per_day():
    from backend.services import credit_service

    db = _pool_db(120)
    credit_service.deduct_credits(db, "ops", 10, "spend")  # 120 -> 110: still above
    assert db.query(Notification).count() == 0
    credit_service.deduct_credits(db, "ops", 20, "spend")  # 110 -> 90: crossing
    rows = db.query(Notification).all()
    assert [(r.user_id, r.event_type) for r in rows] == [("adm", "credits_low")]
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    assert rows[0].dedupe_key == f"credits_low:{day}"
    assert "90 credits left" in rows[0].body
    assert rows[0].link == "/dashboard/settings?tab=credits"

    credit_service.refund_credits(db, "ops", 30, "refund")  # back to 120: no re-arm
    credit_service.deduct_credits(db, "ops", 30, "spend")  # second crossing, same day
    assert db.query(Notification).count() == 1

    # Already below on a new day: a further spend is not a crossing.
    with patch("backend.services.notification_events._utc_day", return_value="2099-01-01"):
        credit_service.deduct_credits(db, "ops", 10, "spend")  # 90 -> 80
    assert db.query(Notification).count() == 1


def test_credits_low_never_raises_and_spend_still_commits():
    from backend.services import credit_service
    from backend.services.notification_events import check_credits_low

    db = _pool_db(120)
    with patch("backend.services.notification_events.notify", side_effect=RuntimeError):
        credit_service.deduct_credits(db, "ops", 50, "spend")
    assert credit_service.pool_balance(db) == 70
    with patch("backend.services.credit_service.pool_balance", side_effect=RuntimeError("db gone")):
        check_credits_low(db, 500)  # must not raise
    assert db.query(Notification).count() == 0


# ── helper fallbacks ──────────────────────────────────────────────────────────


def test_helper_fallbacks_and_errors_never_raise():
    from types import SimpleNamespace

    from backend.models import Client, Project
    from backend.services.notification_events import (
        notify_generation,
        notify_media,
        notify_publish_outcome,
    )

    db = _db()
    db.add(User(id="own", email="own@x.com", hashed_password="x"))
    db.add(Client(id="c1", user_id="own", name="Acme"))
    db.add(Project(id="p1", user_id="own", client_id="c1", name="Launch"))
    db.commit()

    # A post with only a project: the client name comes through the project.
    sp = SimpleNamespace(
        id="sp1",
        user_id="own",
        client_id=None,
        project_id="p1",
        platform="linkedin",
        status="posted",
        retry_count=0,
    )
    notify_publish_outcome(db, sp, automatic=True, outcome_unknown=False)
    # A run with no debit: the project's owner is the recipient.
    notify_generation(db, SimpleNamespace(id="r1", project_id="p1"), ok=True, count=3)
    # A run whose project is gone: nobody to tell.
    notify_generation(db, SimpleNamespace(id="r2", project_id="gone"), ok=False)
    # A job with neither project nor client opens the dashboard.
    notify_media(
        db,
        SimpleNamespace(id="j1", user_id="own", project_id=None, client_id=None, kind="tts"),
        ok=True,
    )
    rows = {r.dedupe_key: r for r in db.query(Notification).all()}
    assert set(rows) == {"publish_succeeded:sp1:0", "generation_finished:r1", "media_finished:j1"}
    assert rows["publish_succeeded:sp1:0"].body == "Your LinkedIn post for Acme is live."
    assert rows["generation_finished:r1"].user_id == "own"
    assert rows["media_finished:j1"].link == "/dashboard"
    assert "your project" in rows["media_finished:j1"].body

    # A broken input is logged, never raised.
    notify_publish_outcome(db, object(), automatic=True, outcome_unknown=True)
    notify_generation(db, object(), ok=True)
    notify_media(db, object(), ok=False)
    assert db.query(Notification).count() == 3


def test_a_failed_balance_snapshot_never_blocks_the_spend():
    from backend.models import CreditTransaction
    from backend.services import credit_lots, credit_service

    db = _pool_db(120)
    with patch("backend.services.credit_service.pool_balance", side_effect=RuntimeError("db blip")):
        credit_service.deduct_credits(db, "ops", 50, "spend")
    assert credit_lots.pool_available(db) == 70
    assert db.query(CreditTransaction).count() == 1
    # The check needs no balance read: the debit hands it the pair.
    assert [r.dedupe_key.split(":")[0] for r in db.query(Notification).all()] == ["credits_low"]


def test_check_credits_low_with_a_balance_read_before():
    from backend.services import credit_service
    from backend.services.notification_events import check_credits_low

    db = _pool_db(120)
    credit_service.deduct_credits(db, "ops", 10, "spend")  # 110, no crossing
    check_credits_low(db)  # neither figure: nothing checked
    check_credits_low(db, 50)  # already below before: nothing
    assert db.query(Notification).count() == 0
    with patch(
        "backend.services.credit_service.pool_balance", return_value=40
    ):  # caller read 110 before a spend that left 40
        check_credits_low(db, 110)
    assert [r.body for r in db.query(Notification).all()] == [
        "Your workspace has 40 credits left. Add credits so scheduled work doesn't stop."
    ]


def test_credits_low_sees_its_own_crossing_when_another_spend_commits_first():
    """Both spends commit before either check: the pair comes from the debit itself."""
    from backend.services import credit_service
    from backend.services.notification_events import check_credits_low

    db = _pool_db(105)
    credit_service.deduct_credits(db, "ops", 1, "warm up")  # backfill: 104 in lots
    calls = []
    with patch(
        "backend.services.notification_events.check_credits_low",
        side_effect=lambda *a, **k: calls.append((a, k)),
    ):
        credit_service.deduct_credits(db, "ops", 10, "a")  # 104 -> 94: crosses
        credit_service.deduct_credits(db, "ops", 10, "b")  # 94 -> 84
    assert db.query(Notification).count() == 0
    for args, kwargs in calls:  # the checks run late, after both commits
        check_credits_low(*args, **kwargs)
    rows = db.query(Notification).all()
    assert len(rows) == 1 and "94 credits left" in rows[0].body
