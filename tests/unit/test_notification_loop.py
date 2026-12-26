"""Notification background loop: outbox claim/send, expiring-credit scan, cleanup (spec §8.3)."""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.config import settings
from backend.database import Base
from backend.models import CreditLot, Notification, NotificationEmailOutbox, User
from backend.services import notification_loop as nl

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
FOOTER = (
    "You're getting this because email is on for this alert. "
    "Change it in Settings → Notifications."
)


def _naive(dt):
    """SQLite hands back naive UTC; compare like with like."""
    return dt.replace(tzinfo=None) if dt is not None else None


@pytest.fixture(autouse=True)
def _reset_module_state(monkeypatch):
    monkeypatch.setattr(nl, "_last_expiring_run", None)
    monkeypatch.setattr(nl, "_last_cleanup_run", None)
    monkeypatch.setattr(nl, "_warned_no_transport", False)
    monkeypatch.setattr(nl, "_warned_base_url", False)
    monkeypatch.delenv("APP_BASE_URL", raising=False)


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()
    Base.metadata.drop_all(engine)


def _user(db, uid="u1", *, active=True, deleted=False, superuser=False):
    u = User(
        id=uid,
        email=f"{uid}@example.com",
        hashed_password="x",
        is_active=active,
        is_deleted=deleted,
        is_superuser=superuser,
        email_verified=True,
    )
    db.add(u)
    db.commit()
    return u


def _row(db, *, uid="u1", status="pending", next_at=None, lease=None, attempts=0, key="k1"):
    n = Notification(
        user_id=uid,
        event_type="publish_failed",
        title="Post <failed>",
        body="It & didn't go out.",
        link="/dashboard/calendar",
        dedupe_key=key,
    )
    db.add(n)
    db.flush()
    r = NotificationEmailOutbox(
        notification_id=n.id,
        to_email=f"{uid}@example.com",
        status=status,
        attempts=attempts,
        next_attempt_at=next_at or NOW - timedelta(minutes=1),
        lease_until=lease,
    )
    db.add(r)
    db.commit()
    return r


def _email_system(ok=True, can_deliver=True):
    inst = MagicMock()
    inst.can_deliver.return_value = can_deliver
    inst.send_email.return_value = (ok, "detail with secret-ish text")
    cls = MagicMock(return_value=inst)
    return cls, inst


# ---- claim -------------------------------------------------------------------------


def test_claim_sets_lease_and_sending(db):
    _user(db)
    r = _row(db)
    claimed = nl.claim_outbox(db, NOW)
    assert [c.id for c in claimed] == [r.id]
    db.refresh(r)
    assert r.status == "sending"
    assert _naive(r.lease_until) == _naive(
        NOW + timedelta(minutes=settings.NOTIFICATION_LEASE_MINUTES)
    )


def test_claim_skips_rows_not_yet_due_and_finished(db):
    _user(db)
    _row(db, next_at=NOW + timedelta(minutes=5), key="future")
    _row(db, status="sent", key="done")
    _row(db, status="failed", key="dead")
    assert nl.claim_outbox(db, NOW) == []


def test_claim_respects_limit(db):
    _user(db)
    for i in range(3):
        _row(db, key=f"k{i}")
    assert len(nl.claim_outbox(db, NOW, limit=2)) == 2


def test_two_claims_never_share_a_row(tmp_path):
    url = f"sqlite:///{tmp_path / 'claims.db'}"
    e1 = create_engine(url)
    Base.metadata.create_all(e1)
    e2 = create_engine(url)
    s1, s2 = sessionmaker(bind=e1)(), sessionmaker(bind=e2)()
    try:
        _user(s1)
        ids = {_row(s1, key=f"k{i}").id for i in range(3)}
        first = nl.claim_outbox(s1, NOW)
        second = nl.claim_outbox(s2, NOW)
        assert {r.id for r in first} == ids
        assert second == []
    finally:
        s1.close()
        s2.close()
        e1.dispose()
        e2.dispose()


def test_expired_lease_reclaimed(db):
    _user(db)
    stale = _row(db, status="sending", lease=NOW - timedelta(seconds=1), key="stale")
    live = _row(db, status="sending", lease=NOW + timedelta(minutes=1), key="live")
    got = {r.id for r in nl.claim_outbox(db, NOW)}
    assert got == {stale.id}
    assert live.id not in got


# ---- send --------------------------------------------------------------------------


def test_send_success_marks_sent_with_idempotency_key_equal_row_id(db):
    _user(db)
    r = _row(db)
    cls, inst = _email_system(ok=True)
    with patch.object(nl, "EmailSystem", cls):
        nl.send_one(db, r, NOW)
    db.refresh(r)
    assert r.status == "sent" and _naive(r.sent_at) == _naive(NOW) and r.lease_until is None
    msg = inst.send_email.call_args.args[0]
    assert msg.message_id == str(r.id)  # EmailSystem sends message_id as Idempotency-Key
    assert msg.to_email == "u1@example.com"
    assert msg.subject == "Post <failed>"


def test_send_failure_backoff_schedule(db):
    _user(db)
    r = _row(db)
    cls, _ = _email_system(ok=False)
    delays = [1, 5, 15, 60, 240]
    assert tuple(delays) == settings.NOTIFICATION_BACKOFF_MINUTES
    assert len(delays) == settings.NOTIFICATION_MAX_ATTEMPTS
    t = NOW
    with patch.object(nl, "EmailSystem", cls):
        for k in range(1, 6):
            nl.send_one(db, r, t)
            db.refresh(r)
            assert (r.status, r.attempts) == ("pending", k)
            assert _naive(r.next_attempt_at) == _naive(t + timedelta(minutes=delays[k - 1]))
            assert r.lease_until is None
            t = t + timedelta(minutes=delays[k - 1])
        nl.send_one(db, r, t)  # the 6th send: no delay left
    db.refresh(r)
    assert (r.status, r.attempts, r.last_error_code) == ("failed", 6, "send_failed")


def test_send_exception_counts_as_failure_without_leaking_text(db):
    _user(db)
    r = _row(db)
    cls, inst = _email_system()
    inst.send_email.side_effect = RuntimeError("boom api_key=SECRET")
    with patch.object(nl, "EmailSystem", cls):
        nl.send_one(db, r, NOW)
    db.refresh(r)
    assert r.status == "pending" and r.attempts == 1
    assert r.last_error_code == "send_failed"


def test_no_transport_leaves_pending_logs_once(db, caplog):
    _user(db)
    r = _row(db)
    cls, inst = _email_system(can_deliver=False)
    with patch.object(nl, "EmailSystem", cls), caplog.at_level(logging.WARNING):
        s1 = nl.run_tick(db, NOW)
        s2 = nl.run_tick(db, NOW + timedelta(minutes=1))
    db.refresh(r)
    assert (r.status, r.attempts) == ("pending", 0)
    assert s1["sent"] == s2["sent"] == 0
    inst.send_email.assert_not_called()
    msgs = [m for m in caplog.messages if "no email transport" in m.lower()]
    assert len(msgs) == 1


def test_queued_row_sends_after_pref_turned_off(db):
    from backend.models import NotificationPreference

    _user(db)
    r = _row(db)
    db.add(NotificationPreference(user_id="u1", event_type="publish_failed", email_enabled=False))
    db.commit()
    cls, inst = _email_system(ok=True)
    with patch.object(nl, "EmailSystem", cls):
        nl.send_one(db, r, NOW)
    db.refresh(r)
    assert r.status == "sent"
    inst.send_email.assert_called_once()


@pytest.mark.parametrize("kind", ["inactive", "deleted", "missing"])
def test_inactive_recipient_marked_failed_recipient_inactive(db, kind):
    _user(db, active=kind != "inactive", deleted=kind == "deleted")
    r = _row(db)
    if kind == "missing":
        db.query(User).delete()
        db.commit()
    cls, inst = _email_system(ok=True)
    with patch.object(nl, "EmailSystem", cls):
        nl.send_one(db, r, NOW)
    db.refresh(r)
    assert (r.status, r.last_error_code) == ("failed", "recipient_inactive")
    inst.send_email.assert_not_called()


def test_email_body_has_button_link_and_footer(db, monkeypatch):
    _user(db)
    r = _row(db)
    monkeypatch.setenv("APP_BASE_URL", "https://app.example.com/")
    cls, inst = _email_system(ok=True)
    with patch.object(nl, "EmailSystem", cls):
        nl.send_one(db, r, NOW)
    msg = inst.send_email.call_args.args[0]
    html = msg.body_html
    assert 'href="https://app.example.com/dashboard/calendar"' in html
    assert 'href="https://app.example.com/dashboard/settings?tab=notifications"' in html
    assert FOOTER in html
    assert "It &amp; didn&#x27;t go out." in html or "It &amp; didn't go out." in html
    assert "<failed>" not in html  # title/body escaped
    assert FOOTER in msg.body_text and "https://app.example.com/dashboard/calendar" in msg.body_text


def test_base_url_default_and_single_warning(db, caplog):
    _user(db)
    r1, r2 = _row(db, key="a"), _row(db, key="b")
    cls, inst = _email_system(ok=True)
    with patch.object(nl, "EmailSystem", cls), caplog.at_level(logging.WARNING):
        nl.send_one(db, r1, NOW)
        nl.send_one(db, r2, NOW)
    assert "https://content-jumpstart.com/dashboard/calendar" in (
        inst.send_email.call_args.args[0].body_html
    )
    assert len([m for m in caplog.messages if "APP_BASE_URL" in m]) == 1


# ---- scan + cleanup ------------------------------------------------------------------


def _lot(db, *, uid="u1", days=2, remaining=40, lid=None):
    lot = CreditLot(
        id=lid or f"lot-{uid}-{days}-{remaining}",
        user_id=uid,
        source="allowance",
        amount=100,
        remaining=remaining,
        expires_at=None if days is None else NOW + timedelta(days=days),
    )
    db.add(lot)
    db.commit()
    return lot


def test_scan_expiring_once_per_lot(db):
    _user(db, "owner", superuser=True)
    _user(db, "member")
    _user(db, "gone", superuser=True, deleted=True)
    _lot(db, uid="member", days=2, remaining=40)  # in window
    _lot(db, uid="member", days=10, remaining=40)  # too far
    _lot(db, uid="member", days=2, remaining=0, lid="empty")  # nothing left
    _lot(db, uid="member", days=None, lid="forever")  # never expires
    _lot(db, uid="member", days=-1, remaining=5, lid="past")  # already expired
    assert nl.scan_expiring(db, NOW) == 1
    assert nl.scan_expiring(db, NOW + timedelta(hours=2)) == 1  # re-scan: still one alert
    rows = db.query(Notification).all()
    assert [(n.user_id, n.event_type) for n in rows] == [("owner", "credits_expiring")]
    assert "40" in rows[0].body
    assert rows[0].link == "/dashboard/settings?tab=credits"


def test_cleanup_90_days(db):
    _user(db)
    old = _row(db, key="old", status="sent")
    fresh = _row(db, key="fresh", status="sent")
    db.query(Notification).filter(Notification.id == old.notification_id).update(
        {"created_at": NOW - timedelta(days=91)}
    )
    db.query(Notification).filter(Notification.id == fresh.notification_id).update(
        {"created_at": NOW - timedelta(days=89)}
    )
    db.commit()
    assert nl.cleanup(db, NOW) == 1
    assert [n.dedupe_key for n in db.query(Notification).all()] == ["fresh"]
    assert db.query(NotificationEmailOutbox).count() == 1


# ---- run_tick + loop -----------------------------------------------------------------


def test_run_tick_counts_and_gates_hourly_daily_jobs(db):
    _user(db, "owner", superuser=True)
    _lot(db, uid="owner", days=1, remaining=7)
    ok_row = _row(db, uid="owner", key="ok")
    cls, _ = _email_system(ok=True)
    with patch.object(nl, "EmailSystem", cls):
        first = nl.run_tick(db, NOW)
        second = nl.run_tick(db, NOW + timedelta(minutes=1))
        third = nl.run_tick(db, NOW + timedelta(hours=1, minutes=1))
    db.refresh(ok_row)
    assert ok_row.status == "sent"
    assert first == {"sent": 1, "retried": 0, "failed": 0, "expiring": 1, "deleted": 0}
    assert second["expiring"] == 0 and second["sent"] == 0  # gated: not an hour yet
    assert third["expiring"] == 1  # an hour later it runs again (dedupe → still one alert)


def test_run_tick_counts_retried_and_failed(db):
    _user(db)
    _row(db, key="a")
    _row(db, key="b", attempts=5)
    cls, _ = _email_system(ok=False)
    with patch.object(nl, "EmailSystem", cls):
        stats = nl.run_tick(db, NOW)
    assert (stats["retried"], stats["failed"], stats["sent"]) == (1, 1, 0)


@pytest.mark.asyncio
async def test_loop_survives_a_failing_tick_and_stops():
    calls = {"n": 0}

    def flaky() -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("tick blew up")

    stop = asyncio.Event()
    with (
        patch.object(nl, "_tick_once", flaky),
        patch.object(settings, "NOTIFICATION_LOOP_SECONDS", 0.01),
    ):
        task = asyncio.create_task(nl.notification_loop(stop))
        for _ in range(100):
            if calls["n"] >= 2:
                break
            await asyncio.sleep(0.01)
        stop.set()
        await asyncio.wait_for(task, timeout=2)
    assert calls["n"] >= 2


@pytest.mark.asyncio
async def test_lifespan_starts_and_stops_notification_loop():
    from backend import main

    started = asyncio.Event()
    stopped = asyncio.Event()

    async def fake_loop(stop: asyncio.Event) -> None:
        started.set()
        await stop.wait()
        stopped.set()

    with patch.object(nl, "notification_loop", fake_loop):
        async with main.lifespan(main.app):
            await asyncio.wait_for(started.wait(), timeout=5)
            assert not stopped.is_set()
        await asyncio.wait_for(stopped.wait(), timeout=5)


# ---- review fixes ----------------------------------------------------------------------


def test_lease_renewed_from_real_clock_before_each_send(db, monkeypatch):
    """A slow batch: the clock passes the original lease, later rows still hold a live one."""
    _user(db)
    ids = [_row(db, key=f"k{i}").id for i in range(3)]
    clock = {"t": NOW}
    monkeypatch.setattr(nl, "_clock", lambda: clock["t"])
    lease = timedelta(minutes=settings.NOTIFICATION_LEASE_MINUTES)
    seen: list[tuple[datetime, datetime]] = []

    def slow_send(msg):
        row = db.get(NotificationEmailOutbox, msg.message_id)
        db.refresh(row)
        seen.append((_naive(row.lease_until), _naive(clock["t"])))
        clock["t"] += lease  # each send takes a whole lease
        return True, "ok"

    cls, inst = _email_system()
    inst.send_email.side_effect = slow_send
    with patch.object(nl, "EmailSystem", cls):
        stats = nl.run_tick(db, NOW)
    assert stats["sent"] == 3 and len(seen) == 3
    for lease_until, at_send in seen:
        assert lease_until > at_send  # still leased at the moment of its send
    assert {r.id for r in db.query(NotificationEmailOutbox).all()} == set(ids)


def test_renew_lease_is_conditional_on_sending(db):
    _user(db)
    r = _row(db, status="sending", lease=NOW + timedelta(minutes=1))
    assert nl._renew_lease(db, r.id) is True
    for status in ("sent", "pending", "failed"):
        db.query(NotificationEmailOutbox).filter(NotificationEmailOutbox.id == r.id).update(
            {"status": status}, synchronize_session=False
        )
        db.commit()
        assert nl._renew_lease(db, r.id) is False


def test_row_finished_by_another_worker_is_skipped_not_resent(db):
    """Our lease lapsed and another worker sent the row before our renewal: we must not
    send it again nor overwrite its ``sent`` with our outcome (final review, Minor 3)."""
    _user(db)
    r = _row(db)
    rid = r.id
    real_claim = nl.claim_outbox

    def claim_then_lose_it(session, now, limit=20):
        rows = real_claim(session, now, limit)
        # The other worker's finished write, committed between our claim and renewal.
        session.query(NotificationEmailOutbox).filter(NotificationEmailOutbox.id == rid).update(
            {"status": "sent", "sent_at": now, "lease_until": None, "attempts": 0},
            synchronize_session=False,
        )
        session.commit()
        return rows

    cls, inst = _email_system(ok=False)
    with (
        patch.object(nl, "EmailSystem", cls),
        patch.object(nl, "claim_outbox", side_effect=claim_then_lose_it),
    ):
        stats = nl.run_tick(db, NOW)
    inst.send_email.assert_not_called()
    db.expire_all()
    row = db.get(NotificationEmailOutbox, rid)
    assert (row.status, row.attempts, row.last_error_code) == ("sent", 0, None)
    assert (stats["sent"], stats["retried"], stats["failed"]) == (0, 0, 0)


def test_outbox_failure_does_not_stop_other_jobs(db, caplog):
    _user(db, "owner", superuser=True)
    _lot(db, uid="owner", days=1, remaining=7)
    cls, inst = _email_system()
    inst.can_deliver.side_effect = RuntimeError("transport probe blew up")
    with patch.object(nl, "EmailSystem", cls), caplog.at_level(logging.ERROR):
        stats = nl.run_tick(db, NOW)
    assert stats["expiring"] == 1
    assert any(
        "outbox job failed" in r.message and r.levelno == logging.ERROR for r in caplog.records
    )


def test_claim_failure_does_not_stop_other_jobs(db, caplog):
    _user(db, "owner", superuser=True)
    _lot(db, uid="owner", days=1, remaining=7)
    cls, _ = _email_system()
    with (
        patch.object(nl, "EmailSystem", cls),
        patch.object(nl, "claim_outbox", side_effect=RuntimeError("db gone")),
        caplog.at_level(logging.ERROR),
    ):
        stats = nl.run_tick(db, NOW)
    assert stats["expiring"] == 1
    assert any("outbox job failed" in r.message for r in caplog.records)


def test_row_error_handler_never_touches_the_expired_row(db, caplog):
    _user(db)
    r = _row(db)
    rid = r.id

    def break_session(session, row, now):
        session.expire(row)
        session.expunge(row)  # any attribute read now raises DetachedInstanceError
        raise RuntimeError("send blew up")

    cls, _ = _email_system()
    with (
        patch.object(nl, "EmailSystem", cls),
        patch.object(nl, "send_one", side_effect=break_session),
        caplog.at_level(logging.ERROR),
    ):
        stats = nl.run_tick(db, NOW)
    assert stats["sent"] == 0
    assert any(f"outbox {rid}" in m for m in caplog.messages)


@pytest.mark.parametrize("value", ["", "   "])
def test_blank_base_url_is_treated_as_unset(db, monkeypatch, caplog, value):
    _user(db)
    r = _row(db)
    monkeypatch.setenv("APP_BASE_URL", value)
    cls, inst = _email_system(ok=True)
    with patch.object(nl, "EmailSystem", cls), caplog.at_level(logging.WARNING):
        nl.send_one(db, r, NOW)
    html = inst.send_email.call_args.args[0].body_html
    assert 'href="https://content-jumpstart.com/dashboard/calendar"' in html
    assert len([m for m in caplog.messages if "APP_BASE_URL" in m]) == 1
