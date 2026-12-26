"""NOTIFICATIONS Task 4: alerts from publishing, generation, media and credits (spec §7, §10).

Every test reads real ``notifications`` rows: an alert exists only if it was committed.
"""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy.exc import IntegrityError

from backend.models import Client, Notification, Project, Run, User
from backend.models.distribution import PostedContent, ScheduledPost
from backend.models.media import MediaJob
from backend.services.distribution import orchestrator
from backend.services.distribution.publishers import PublishResult
from backend.services import notification_events as events
from backend.services.media import orchestrator as media_orch
from backend.services.media.storage import StoredObject

MAX = orchestrator.MAX_RETRIES


# ── fixtures and helpers ──────────────────────────────────────────────────────


class _Publisher:
    """A publisher whose next results are scripted (a callable raises instead)."""

    def __init__(self, *results):
        self.results = list(results)
        self.calls = 0

    def publish(self, *a, **k):
        self.calls += 1
        nxt = self.results.pop(0) if len(self.results) > 1 else self.results[0]
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


OK = PublishResult(success=True, platform_post_id="p1", platform_url="https://x/1")
FAIL = PublishResult(success=False, error="HTTP 401 token revoked")
UNKNOWN = PublishResult(success=False, error="timed out", outcome_unknown=True)


@pytest.fixture
def owner(db_session):
    u = User(
        id="u-hook",
        email="hook@example.com",
        hashed_password="x",
        full_name="Op",
        is_active=True,
        email_verified=True,
    )
    db_session.add(u)
    db_session.add(Client(id="c-hook", user_id="u-hook", name="Acme Co"))
    db_session.commit()
    return u


def _publisher(monkeypatch, *results):
    pub = _Publisher(*results)
    monkeypatch.setattr(orchestrator, "get_publisher", lambda *a, **k: pub)
    return pub


def _sp(db, sp_id, *, status="pending", retry_count=0, claimed_at=None, minutes_ago=5):
    sp = ScheduledPost(
        id=sp_id,
        user_id="u-hook",
        client_id="c-hook",
        platform="stub",
        content="hello",
        scheduled_for=datetime.now(timezone.utc) - timedelta(minutes=minutes_ago),
        status=status,
        retry_count=retry_count,
        claimed_at=claimed_at,
    )
    db.add(sp)
    db.commit()
    return sp


def _alerts(db, event_type=None):
    db.expire_all()
    q = db.query(Notification)
    if event_type:
        q = q.filter(Notification.event_type == event_type)
    return q.order_by(Notification.created_at, Notification.id).all()


# ── publishing ────────────────────────────────────────────────────────────────


def test_retry_walk_alerts_only_on_last_automatic_attempt(db_session, owner, monkeypatch):
    seen = []  # (retry_count before the attempt, alerts committed before it)

    class _Watching(_Publisher):
        def publish(self, *a, **k):
            seen.append(
                (
                    db_session.query(ScheduledPost.retry_count)
                    .filter(ScheduledPost.id == "sp-walk")
                    .scalar(),
                    db_session.query(Notification).count(),
                )
            )
            return super().publish(*a, **k)

    pub = _Watching(FAIL)
    monkeypatch.setattr(orchestrator, "get_publisher", lambda *a, **k: pub)
    _sp(db_session, "sp-walk")
    for _ in range(MAX + 1):  # one tick may retry a post it just failed
        orchestrator.process_due(db_session)
    # Attempts 1..MAX each ran with no alert yet; the budget then stops the cron.
    assert seen == [(attempt - 1, 0) for attempt in range(1, MAX + 1)]
    assert pub.calls == MAX
    rows = _alerts(db_session)
    assert [(r.event_type, r.dedupe_key, r.user_id) for r in rows] == [
        ("publish_failed", f"publish_failed:sp-walk:{MAX}", "u-hook")
    ]
    assert rows[0].link == "/dashboard/distribution/queue?post=sp-walk"
    assert "Acme Co" in rows[0].body and f"after {MAX} tries" in rows[0].body
    assert "401" not in rows[0].body  # never provider text


def test_failure_past_the_retry_window_alerts_once(db_session, owner, monkeypatch):
    """A post more than RETRY_WINDOW past its time fails once and is never retried
    (``allow_past`` scheduling, or scheduler downtime): that first failure is final, so
    it alerts — once — instead of failing silently (final review, Important 1)."""
    pub = _publisher(monkeypatch, FAIL)
    _sp(db_session, "sp-late", minutes_ago=25 * 60)
    for _ in range(4):
        orchestrator.process_due(db_session)
    db_session.expire_all()
    sp = db_session.get(ScheduledPost, "sp-late")
    assert (sp.status, sp.retry_count, pub.calls) == ("failed", 1, 1)
    assert not orchestrator.scheduled_post_is_active(sp)
    rows = _alerts(db_session)
    assert [(r.event_type, r.dedupe_key, r.user_id) for r in rows] == [
        ("publish_failed", "publish_failed:sp-late:1", "u-hook")
    ]
    assert "Acme Co" in rows[0].body and "401" not in rows[0].body


def test_outcome_unknown_alerts_check_never_failed(db_session, owner, monkeypatch):
    _publisher(monkeypatch, UNKNOWN)
    _sp(db_session, "sp-unk")
    orchestrator.process_due(db_session)
    orchestrator.process_due(db_session)
    db_session.expire_all()
    assert db_session.get(ScheduledPost, "sp-unk").retry_count == MAX  # #292 unchanged
    rows = _alerts(db_session)
    assert [(r.event_type, r.dedupe_key) for r in rows] == [
        ("publish_outcome_unknown", f"publish_outcome_unknown:sp-unk:{MAX}")
    ]
    assert _alerts(db_session, "publish_failed") == []


def test_manual_publish_now_alerts_nothing(db_session, owner, monkeypatch):
    _publisher(monkeypatch, OK)
    sp = _sp(db_session, "sp-man-ok")
    orchestrator.publish_now(db_session, sp)
    assert db_session.get(ScheduledPost, "sp-man-ok").status == "posted"

    _publisher(monkeypatch, FAIL)
    sp = _sp(db_session, "sp-man-bad", retry_count=MAX - 1)  # this failure spends the budget
    orchestrator.publish_now(db_session, sp)
    db_session.expire_all()
    assert db_session.get(ScheduledPost, "sp-man-bad").retry_count == MAX
    assert _alerts(db_session) == []


def test_manual_retry_after_budget_spent_alerts_nothing(db_session, owner, monkeypatch):
    _publisher(monkeypatch, FAIL)
    sp = _sp(db_session, "sp-retry", status="failed", retry_count=MAX)
    orchestrator.publish_now(db_session, sp)
    db_session.expire_all()
    assert db_session.get(ScheduledPost, "sp-retry").retry_count == MAX + 1
    assert _alerts(db_session) == []


def test_scheduler_success_publish_succeeded(db_session, owner, monkeypatch):
    _publisher(monkeypatch, OK)
    _sp(db_session, "sp-ok")
    summary = orchestrator.process_due(db_session)
    assert summary["published"] == 1
    rows = _alerts(db_session)
    assert [(r.event_type, r.dedupe_key) for r in rows] == [
        ("publish_succeeded", "publish_succeeded:sp-ok:0")
    ]
    assert rows[0].title == "Post published"
    assert rows[0].link == "/dashboard/distribution/queue?post=sp-ok"


def test_unexpected_error_branch_last_attempt_alerts(db_session, owner, monkeypatch):
    _publisher(monkeypatch, RuntimeError("boom"))
    _sp(db_session, "sp-boom", status="failed", retry_count=MAX - 1)
    orchestrator.process_due(db_session)
    db_session.expire_all()
    sp = db_session.get(ScheduledPost, "sp-boom")
    assert (sp.status, sp.retry_count) == ("failed", MAX)
    rows = _alerts(db_session)
    assert [(r.event_type, r.dedupe_key) for r in rows] == [
        ("publish_failed", f"publish_failed:sp-boom:{MAX}")
    ]


def test_presend_failure_on_last_attempt_alerts(db_session, owner, monkeypatch):
    """A pre-send failure (here: storage can't sign the image) is a real automatic failure."""

    def no_media(*_a, **_k):
        raise ValueError("Storage unavailable")

    _publisher(monkeypatch, OK)
    monkeypatch.setattr(orchestrator, "_resolve_media_ref", no_media)
    _sp(db_session, "sp-pre", status="failed", retry_count=MAX - 1)
    orchestrator.process_due(db_session)
    assert [r.dedupe_key for r in _alerts(db_session)] == [f"publish_failed:sp-pre:{MAX}"]


def test_stale_posting_cron_alerts_manual_doesnt(db_session, owner, monkeypatch):
    _publisher(monkeypatch, OK)
    old = datetime.now(timezone.utc) - orchestrator.POSTING_LEASE - timedelta(minutes=1)
    manual = _sp(db_session, "sp-stale-man", status="posting", claimed_at=old)
    with pytest.raises(orchestrator.PublishConflict):
        orchestrator.publish_now(db_session, manual)  # ensure_publishable's sweep
    db_session.expire_all()
    assert db_session.get(ScheduledPost, "sp-stale-man").status == "failed"
    assert _alerts(db_session) == []

    _sp(db_session, "sp-stale-cron", status="posting", claimed_at=old)
    summary = orchestrator.process_due(db_session)
    assert summary["recovered"] == 1
    rows = _alerts(db_session)
    # The outcome of a stranded publish is unknown, so the "check" alert (§7.1), never failed.
    assert [(r.event_type, r.dedupe_key) for r in rows] == [
        ("publish_outcome_unknown", f"publish_outcome_unknown:sp-stale-cron:{MAX}")
    ]


def test_publish_commit_failure_leaves_no_alert(db_session, owner, monkeypatch):
    """Ruling P4: the helper runs only after the event's own commit (spec §10)."""
    _publisher(monkeypatch, OK)
    _sp(db_session, "sp-other", status="posted")
    db_session.add(
        PostedContent(
            id="pc-dup",
            user_id="u-hook",
            scheduled_post_id="sp-other",
            platform="stub",
            platform_post_id="p0",
            content_hash="h",
            posted_at=datetime.now(timezone.utc),
        )
    )
    db_session.commit()
    _sp(db_session, "sp-rollback")
    monkeypatch.setattr(orchestrator, "_uuid", lambda: "pc-dup")  # the final commit clashes
    with pytest.raises(IntegrityError):
        orchestrator.process_due(db_session)
    db_session.rollback()
    assert _alerts(db_session) == []


def test_hook_error_does_not_fail_publish(db_session, owner, monkeypatch):
    _publisher(monkeypatch, FAIL)
    _sp(db_session, "sp-hookerr", status="failed", retry_count=MAX - 1)
    with patch(
        "backend.services.notification_events.notify", side_effect=RuntimeError("alert down")
    ):
        summary = orchestrator.process_due(db_session)
    assert summary["retried"] == 1
    db_session.expire_all()
    sp = db_session.get(ScheduledPost, "sp-hookerr")
    assert (sp.status, sp.retry_count) == ("failed", MAX)
    assert _alerts(db_session) == []


# ── generation ────────────────────────────────────────────────────────────────


class _KeepOpen:
    """Hands the test session to the background task without letting it close it."""

    def __init__(self, session):
        self._session = session

    def __getattr__(self, name):
        return getattr(self._session, name)

    def close(self):
        pass


def _run_background(db, monkeypatch, *, result=None, error=None, **kwargs):
    from backend.routers import generator as gen_router
    import src.utils.cost_tracker as cost_tracker

    async def fake_generate_all_posts(**_):
        if error:
            raise error
        return result

    usage = SimpleNamespace(total_input_tokens=0, total_output_tokens=0, total_cost=0.0)
    monkeypatch.setattr(gen_router, "SessionLocal", lambda: _KeepOpen(db))
    monkeypatch.setattr(gen_router.generator_service, "generate_all_posts", fake_generate_all_posts)
    monkeypatch.setattr(
        cost_tracker,
        "get_default_tracker",
        lambda: SimpleNamespace(get_project_cost=lambda _p: usage),
    )
    asyncio.run(gen_router.run_generation_background(**kwargs))


@pytest.fixture
def project(db_session, owner):
    owner.credit_balance = 500
    p = Project(id="p-hook", user_id="u-hook", client_id="c-hook", name="Spring Launch")
    p.status = "generating"
    db_session.add(p)
    db_session.commit()
    return p


def _paid_run(db, run_id, *, minutes_ago=0, num_posts=2):
    from backend.services import credit_service

    db.add(
        Run(
            id=run_id,
            project_id="p-hook",
            status="running",
            started_at=datetime.now(timezone.utc) - timedelta(minutes=minutes_ago),
        )
    )
    db.commit()
    credit_service.deduct_credits(
        db=db,
        user_id="u-hook",
        amount=num_posts * 5,
        description=f"Post generation: {num_posts} posts",
        reference_id=run_id,
        reference_type="run",
    )


def test_generation_finished_and_failed_once_per_run(db_session, project, monkeypatch):
    from backend.routers import generator as gen_router

    common = dict(project_id="p-hook", client_id="c-hook", user_id="u-hook", num_posts=2)

    # finished
    _paid_run(db_session, "run-ok")
    _run_background(
        db_session,
        monkeypatch,
        result={"posts_created": 2, "placeholder_count": 0, "output_dir": "x"},
        run_id="run-ok",
        prior_status="draft",
        **common,
    )
    rows = _alerts(db_session)
    assert [(r.event_type, r.dedupe_key, r.user_id) for r in rows] == [
        ("generation_finished", "generation_finished:run-ok", "u-hook")
    ]
    assert rows[0].body == "2 posts for Spring Launch are ready to review."
    assert rows[0].link == "/dashboard/projects/p-hook"

    # failed by its own path: the whole charge was refunded in that path
    db_session.query(Project).filter(Project.id == "p-hook").update({"status": "generating"})
    db_session.commit()
    _paid_run(db_session, "run-bad")
    _run_background(
        db_session,
        monkeypatch,
        error=RuntimeError("provider down"),
        run_id="run-bad",
        prior_status="draft",
        **common,
    )
    failed = _alerts(db_session, "generation_failed")
    assert [r.dedupe_key for r in failed] == ["generation_failed:run-bad"]
    assert "Any credits it used were refunded." in failed[0].body
    assert "provider down" not in failed[0].body

    # failed by the reaper, then the late worker fails it too: one alert
    db_session.query(Project).filter(Project.id == "p-hook").update({"status": "generating"})
    db_session.commit()
    _paid_run(db_session, "run-dead", minutes_ago=600)
    gen_router.reconcile_stale_runs(db_session)
    _run_background(
        db_session,
        monkeypatch,
        error=RuntimeError("late"),
        run_id="run-dead",
        prior_status="draft",
        **common,
    )
    db_session.expire_all()
    assert db_session.get(Run, "run-dead").status == "failed"
    dead = [r for r in _alerts(db_session, "generation_failed") if "run-dead" in r.dedupe_key]
    assert len(dead) == 1
    assert dead[0].user_id == "u-hook"
    assert "Any credits it used were refunded." in dead[0].body  # nothing delivered, refunded

    # the helper itself is idempotent per run
    from backend.services.notification_events import notify_generation

    notify_generation(db_session, db_session.get(Run, "run-dead"), ok=False, user_id="u-hook")
    assert len([r for r in _alerts(db_session) if "run-dead" in r.dedupe_key]) == 1


# ── media ─────────────────────────────────────────────────────────────────────


def _job(db, job_id, *, kind="gen_image", status="processing", parent=None, project_id="p-hook"):
    j = MediaJob(
        id=job_id,
        user_id="u-hook",
        client_id="c-hook",
        project_id=project_id,
        kind=kind,
        provider="stub",
        status=status,
        parent_job_id=parent,
        input_json=json.dumps({}),
        retry_count=0,
    )
    db.add(j)
    db.commit()
    return j


def test_media_finished_and_terminal_failure_only(db_session, project, monkeypatch):
    monkeypatch.setattr(
        media_orch,
        "_persist_result",
        lambda job, result, asset_id: StoredObject(key=f"k/{asset_id}", mime="image/png"),
    )
    result = SimpleNamespace(
        ok=True,
        done=True,
        content=b"png",
        asset_url=None,
        external_id=None,
        duration_s=None,
        mime="image/png",
        content_mime="image/png",
        cost_cents=0,
    )
    # A two-stage pipeline: only the last stage's success is the job's final success.
    first = _job(db_session, "mj-first", kind="tts")
    last = _job(
        db_session, "mj-last", kind="avatar_video", status="awaiting_dependency", parent="mj-first"
    )
    media_orch._finalize(db_session, first, result)
    assert _alerts(db_session) == []
    db_session.expire_all()
    last = db_session.get(MediaJob, "mj-last")
    last.status = "processing"
    db_session.commit()
    media_orch._finalize(db_session, last, result)
    rows = _alerts(db_session)
    assert [(r.event_type, r.dedupe_key) for r in rows] == [
        ("media_finished", "media_finished:mj-last")
    ]
    assert rows[0].title == "Your video is ready"
    assert rows[0].link == "/dashboard/projects/p-hook"

    # A retryable failure alerts nothing; a terminal one alerts once.
    retry = _job(db_session, "mj-retry")
    media_orch._mark_failed(db_session, retry, "HTTP 503", terminal=False)
    assert _alerts(db_session, "media_failed") == []
    dead = _job(db_session, "mj-dead", project_id=None)
    media_orch._mark_failed(db_session, dead, "HTTP 401 bad key", terminal=True)
    failed = _alerts(db_session, "media_failed")
    assert [r.dedupe_key for r in failed] == ["media_failed:mj-dead"]
    assert failed[0].title == "Your image couldn't be made"
    assert failed[0].link == "/dashboard/clients/c-hook"  # no project: the client page
    assert "refunded" not in failed[0].body  # no refund in that path
    assert "401" not in failed[0].body


def test_media_retryable_failures_alert_once_when_retries_run_out(db_session, project):
    """A retryable provider failure is retried until MAX_RETRIES; the failure that spends
    the last retry is final and alerts once (final review, Important 2; spec v1.2)."""
    job = _job(db_session, "mj-walk")
    failure = SimpleNamespace(ok=False, error="HTTP 503 upstream", retryable=True)
    for attempt in range(1, media_orch.MAX_RETRIES + 1):
        assert _alerts(db_session, "media_failed") == []  # nothing before this failure
        db_session.expire_all()
        job = db_session.get(MediaJob, "mj-walk")
        job.status = "processing"
        db_session.commit()
        media_orch._apply_result(db_session, job, failure)
        db_session.expire_all()
        assert db_session.get(MediaJob, "mj-walk").retry_count == attempt
    rows = _alerts(db_session, "media_failed")
    assert [(r.dedupe_key, r.user_id) for r in rows] == [("media_failed:mj-walk", "u-hook")]
    assert "503" not in rows[0].body
    # Another failed pass over the spent job (e.g. a late poll) still leaves one alert.
    media_orch._mark_failed(db_session, db_session.get(MediaJob, "mj-walk"), "x", terminal=False)
    assert len(_alerts(db_session, "media_failed")) == 1


def test_media_terminal_failure_still_alerts_once(db_session, project):
    job = _job(db_session, "mj-term")
    media_orch._apply_result(
        db_session, job, SimpleNamespace(ok=False, error="HTTP 401 bad key", retryable=False)
    )
    media_orch._mark_failed(db_session, db_session.get(MediaJob, "mj-term"), "x", terminal=True)
    assert [r.dedupe_key for r in _alerts(db_session, "media_failed")] == ["media_failed:mj-term"]


# ── review fixes (Codex adversarial review of 1debee6) ───────────────────────


def test_alert_never_names_a_client_outside_the_recipients_team(db_session, owner, monkeypatch):
    db_session.add(User(id="u-other", email="other@example.com", hashed_password="x"))
    db_session.add(Client(id="c-secret", user_id="u-other", name="Secret Rival Inc"))
    db_session.commit()
    _publisher(monkeypatch, OK)
    sp = _sp(db_session, "sp-xteam")
    sp.client_id = "c-secret"  # an id taken from the request, not checked at schedule time
    db_session.commit()
    orchestrator.process_due(db_session)
    rows = _alerts(db_session)
    assert [r.dedupe_key for r in rows] == ["publish_succeeded:sp-xteam:0"]
    assert "Secret Rival" not in rows[0].body
    assert rows[0].body == "Your Stub post is live."


def test_stale_sweep_skips_a_post_a_late_publisher_recorded(db_session, owner, monkeypatch):
    old = datetime.now(timezone.utc) - orchestrator.POSTING_LEASE - timedelta(minutes=1)
    _sp(db_session, "sp-late", status="posting", claimed_at=old)
    _sp(db_session, "sp-dead", status="posting", claimed_at=old)
    real_label = orchestrator._platform_label

    def late_outcome_first(platform):
        # The late publisher records a definite, retryable failure before the UPDATE.
        db_session.query(ScheduledPost).filter(ScheduledPost.id == "sp-late").update(
            {"status": "failed", "error_message": "HTTP 500", "retry_count": 1},
            synchronize_session=False,
        )
        db_session.commit()
        return real_label(platform)

    monkeypatch.setattr(orchestrator, "_platform_label", late_outcome_first)
    assert orchestrator.fail_stale_posting(db_session, automatic=True) == 1
    rows = _alerts(db_session)
    assert [r.dedupe_key for r in rows] == [f"publish_outcome_unknown:sp-dead:{MAX}"]


# ── fix round 1: a failed read in a helper never poisons the caller's session ─


@pytest.fixture
def aborted(db_session):
    """Postgres' aborted-transaction rule on the test engine (tests/helpers/aborted_txn.py)."""
    from tests.helpers.aborted_txn import AbortedTxn

    rule = AbortedTxn(db_session)
    yield rule
    rule.close()


def test_failed_name_read_rolls_back_and_the_tick_publishes_the_next_post(
    db_session, owner, monkeypatch, aborted
):
    """A DB error in the alert's own read must not cost the rest of the tick (I1)."""
    _publisher(monkeypatch, OK)
    _sp(db_session, "sp-first", minutes_ago=10)
    _sp(db_session, "sp-second", minutes_ago=5)
    calls = []

    def first_read_fails(*a, **k):
        calls.append(1)
        if len(calls) == 1:
            return aborted.fail()
        return None

    monkeypatch.setattr("backend.services.notification_events._client_name", first_read_fails)
    summary = orchestrator.process_due(db_session)
    assert aborted.failures == 1 and aborted.rollbacks >= 1
    assert summary["published"] == 2  # the second post's claim ran on a usable session
    db_session.expire_all()
    assert {sp.status for sp in db_session.query(ScheduledPost).all()} == {"posted"}
    assert [r.dedupe_key for r in _alerts(db_session)] == ["publish_succeeded:sp-second:0"]


@pytest.mark.parametrize(
    "target, call",
    [
        (
            "_run_starter",
            lambda db: events.notify_generation(
                db, SimpleNamespace(id="r-x", project_id="p-x"), ok=True
            ),
        ),
        (
            "_project",
            lambda db: events.notify_media(
                db,
                SimpleNamespace(
                    id="j-x", user_id="u-hook", project_id="p-x", client_id=None, kind="tts"
                ),
                ok=True,
            ),
        ),
        (
            "_active_admin_ids",
            lambda db: events.check_credits_low(db, 10**9, spent=10**9),
        ),
        (
            "_active_admin_ids",
            lambda db: events.notify_credits_expiring(
                db,
                SimpleNamespace(
                    id="L-x", remaining=5, expires_at=datetime(2027, 1, 2, tzinfo=timezone.utc)
                ),
            ),
        ),
    ],
    ids=["notify_generation", "notify_media", "check_credits_low", "notify_credits_expiring"],
)
def test_each_helper_rolls_back_a_failed_read(
    db_session, owner, monkeypatch, aborted, target, call
):
    monkeypatch.setattr(f"backend.services.notification_events.{target}", aborted.fail)
    call(db_session)  # never raises
    assert aborted.failures == 1 and aborted.rollbacks >= 1
    assert db_session.query(User).count() == 1  # the caller's next statement works


def test_notify_run_rolls_back_a_failed_run_read(db_session, owner, monkeypatch, aborted):
    from backend.routers import generator as gen_router

    monkeypatch.setattr(db_session, "get", aborted.fail)
    gen_router._notify_run(db_session, "run-x", ok=True)  # never raises
    assert aborted.failures == 1 and aborted.rollbacks >= 1
    assert db_session.query(User).count() == 1


def test_stale_sweep_reread_failure_still_lets_the_tick_publish(
    db_session, owner, monkeypatch, aborted
):
    """M1: the sweep's re-read runs outside the helper; its failure must not end the tick."""
    from sqlalchemy.orm import Query

    _publisher(monkeypatch, OK)
    old = datetime.now(timezone.utc) - orchestrator.POSTING_LEASE - timedelta(minutes=1)
    _sp(db_session, "sp-stranded", status="posting", claimed_at=old)
    _sp(db_session, "sp-due")
    real = Query.populate_existing
    calls = []

    def reread_fails_once(self):
        calls.append(1)
        if len(calls) == 1:
            return aborted.fail()
        return real(self)

    monkeypatch.setattr(Query, "populate_existing", reread_fails_once)
    summary = orchestrator.process_due(db_session)
    assert aborted.failures == 1 and aborted.rollbacks >= 1
    assert summary["recovered"] == 1
    assert summary["published"] == 1
    db_session.expire_all()
    assert db_session.get(ScheduledPost, "sp-stranded").status == "failed"  # sweep committed
    assert db_session.get(ScheduledPost, "sp-due").status == "posted"


def test_stale_reason_text_is_unchanged(db_session, owner):
    """M2: the reason is built from the prefix constant; the stored text is the same."""
    old = datetime.now(timezone.utc) - orchestrator.POSTING_LEASE - timedelta(minutes=1)
    _sp(db_session, "sp-reason", status="posting", claimed_at=old)
    assert orchestrator.fail_stale_posting(db_session) == 1
    db_session.expire_all()
    assert db_session.get(ScheduledPost, "sp-reason").error_message == (
        "Publishing was interrupted and its outcome is unknown — check Stub before retrying."
    )


def test_media_finished_waits_for_the_deliverable(db_session, project, monkeypatch):
    """M4: a deliverable that fails to save never yields a "ready" alert."""
    monkeypatch.setattr(
        media_orch,
        "_persist_result",
        lambda job, result, asset_id: StoredObject(key=f"k/{asset_id}", mime="image/png"),
    )

    def deliverable_fails(*_a, **_k):
        raise RuntimeError("deliverable insert failed")

    monkeypatch.setattr(media_orch, "_create_deliverable", deliverable_fails)
    result = SimpleNamespace(
        ok=True,
        done=True,
        content=b"png",
        asset_url=None,
        external_id=None,
        duration_s=None,
        mime="image/png",
        content_mime="image/png",
        cost_cents=0,
    )
    job = _job(db_session, "mj-nodeliv")
    with pytest.raises(RuntimeError):
        media_orch._finalize(db_session, job, result)
    db_session.rollback()
    assert _alerts(db_session, "media_finished") == []


def test_run_with_two_run_debits_alerts_the_first_payer(db_session, project):
    """M6: two "run" debits for one run must not hide the alert (MultipleResultsFound)."""
    from backend.models import CreditTransaction
    from backend.services.notification_events import notify_generation

    db_session.add(User(id="u-second", email="second@example.com", hashed_password="x"))
    db_session.add(Run(id="run-2deb", project_id="p-hook", status="succeeded"))
    t0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
    for tid, uid, at in (("t-b", "u-second", t0 + timedelta(minutes=1)), ("t-a", "u-hook", t0)):
        db_session.add(
            CreditTransaction(
                id=tid,
                user_id=uid,
                amount=-10,
                transaction_type="deduction",
                reference_id="run-2deb",
                reference_type="run",
                created_at=at,
            )
        )
    db_session.commit()
    notify_generation(db_session, db_session.get(Run, "run-2deb"), ok=True, count=2)
    rows = _alerts(db_session, "generation_finished")
    assert [(r.user_id, r.dedupe_key) for r in rows] == [("u-hook", "generation_finished:run-2deb")]


def test_failed_duplicate_lookup_in_notify_rolls_back(db_session, owner, aborted):
    """Codex review of 28789c1: the dedupe clash's own lookup can fail on Postgres too."""
    from backend.services.notifications import notify

    kw = dict(
        user_id="u-hook",
        event_type="publish_succeeded",
        dedupe_key="publish_succeeded:sp-dup:0",
        title="t",
        body="b",
        link="/dashboard",
    )
    assert notify(db_session, **kw) is not None
    aborted.arm("SELECT notifications.id")
    assert notify(db_session, **kw) is None  # the clash, then its lookup fails
    assert aborted.failures == 1 and aborted.rollbacks >= 1
    assert db_session.query(User).count() == 1


def test_expired_mapped_lot_with_an_aborted_read_never_raises(db_session, owner, aborted):
    """Codex review of 28789c1: the except block must not reload an expired object."""
    from backend.models import CreditLot

    lot = CreditLot(
        id="L-exp",
        user_id="u-hook",
        source="allowance",
        amount=5,
        remaining=5,
        expires_at=datetime.now(timezone.utc) + timedelta(days=2),
    )
    db_session.add(lot)
    db_session.commit()
    db_session.expire(lot)  # as after another lot's rollback in scan_expiring
    aborted.abort_now()
    events.notify_credits_expiring(db_session, lot)  # its reads fail; must not raise
    assert aborted.rollbacks >= 1
    assert db_session.query(User).count() == 1


def test_failed_duplicate_lookup_keeps_the_callers_pending_rows(db_session, owner, aborted):
    """Codex review of 01b13c1: the lookup recovers in its own savepoint, not a full rollback."""
    from backend.services.notifications import notify

    kw = dict(
        user_id="u-hook",
        event_type="publish_succeeded",
        dedupe_key="publish_succeeded:sp-keep:0",
        title="t",
        body="b",
        link="/dashboard",
    )
    assert notify(db_session, **kw) is not None
    db_session.add(Client(id="c-pending", user_id="u-hook", name="Pending Co"))
    db_session.flush()
    aborted.arm("SELECT notifications.id")
    assert notify(db_session, **kw) is None
    assert aborted.failures == 1 and not aborted.aborted
    db_session.commit()
    db_session.expire_all()
    assert db_session.get(Client, "c-pending") is not None


def test_a_callers_bad_pending_row_leaves_the_session_usable(db_session, owner):
    """Codex review of be06de0: the savepoint's own flush can fail on the caller's row."""
    from sqlalchemy import text

    from backend.services.notifications import notify

    db_session.add(Client(id="c-hook", user_id="u-hook", name="Duplicate"))  # PK exists
    assert (
        notify(
            db_session,
            user_id="u-hook",
            event_type="publish_succeeded",
            dedupe_key="publish_succeeded:sp-bad:0",
            title="t",
            body="b",
            link="/dashboard",
        )
        is None
    )
    assert db_session.execute(text("SELECT 1")).scalar() == 1  # usable right away
