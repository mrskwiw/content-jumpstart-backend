"""BUGS #293: a post stuck in ``posting`` is recovered without being re-published.

The publish claim stamps ``claimed_at`` (a lease). If the worker dies, or anything after
the claim fails to record an outcome, the row would stay ``posting`` forever: the cron
selects only ``pending``/``failed``. ``process_due`` now sweeps ``posting`` rows whose
lease has run out to ``failed`` with a reason, and exhausts their retry budget, because
the post may have gone out before the worker died — re-publishing it could post twice.
"""

import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from backend.database import ensure_media_visual_columns
from backend.models.distribution import ScheduledPost
from backend.models.user import User
from backend.services.distribution import orchestrator
from backend.services.distribution.publishers import PublishResult


class _CountingPublisher:
    def __init__(self):
        self.calls = 0

    def publish(self, *a, **k):
        self.calls += 1
        return PublishResult(success=True, platform_post_id="p1", platform_url="https://x/1")


def _user(db):
    db.add(User(id="u-sp", email="sp@example.com", hashed_password="x", full_name="S"))
    db.commit()


def _now():
    return datetime.now(timezone.utc)


def _sp(db, sp_id, *, status="posting", claimed_ago=None, scheduled_ago=timedelta(hours=1)):
    sp = ScheduledPost(
        id=sp_id,
        user_id="u-sp",
        platform="linkedin",
        content="hello",
        scheduled_for=_now() - scheduled_ago,
        status=status,
        retry_count=0,
        claimed_at=None if claimed_ago is None else _now() - claimed_ago,
    )
    db.add(sp)
    db.commit()
    return sp


def _setup(db, monkeypatch):
    db.expire_on_commit = False
    _user(db)
    fake = _CountingPublisher()
    monkeypatch.setattr(orchestrator, "get_publisher", lambda *a, **k: fake)
    return fake


def test_the_claim_stamps_a_lease(db_session, monkeypatch):
    db_session.expire_on_commit = False
    _user(db_session)
    seen = {}

    class _Peek:
        def publish(self, *a, **k):
            row = db_session.execute(
                text("SELECT status, claimed_at FROM scheduled_posts WHERE id = 'sp-lease'")
            ).one()
            seen["status"], seen["claimed_at"] = row
            return PublishResult(success=True, platform_post_id="p", platform_url="https://x/p")

    monkeypatch.setattr(orchestrator, "get_publisher", lambda *a, **k: _Peek())
    sp = _sp(db_session, "sp-lease", status="pending")
    sp.platform = "stub"  # no credential needed
    db_session.commit()

    orchestrator._publish(db_session, sp)
    assert seen["status"] == "posting"
    assert seen["claimed_at"] is not None


def test_a_stuck_post_is_failed_with_a_reason_and_not_republished(db_session, monkeypatch):
    fake = _setup(db_session, monkeypatch)
    sp = _sp(db_session, "sp-stuck", claimed_ago=orchestrator.POSTING_LEASE + timedelta(minutes=1))

    summary = orchestrator.process_due(db_session)

    db_session.refresh(sp)
    assert sp.status == "failed"
    assert "check LinkedIn before retrying" in (sp.error_message or "")
    assert sp.retry_count >= orchestrator.MAX_RETRIES
    assert not orchestrator.scheduled_post_is_active(sp)  # the calendar shows "gave up"
    assert summary["recovered"] == 1
    assert fake.calls == 0

    orchestrator.process_due(db_session)  # and the next tick does not re-send it either
    assert fake.calls == 0
    db_session.refresh(sp)
    assert sp.status == "failed"


def test_a_post_inside_its_lease_is_left_alone(db_session, monkeypatch):
    fake = _setup(db_session, monkeypatch)
    sp = _sp(db_session, "sp-busy", claimed_ago=timedelta(minutes=1))

    summary = orchestrator.process_due(db_session)

    db_session.refresh(sp)
    assert sp.status == "posting"
    assert summary["recovered"] == 0
    assert fake.calls == 0


def test_a_legacy_stuck_row_without_a_lease_falls_back_to_its_schedule(db_session, monkeypatch):
    """Rows claimed before the lease column existed have claimed_at NULL."""
    _setup(db_session, monkeypatch)
    old = _sp(db_session, "sp-old", scheduled_ago=timedelta(days=2))
    recent = _sp(db_session, "sp-recent", scheduled_ago=timedelta(minutes=1))

    orchestrator.process_due(db_session)

    db_session.refresh(old)
    db_session.refresh(recent)
    assert old.status == "failed"
    assert recent.status == "posting"


def test_other_statuses_are_not_swept(db_session, monkeypatch):
    _setup(db_session, monkeypatch)
    stale = orchestrator.POSTING_LEASE + timedelta(hours=1)
    posted = _sp(db_session, "sp-posted", status="posted", claimed_ago=stale)
    canceled = _sp(db_session, "sp-canceled", status="canceled", claimed_ago=stale)

    orchestrator.process_due(db_session)

    db_session.refresh(posted)
    db_session.refresh(canceled)
    assert posted.status == "posted"
    assert canceled.status == "canceled"


def test_a_late_outcome_still_wins_over_the_sweep(db_session, monkeypatch):
    """A publish that outlives its lease and then succeeds records ``posted``."""
    db_session.expire_on_commit = False
    _user(db_session)
    sp = _sp(db_session, "sp-late", status="pending")

    class _Slow:
        def publish(self, *a, **k):
            # The lease runs out mid-publish and another worker sweeps the row.
            db_session.execute(
                text("UPDATE scheduled_posts SET claimed_at = :t WHERE id = 'sp-late'"),
                {"t": _now() - orchestrator.POSTING_LEASE - timedelta(minutes=1)},
            )
            orchestrator.fail_stale_posting(db_session)
            return PublishResult(success=True, platform_post_id="p", platform_url="https://x/p")

    monkeypatch.setattr(orchestrator, "get_publisher", lambda *a, **k: _Slow())
    sp.platform = "stub"
    db_session.commit()
    orchestrator._publish(db_session, sp)
    db_session.refresh(sp)
    assert sp.status == "posted"


def test_existing_database_gains_the_lease_column():
    assert ScheduledPost.__table__.columns["claimed_at"].nullable
    eng = create_engine("sqlite://")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE scheduled_posts (id TEXT PRIMARY KEY, status TEXT)"))
    for _ in range(2):  # idempotent
        with eng.connect() as conn:
            ensure_media_visual_columns(conn, inspect(eng))
    assert "claimed_at" in {c["name"] for c in inspect(eng).get_columns("scheduled_posts")}


# ── the sweep's SQL on real Postgres (CASE, COALESCE on timestamptz) ─────────

PG_URL = os.getenv("TEST_POSTGRES_URL")


@pytest.mark.skipif(
    not PG_URL,
    reason="Set TEST_POSTGRES_URL to a scratch database with scripts/schema.sql applied.",
)
def test_the_sweep_runs_on_postgres():
    engine = create_engine(PG_URL)
    db = sessionmaker(bind=engine, expire_on_commit=False)()
    tag = uuid.uuid4().hex[:10]
    try:
        db.add(User(id=f"u-{tag}", email=f"{tag}@example.com", hashed_password="x"))
        db.commit()
        stale = orchestrator.POSTING_LEASE + timedelta(minutes=1)
        rows = {
            "stuck": dict(claimed_at=_now() - stale, retry_count=0),
            "busy": dict(claimed_at=_now() - timedelta(minutes=1), retry_count=0),
            "legacy": dict(claimed_at=None, retry_count=7),
        }
        for name, extra in rows.items():
            db.add(
                ScheduledPost(
                    id=f"sp-{name}-{tag}",
                    user_id=f"u-{tag}",
                    platform="twitter",
                    content="hi",
                    scheduled_for=_now() - timedelta(days=2),
                    status="posting",
                    **extra,
                )
            )
        db.commit()

        assert orchestrator.fail_stale_posting(db) >= 2

        got = {n: db.get(ScheduledPost, f"sp-{n}-{tag}") for n in rows}
        for sp in got.values():
            db.refresh(sp)
        assert got["stuck"].status == "failed"
        assert got["stuck"].retry_count == orchestrator.MAX_RETRIES
        assert "check X before retrying" in got["stuck"].error_message
        assert got["legacy"].status == "failed"
        assert got["legacy"].retry_count == 7  # never lowered
        assert got["busy"].status == "posting"
    finally:
        db.rollback()
        db.execute(text("DELETE FROM scheduled_posts WHERE user_id = :u"), {"u": f"u-{tag}"})
        db.execute(text("DELETE FROM users WHERE id = :u"), {"u": f"u-{tag}"})
        db.commit()
        db.close()
        engine.dispose()


def test_schema_mapping_v12_records_the_lease_column():
    import json
    from pathlib import Path

    import backend.migrations as migrations

    path = Path(migrations.__file__).parent / "schema_mapping.json"
    mapping = json.loads(path.read_text(encoding="utf-8"))
    assert mapping["current_version"] >= 12
    assert "claimed_at" in json.dumps(mapping["version_migrations"]["12"])
