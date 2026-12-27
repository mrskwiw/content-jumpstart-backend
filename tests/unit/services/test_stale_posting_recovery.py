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


# ── BUGS #355: a claim token, so a superseded worker never writes the row ─────


def _expire_lease(db, sp_id):
    db.execute(
        text("UPDATE scheduled_posts SET claimed_at = :t WHERE id = :i"),
        {"t": _now() - orchestrator.POSTING_LEASE - timedelta(minutes=1), "i": sp_id},
    )
    db.commit()


class _Overtaken:
    """Worker A's publisher: while A's send is in flight its lease runs out, the sweep
    fails the row, and the user retries it (worker B, a real publish-now) with
    ``b_result``. A's own send then returns ``a_result``."""

    def __init__(self, db, sp, a_result, b_result):
        self.db, self.sp, self.a_result, self.b_result = db, sp, a_result, b_result
        self.calls = 0

    def publish(self, *a, **k):
        self.calls += 1
        if self.calls > 1:  # worker B's send
            return self.b_result
        _expire_lease(self.db, self.sp.id)
        orchestrator.fail_stale_posting(self.db)
        self.db.refresh(self.sp)
        orchestrator.publish_now(
            self.db,
            self.sp,
            acknowledge_unknown=True,
            expected_retry_count=self.sp.retry_count,
        )
        return self.a_result


UNKNOWN = PublishResult(
    success=False, error="Outcome unknown: read timed out", outcome_unknown=True
)
OK_B = PublishResult(success=True, platform_post_id="p-b", platform_url="https://x/b")


def test_a_superseded_late_failure_never_overwrites_a_newer_claim(db_session, monkeypatch):
    """Codex review of 6ec563d9 / d9f73b8c: A outlives its lease, B's retry posts the post,
    then A's late unknown outcome arrives. The row stays posted, and replaying B's
    confirmation sends nothing."""
    db_session.expire_on_commit = False
    _user(db_session)
    sp = _sp(db_session, "sp-overtaken", status="pending")
    sp.platform = "stub"
    db_session.commit()
    pub = _Overtaken(db_session, sp, UNKNOWN, OK_B)
    monkeypatch.setattr(orchestrator, "get_publisher", lambda *a, **k: pub)

    orchestrator._publish(db_session, sp)

    db_session.refresh(sp)
    assert pub.calls == 2
    assert sp.status == "posted"
    assert sp.platform_post_id == "p-b"
    swept_version = orchestrator.MAX_RETRIES
    with pytest.raises(orchestrator.PublishConflict):
        orchestrator.publish_now(
            db_session, sp, acknowledge_unknown=True, expected_retry_count=swept_version
        )
    assert pub.calls == 2


def test_a_superseded_late_success_marks_the_post_posted(db_session, monkeypatch):
    """A's send did go out after B took over and B's outcome was unknown: A's post is live,
    so the row says posted with A's link (no further send) and the ledger records it."""
    from backend.models.distribution import PostedContent

    db_session.expire_on_commit = False
    _user(db_session)
    sp = _sp(db_session, "sp-late-ok", status="pending")
    sp.platform = "stub"
    db_session.commit()
    ok_a = PublishResult(success=True, platform_post_id="p-a", platform_url="https://x/a")
    pub = _Overtaken(db_session, sp, ok_a, UNKNOWN)
    monkeypatch.setattr(orchestrator, "get_publisher", lambda *a, **k: pub)

    orchestrator._publish(db_session, sp)

    db_session.refresh(sp)
    assert sp.status == "posted"
    assert sp.platform_url == "https://x/a"
    ids = {r.platform_post_id for r in db_session.query(PostedContent).all()}
    assert "p-a" in ids


def test_a_late_outcome_still_moves_the_attempt_version_forward(db_session, monkeypatch):
    """No newer claim: A's late result is recorded (BUGS #293), and its retry_count only
    ever goes up from what the sweep wrote, so an open confirmation goes stale."""
    db_session.expire_on_commit = False
    _user(db_session)
    sp = _sp(db_session, "sp-late-unknown", status="pending")
    sp.platform = "stub"
    db_session.commit()
    seen = {}

    class _Slow:
        def publish(self, *a, **k):
            _expire_lease(db_session, "sp-late-unknown")
            orchestrator.fail_stale_posting(db_session)
            seen["after_sweep"] = db_session.execute(
                text("SELECT retry_count FROM scheduled_posts WHERE id = 'sp-late-unknown'")
            ).scalar()
            return UNKNOWN

    monkeypatch.setattr(orchestrator, "get_publisher", lambda *a, **k: _Slow())
    orchestrator._publish(db_session, sp)
    db_session.refresh(sp)
    assert sp.status == "failed"
    assert sp.retry_count > seen["after_sweep"]


@pytest.mark.parametrize(
    "late, expected",
    [(UNKNOWN, "canceled"), (PublishResult(success=True, platform_post_id="p"), "posted")],
)
def test_a_cancel_after_the_sweep_survives_a_late_failure(db_session, monkeypatch, late, expected):
    """The user cancels the swept post while A is still sending: A's late failure leaves it
    cancelled; a late success records the truth (it is live)."""
    db_session.expire_on_commit = False
    _user(db_session)
    sp = _sp(db_session, f"sp-cancel-{expected}", status="pending")
    sp.platform = "stub"
    db_session.commit()

    class _Slow:
        def publish(self, *a, **k):
            _expire_lease(db_session, sp.id)
            orchestrator.fail_stale_posting(db_session)
            db_session.execute(
                text("UPDATE scheduled_posts SET status = 'canceled' WHERE id = :i"), {"i": sp.id}
            )
            db_session.commit()
            return late

    monkeypatch.setattr(orchestrator, "get_publisher", lambda *a, **k: _Slow())
    orchestrator._publish(db_session, sp)
    db_session.refresh(sp)
    assert sp.status == expected


def test_every_claim_gets_a_new_token(db_session):
    db_session.expire_on_commit = False
    _user(db_session)
    sp = _sp(db_session, "sp-token", status="failed")
    assert orchestrator._claim(db_session, sp)
    first = sp.claim_id
    assert first
    db_session.execute(text("UPDATE scheduled_posts SET status = 'failed' WHERE id = 'sp-token'"))
    db_session.commit()
    db_session.refresh(sp)
    assert orchestrator._claim(db_session, sp)
    assert sp.claim_id and sp.claim_id != first


def _take_over(db, sp_id):
    """Another worker sweeps and re-claims the row (a newer claim token)."""
    db.execute(
        text(
            "UPDATE scheduled_posts SET claim_id = 'newer-claim', status = 'posting' WHERE id = :i"
        ),
        {"i": sp_id},
    )
    db.commit()


def test_a_taken_over_claim_sends_nothing(db_session, monkeypatch):
    """Codex review of ce590673: a worker that pauses after its claim and resumes after a
    takeover keeps its own token and stops before sending."""
    db_session.expire_on_commit = False
    _user(db_session)
    sp = _sp(db_session, "sp-takeover", status="pending")
    sp.platform = "stub"
    db_session.commit()
    pub = _CountingPublisher()
    monkeypatch.setattr(orchestrator, "get_publisher", lambda *a, **k: pub)

    def _resolve(db, row):
        _take_over(db, "sp-takeover")
        db.refresh(row)  # the paused worker's row now shows the newer claim's token
        return None

    monkeypatch.setattr(orchestrator, "_resolve_media_ref", _resolve)
    alerts = []
    monkeypatch.setattr(orchestrator, "notify_publish_outcome", lambda *a, **k: alerts.append(k))
    orchestrator._publish(db_session, sp)
    assert pub.calls == 0
    assert alerts == []
    row = db_session.execute(
        text("SELECT status, claim_id FROM scheduled_posts WHERE id = 'sp-takeover'")
    ).one()
    assert tuple(row) == ("posting", "newer-claim")


def test_a_superseded_presend_failure_sends_no_alert(db_session, monkeypatch):
    db_session.expire_on_commit = False
    _user(db_session)
    sp = _sp(db_session, "sp-presend", status="pending")
    sp.platform = "stub"
    db_session.commit()

    def _resolve(db, row):
        _take_over(db, "sp-presend")
        raise ValueError("Storage unavailable")

    monkeypatch.setattr(orchestrator, "_resolve_media_ref", _resolve)
    alerts = []
    monkeypatch.setattr(orchestrator, "notify_publish_outcome", lambda *a, **k: alerts.append(k))
    orchestrator._publish(db_session, sp)
    assert alerts == []
    db_session.refresh(sp)
    assert sp.status == "posting" and sp.claim_id == "newer-claim"


def test_a_late_success_after_a_definitive_failure_marks_the_post_posted(db_session, monkeypatch):
    """Codex review of ce590673: B failed for good, then A's late success arrives. The post
    is live: the row says posted (with A's link) and no retry can send it again."""
    db_session.expire_on_commit = False
    _user(db_session)
    sp = _sp(db_session, "sp-late-win", status="pending")
    sp.platform = "stub"
    db_session.commit()
    ok_a = PublishResult(success=True, platform_post_id="p-a", platform_url="https://x/a")
    fail_b = PublishResult(success=False, error="HTTP 401", retryable=False)
    pub = _Overtaken(db_session, sp, ok_a, fail_b)
    monkeypatch.setattr(orchestrator, "get_publisher", lambda *a, **k: pub)

    orchestrator._publish(db_session, sp)

    db_session.refresh(sp)
    assert sp.status == "posted"
    assert sp.platform_url == "https://x/a"
    with pytest.raises(orchestrator.PublishConflict):
        orchestrator.publish_now(db_session, sp)
    assert pub.calls == 2


def test_a_post_with_a_published_ledger_row_is_never_claimed(db_session):
    """Defense in depth: a failed row whose content is recorded as published can't be
    claimed by a manual retry or the cron."""
    from backend.models.distribution import PostedContent

    db_session.expire_on_commit = False
    _user(db_session)
    sp = _sp(db_session, "sp-ledger", status="failed")
    db_session.add(
        PostedContent(
            id="pc-ledger",
            user_id="u-sp",
            scheduled_post_id="sp-ledger",
            platform="linkedin",
            platform_post_id="p",
            content_hash="h",
            posted_at=_now(),
        )
    )
    db_session.commit()
    with pytest.raises(orchestrator.PublishConflict, match="Already posted"):
        orchestrator.publish_now(db_session, sp)
    assert orchestrator._claim(db_session, sp) is False


def _ledger(db, sp_id, url="https://x/ledger"):
    from backend.models.distribution import PostedContent

    db.add(
        PostedContent(
            id=f"pc-{sp_id}",
            user_id="u-sp",
            scheduled_post_id=sp_id,
            platform="stub",
            platform_post_id="p-ledger",
            platform_url=url,
            content_hash="h",
            posted_at=_now(),
        )
    )
    db.commit()


def test_a_success_committed_before_the_send_check_stops_the_send(db_session, monkeypatch):
    """Codex review of de5ba0ad: A's late success is committed after B claimed the post.
    B's final check sees the ledger, sends nothing, and the row says posted with A's link."""
    db_session.expire_on_commit = False
    _user(db_session)
    sp = _sp(db_session, "sp-ledger-first", status="pending")
    sp.platform = "stub"
    db_session.commit()
    pub = _CountingPublisher()
    monkeypatch.setattr(orchestrator, "get_publisher", lambda *a, **k: pub)

    def _resolve(db, row):
        _ledger(db, "sp-ledger-first")
        return None

    monkeypatch.setattr(orchestrator, "_resolve_media_ref", _resolve)
    orchestrator._publish(db_session, sp)
    assert pub.calls == 0
    db_session.refresh(sp)
    assert sp.status == "posted"
    assert sp.platform_url == "https://x/ledger"


@pytest.mark.parametrize("late", [UNKNOWN, PublishResult(success=False, error="HTTP 401")])
def test_a_failure_after_a_recorded_success_keeps_the_post_posted(db_session, monkeypatch, late):
    """Codex review of de5ba0ad: a success is recorded while B is still sending, then B
    fails. The post is live: the row ends posted with the recorded link, not failed."""
    db_session.expire_on_commit = False
    _user(db_session)
    sp = _sp(db_session, f"sp-fail-after-{late.outcome_unknown}", status="pending")
    sp.platform = "stub"
    db_session.commit()

    class _Late:
        def publish(self, *a, **k):
            _ledger(db_session, sp.id)
            return late

    monkeypatch.setattr(orchestrator, "get_publisher", lambda *a, **k: _Late())
    orchestrator._publish(db_session, sp)
    db_session.refresh(sp)
    assert sp.status == "posted"
    assert sp.platform_url == "https://x/ledger"


def test_the_sweep_marks_a_recorded_post_posted_not_failed(db_session):
    db_session.expire_on_commit = False
    _user(db_session)
    sp = _sp(db_session, "sp-sweep-ledger", status="posting", claimed_ago=timedelta(hours=1))
    _ledger(db_session, "sp-sweep-ledger")
    orchestrator.fail_stale_posting(db_session)
    db_session.refresh(sp)
    assert sp.status == "posted"
    assert sp.platform_url == "https://x/ledger"


@pytest.mark.parametrize("status", ["failed", "canceled"])
def test_the_sweep_heals_a_row_left_failed_beside_a_recorded_success(db_session, status):
    """Codex review of 9dfcbe45: overlapping transactions (or data from before #355) can
    leave a live post failed/canceled. The sweep, run every tick, marks it posted with
    its link and sends nothing."""
    db_session.expire_on_commit = False
    _user(db_session)
    sp = _sp(db_session, f"sp-heal-{status}", status=status)
    _ledger(db_session, sp.id)
    orchestrator.fail_stale_posting(db_session)
    db_session.refresh(sp)
    assert sp.status == "posted"
    assert sp.platform_url == "https://x/ledger"
    assert sp.error_message is None


def test_the_sweep_leaves_a_failed_row_without_a_recorded_success_alone(db_session):
    db_session.expire_on_commit = False
    _user(db_session)
    sp = _sp(db_session, "sp-plain-failed", status="failed")
    orchestrator.fail_stale_posting(db_session)
    db_session.refresh(sp)
    assert sp.status == "failed"


def test_the_sweep_failure_never_lands_on_a_recorded_success(db_session, monkeypatch):
    """The heal pass and the failure update are separate statements: a success committed
    between them must not be overwritten with failed (nor alerted)."""
    db_session.expire_on_commit = False
    _user(db_session)
    sp = _sp(db_session, "sp-between", status="posting", claimed_ago=timedelta(hours=1))
    real = orchestrator._heal_recorded_successes

    landed = []

    def _heal_then_success_lands(db, **kw):
        out = real(db, **kw)
        if not landed:  # A's success commits once, right after the first heal pass
            _ledger(db, "sp-between")
            landed.append(True)
        return out

    monkeypatch.setattr(orchestrator, "_heal_recorded_successes", _heal_then_success_lands)
    alerts = []
    monkeypatch.setattr(orchestrator, "notify_publish_outcome", lambda *a, **k: alerts.append(k))
    orchestrator.fail_stale_posting(db_session)
    db_session.refresh(sp)
    assert sp.status == "posting"  # untouched; the next tick heals it
    assert alerts == []
    orchestrator.fail_stale_posting(db_session)
    db_session.refresh(sp)
    assert sp.status == "posted"


def test_no_stale_alert_for_a_post_whose_success_lands_after_the_sweep(db_session, monkeypatch):
    """Codex review of 5d815015: a superseded publisher's success commits between the
    sweep's failure commit and its alert read. That post gets no alert; a second stranded
    post with no success still does."""
    db_session.expire_on_commit = False
    _user(db_session)
    _sp(db_session, "sp-late-ok", status="posting", claimed_ago=timedelta(hours=1))
    _sp(db_session, "sp-gone", status="posting", claimed_ago=timedelta(hours=1))
    real_commit = db_session.commit
    fired = []

    def _commit_then_success_lands():
        real_commit()
        if (
            not fired
            and db_session.execute(
                text("SELECT status FROM scheduled_posts WHERE id = 'sp-late-ok'")
            ).scalar()
            == "failed"
        ):
            fired.append(True)
            _ledger(db_session, "sp-late-ok")

    monkeypatch.setattr(db_session, "commit", _commit_then_success_lands)
    alerts = []
    monkeypatch.setattr(
        orchestrator, "notify_publish_outcome", lambda db, sp, **k: alerts.append(sp.id)
    )
    orchestrator.fail_stale_posting(db_session, automatic=True)
    assert fired, "the interleaving never happened"
    assert alerts == ["sp-gone"]


def test_existing_database_gains_the_claim_token_column():
    assert ScheduledPost.__table__.columns["claim_id"].nullable
    eng = create_engine("sqlite://")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE scheduled_posts (id TEXT PRIMARY KEY, status TEXT)"))
    for _ in range(2):  # idempotent
        with eng.connect() as conn:
            ensure_media_visual_columns(conn, inspect(eng))
    assert "claim_id" in {c["name"] for c in inspect(eng).get_columns("scheduled_posts")}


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
