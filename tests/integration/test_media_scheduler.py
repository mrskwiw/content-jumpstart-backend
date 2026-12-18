"""
Tests for the in-process media scheduler (Phase 12) and orchestrator edge paths.

Covers env gating, interval parsing, a single tick delegating to process_due on
SQLite (no advisory lock), the loop running until stopped, plus the orchestrator
branches the happy-path integration test doesn't hit: fail-then-retry in the
worker, per-stage budget rejection, terminal-job advance, and dry-run assembly
guard.
"""

import asyncio
from datetime import datetime, timezone

import pytest

from backend.models import User
from backend.models.media import MediaAsset, MediaJob
from backend.services.media import orchestrator
from backend.services.media import scheduler
from backend.utils.auth import get_password_hash

PW = "Zx9!qWmp7Kt#"  # pragma: allowlist secret


def _user(db, uid="u-sched"):
    u = User(
        id=uid, email=f"{uid}@example.com", hashed_password=get_password_hash(PW), is_active=True
    )
    db.add(u)
    db.commit()
    return u


# ── Scheduler ─────────────────────────────────────────────────────────────────


def test_enabled_env_gating(monkeypatch):
    monkeypatch.delenv("RUN_SCHEDULER", raising=False)
    assert scheduler.enabled() is False
    monkeypatch.setenv("RUN_SCHEDULER", "true")
    assert scheduler.enabled() is True
    monkeypatch.setenv("RUN_SCHEDULER", "0")
    assert scheduler.enabled() is False


def test_interval_parsing(monkeypatch):
    monkeypatch.delenv("MEDIA_SCHEDULER_INTERVAL_SECONDS", raising=False)
    assert scheduler._interval_seconds() == 60
    monkeypatch.setenv("MEDIA_SCHEDULER_INTERVAL_SECONDS", "5")  # clamped to floor of 10
    assert scheduler._interval_seconds() == 10
    monkeypatch.setenv("MEDIA_SCHEDULER_INTERVAL_SECONDS", "90")
    assert scheduler._interval_seconds() == 90
    monkeypatch.setenv("MEDIA_SCHEDULER_INTERVAL_SECONDS", "not-a-number")
    assert scheduler._interval_seconds() == 60


def test_tick_delegates_to_process_due_on_sqlite(db_session, monkeypatch):
    monkeypatch.setattr(scheduler, "SessionLocal", lambda: db_session)
    monkeypatch.setattr(db_session, "close", lambda: None)  # keep fixture session open
    calls = {"n": 0}

    def spy(db, **kw):
        calls["n"] += 1
        return {"processed": 1}

    monkeypatch.setattr(orchestrator, "process_due", spy)
    scheduler._tick()
    assert calls["n"] == 1


def test_scheduler_loop_runs_until_stopped(monkeypatch):
    stop = asyncio.Event()
    calls = {"n": 0}

    def fake_tick():
        calls["n"] += 1
        stop.set()

    monkeypatch.setattr(scheduler, "_tick", fake_tick)
    monkeypatch.setenv("MEDIA_SCHEDULER_INTERVAL_SECONDS", "10")
    asyncio.run(scheduler.scheduler_loop(stop))
    assert calls["n"] >= 1


def test_scheduler_loop_survives_tick_exception_and_interval_timeout(monkeypatch):
    """A raised tick is logged, not fatal; the interval wait times out and re-ticks."""
    stop = asyncio.Event()
    calls = {"n": 0}

    def flaky_tick():
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("bad tick")  # caught + logged, loop must continue
        stop.set()  # second tick ends the loop

    monkeypatch.setattr(scheduler, "_tick", flaky_tick)
    # Tiny interval so `wait_for(stop.wait())` times out immediately between ticks
    # (the TimeoutError → pass path) without a real 10s sleep.
    monkeypatch.setattr(scheduler, "_interval_seconds", lambda: 0.01)
    asyncio.run(scheduler.scheduler_loop(stop))
    assert calls["n"] >= 2


class _PgResult:
    def __init__(self, val):
        self._val = val

    def scalar(self):
        return self._val


class _PgDB:
    """Minimal stand-in for a PostgreSQL session exercising the advisory-lock path."""

    def __init__(self, lock_granted):
        self._lock_granted = lock_granted
        self.statements = []

        class _Dialect:
            name = "postgresql"

        class _Bind:
            dialect = _Dialect()

        self.bind = _Bind()

    def execute(self, statement, params=None):
        self.statements.append(str(statement))
        # Only the try-advisory-lock call's scalar() is read; unlock is fire-and-forget.
        return _PgResult(self._lock_granted)

    def close(self):
        pass


def test_tick_postgres_lock_acquired_processes_and_unlocks(monkeypatch):
    db = _PgDB(lock_granted=True)
    monkeypatch.setattr(scheduler, "SessionLocal", lambda: db)
    # The fake DB models only the advisory lock; the workspace is open.
    monkeypatch.setattr("backend.services.workspace_wipe.is_workspace_locked", lambda db: False)
    calls = {"n": 0}

    def spy(d, **kw):
        calls["n"] += 1
        return {"processed": 2}

    monkeypatch.setattr(orchestrator, "process_due", spy)
    scheduler._tick()
    assert calls["n"] == 1
    # Both the lock and the (finally) unlock statements were issued.
    assert len(db.statements) == 2


def test_tick_postgres_lock_contended_returns_early(monkeypatch):
    db = _PgDB(lock_granted=False)
    monkeypatch.setattr(scheduler, "SessionLocal", lambda: db)
    # The fake DB models only the advisory lock; the workspace is open.
    monkeypatch.setattr("backend.services.workspace_wipe.is_workspace_locked", lambda db: False)
    calls = {"n": 0}

    monkeypatch.setattr(
        orchestrator, "process_due", lambda d, **kw: calls.__setitem__("n", calls["n"] + 1)
    )
    scheduler._tick()
    assert calls["n"] == 0  # another worker holds the lock → this tick does nothing
    assert len(db.statements) == 1  # only the try-lock; no process_due, no unlock


# ── Orchestrator edge paths ───────────────────────────────────────────────────


def test_submit_pipeline_unknown_raises(db_session):
    _user(db_session, "u-unknownp")
    with pytest.raises(ValueError):
        orchestrator.submit_pipeline(db_session, "u-unknownp", pipeline="nope", spec={})


def test_advance_noop_on_terminal_job(db_session):
    job = MediaJob(id="j-term", user_id="u", kind="tts", provider="stub", status="done")
    db_session.add(job)
    db_session.commit()
    assert orchestrator.advance(db_session, job).status == "done"


def test_worker_retries_failed_job(db_session, monkeypatch):
    monkeypatch.setenv("MEDIA_DRY_RUN", "true")
    _user(db_session, "u-retry")
    # A previously-failed, still-retryable job.
    job = MediaJob(
        id="j-retry",
        user_id="u-retry",
        kind="tts",
        provider="elevenlabs_tts",
        status="failed",
        input_json="{}",
        retry_count=1,
    )
    db_session.add(job)
    db_session.commit()

    summary = orchestrator.process_due(db_session)
    db_session.refresh(job)
    # Re-queued → submitted to the stub → now in flight.
    assert job.status == "processing"
    assert summary["submitted"] >= 1


def test_submit_job_budget_rejection_marks_failed(db_session, monkeypatch):
    monkeypatch.setenv("MEDIA_DRY_RUN", "true")
    monkeypatch.setenv("MEDIA_MAX_JOB_COST_CENTS", "1")
    _user(db_session, "u-rej")
    job = MediaJob(
        id="j-rej",
        user_id="u-rej",
        kind="gen_clip",
        provider="kling",  # ~96¢ for the default 8s, over the 1¢ cap
        status="queued",
        input_json="{}",
    )
    db_session.add(job)
    db_session.commit()
    orchestrator._submit_job(db_session, job)
    assert job.status == "failed"
    assert "cap" in (job.error_message or "").lower()
    # Budget rejection is non-transient → retries exhausted immediately.
    assert job.retry_count == orchestrator.MAX_RETRIES


def test_budget_failed_job_not_requeued_by_worker(db_session, monkeypatch):
    monkeypatch.setenv("MEDIA_DRY_RUN", "true")
    monkeypatch.setenv("MEDIA_MAX_JOB_COST_CENTS", "1")
    _user(db_session, "u-bt")
    job = MediaJob(
        id="j-bt",
        user_id="u-bt",
        kind="gen_clip",
        provider="kling",
        status="queued",
        input_json="{}",
    )
    db_session.add(job)
    db_session.commit()
    orchestrator._submit_job(db_session, job)  # terminal budget failure

    # The worker must NOT requeue a terminally budget-failed job every tick.
    summary = orchestrator.process_due(db_session)
    db_session.refresh(job)
    assert job.status == "failed"
    assert summary["submitted"] == 0


def test_terminal_failure_cascades_to_descendants(db_session, monkeypatch):
    # Linear (parent-chained) cascade via _fail_descendants.
    monkeypatch.setenv("MEDIA_DRY_RUN", "true")
    _user(db_session, "u-casc2")
    root = orchestrator.submit_pipeline(
        db_session, "u-casc2", pipeline="talking_head", spec={"script": "x"}
    )
    # Force the in-flight root stage (TTS) to fail terminally.
    orchestrator._mark_failed(db_session, root, "boom", terminal=True)

    stages = (
        db_session.query(MediaJob)
        .filter(MediaJob.pipeline == "talking_head", MediaJob.user_id == "u-casc2")
        .all()
    )
    assert len(stages) == 2
    # The downstream HeyGen stage isn't left stranded in awaiting_dependency.
    assert all(s.status == "failed" for s in stages)


def test_worker_reconciles_preexisting_orphans(db_session, monkeypatch):
    monkeypatch.setenv("MEDIA_DRY_RUN", "true")
    _user(db_session, "u-orphan")
    # Simulate a subtree left half-failed (parent terminal, children stranded) —
    # e.g. a cascade interrupted by a crash, or an orphan predating the cascade.
    db_session.add(
        MediaJob(
            id="p0",
            user_id="u-orphan",
            kind="tts",
            provider="stub",
            status="failed",
            retry_count=orchestrator.MAX_RETRIES,  # terminally failed before the crash
        )
    )
    db_session.add(
        MediaJob(
            id="c1",
            user_id="u-orphan",
            kind="avatar_video",
            provider="stub",
            status="awaiting_dependency",
            parent_job_id="p0",
        )
    )
    db_session.add(
        MediaJob(
            id="c2",
            user_id="u-orphan",
            kind="assemble",
            provider="stub",
            status="awaiting_dependency",
            parent_job_id="c1",
        )
    )
    db_session.commit()

    summary = orchestrator.process_due(db_session)
    assert summary["reconciled"] == 2
    for jid in ("c1", "c2"):
        assert db_session.get(MediaJob, jid).status == "failed"


def test_reconcile_skips_transiently_failed_parent(db_session, monkeypatch):
    monkeypatch.setenv("MEDIA_DRY_RUN", "true")
    _user(db_session, "u-trans")
    # Parent failed but still under the retry cap → the worker will retry it and it
    # may yet succeed, so its child must stay awaiting_dependency (not reconciled).
    db_session.add(
        MediaJob(
            id="tp",
            user_id="u-trans",
            kind="tts",
            provider="stub",
            status="failed",
            retry_count=1,
        )
    )
    db_session.add(
        MediaJob(
            id="tc",
            user_id="u-trans",
            kind="avatar_video",
            provider="stub",
            status="awaiting_dependency",
            parent_job_id="tp",
        )
    )
    db_session.commit()

    assert orchestrator._reconcile_orphans(db_session) == 0
    assert db_session.get(MediaJob, "tc").status == "awaiting_dependency"

    # Once the parent exhausts its retries, the child is reconciled to failed.
    tp = db_session.get(MediaJob, "tp")
    tp.retry_count = orchestrator.MAX_RETRIES
    db_session.commit()
    assert orchestrator._reconcile_orphans(db_session) == 1
    assert db_session.get(MediaJob, "tc").status == "failed"


def test_reconcile_fails_orphan_behind_aged_out_parent(db_session, monkeypatch):
    monkeypatch.setenv("MEDIA_DRY_RUN", "true")
    _user(db_session, "u-aged")
    # A parent that failed transiently (retry_count < MAX_RETRIES) but aged past the
    # retry horizon — the worker will NEVER retry it, so its child would otherwise
    # be stuck in awaiting_dependency forever. Reconcile must fail it.
    old = datetime(2020, 1, 1, tzinfo=timezone.utc)
    db_session.add(
        MediaJob(
            id="ap",
            user_id="u-aged",
            kind="tts",
            provider="stub",
            status="failed",
            retry_count=1,
            created_at=old,
        )
    )
    db_session.add(
        MediaJob(
            id="ac",
            user_id="u-aged",
            kind="avatar_video",
            provider="stub",
            status="awaiting_dependency",
            parent_job_id="ap",
        )
    )
    db_session.commit()

    assert orchestrator._reconcile_orphans(db_session) == 1
    assert db_session.get(MediaJob, "ac").status == "failed"


def test_assemble_requires_dry_run(db_session, monkeypatch):
    monkeypatch.delenv("MEDIA_DRY_RUN", raising=False)
    _user(db_session, "u-asm")
    db_session.add(
        MediaJob(id="j-asm", user_id="u-asm", kind="tts", provider="stub", status="done")
    )
    db_session.add(
        MediaAsset(id="a-asm", user_id="u-asm", job_id="j-asm", kind="clip", url="https://x/y.mp4")
    )
    db_session.commit()
    with pytest.raises(NotImplementedError):
        orchestrator.assemble(db_session, "u-asm", ["a-asm"])


def test_assemble_unknown_asset_raises(db_session, monkeypatch):
    monkeypatch.setenv("MEDIA_DRY_RUN", "true")
    _user(db_session, "u-asm2")
    with pytest.raises(ValueError):
        orchestrator.assemble(db_session, "u-asm2", ["does-not-exist"])


def test_cancel_cascades_to_children(db_session, monkeypatch):
    monkeypatch.setenv("MEDIA_DRY_RUN", "true")
    _user(db_session, "u-casc")
    root = orchestrator.submit_pipeline(
        db_session, "u-casc", pipeline="talking_head", spec={"script": "x"}
    )
    orchestrator.cancel_job(db_session, root)
    child = db_session.query(MediaJob).filter(MediaJob.parent_job_id == root.id).first()
    assert root.status == "canceled"
    assert child.status == "canceled"
