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
    assert "your client" in rows[0].body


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
