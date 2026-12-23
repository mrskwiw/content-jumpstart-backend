"""issue-006: a failed media stage must never strand its dependents.

A stage that can no longer be retried (aged past RETRY_HORIZON, or failed for a
reason a retry can't fix, like a missing provider key) must become terminal, and
its linear and fan-in dependents must fail with it, so the run reads "Failed" and
any credits it held are refunded. A stage still inside the horizon keeps retrying.
"""

import json
from datetime import timedelta

import pytest

from backend.models import User
from backend.models.media import MediaJob
from backend.services import credit_lots, credit_service
from backend.services.media import orchestrator
from backend.services.media.providers import (
    MediaKind,
    MediaResult,
    NotImplementedProvider,
    get_provider,
)
from backend.utils.auth import get_password_hash

PW = "Zx9!qWmp7Kt#"  # pragma: allowlist secret

_ALL_KEYS = (
    "ELEVENLABS_API_KEY",
    "HEYGEN_API_KEY",
    "KLING_API_KEY",
    "BFL_API_KEY",
    "SYNC_API_KEY",
    "AUPHONIC_API_KEY",
)


def _user(db, uid, credits=0):
    """Create an active user, optionally holding `credits`."""
    db.add(
        User(
            id=uid,
            email=f"{uid}@example.com",
            hashed_password=get_password_hash(PW),
            is_active=True,
        )
    )
    db.commit()
    if credits:
        credit_lots.grant(db, uid, credits, source="test")
        db.commit()


def _aged():
    """A created_at just past the retry horizon."""
    return orchestrator._now() - orchestrator.RETRY_HORIZON - timedelta(minutes=5)


@pytest.fixture
def no_keys(monkeypatch):
    """Real providers with no credentials configured (no dry-run)."""
    monkeypatch.delenv("MEDIA_DRY_RUN", raising=False)
    for key in _ALL_KEYS:
        monkeypatch.delenv(key, raising=False)
    return monkeypatch


def _run_jobs(db, run_id):
    return db.query(MediaJob).filter(MediaJob.pipeline_run_id == run_id).all()


# ── 1. a transient failure aged past the horizon ─────────────────────────────


def test_aged_transient_failure_becomes_terminal_and_fails_linear_children(db_session, monkeypatch):
    monkeypatch.setenv("MEDIA_DRY_RUN", "true")
    _user(db_session, "u-i6-aged")
    db_session.add_all(
        [
            MediaJob(
                id="i6-p",
                user_id="u-i6-aged",
                kind="tts",
                provider="stub",
                status="failed",
                error_message="ElevenLabs 503: busy",
                retry_count=1,
                created_at=_aged(),
            ),
            MediaJob(
                id="i6-c",
                user_id="u-i6-aged",
                kind="avatar_video",
                provider="stub",
                status="awaiting_dependency",
                parent_job_id="i6-p",
            ),
            MediaJob(
                id="i6-g",
                user_id="u-i6-aged",
                kind="assemble",
                provider="stub",
                status="awaiting_dependency",
                parent_job_id="i6-c",
            ),
        ]
    )
    db_session.commit()

    orchestrator.process_due(db_session)
    db_session.expire_all()

    parent = db_session.get(MediaJob, "i6-p")
    assert parent.status == "failed"
    # Terminal now: it will never be retried, so it must say so.
    assert parent.retry_count == orchestrator.MAX_RETRIES
    # The original error is kept for the user.
    assert parent.error_message == "ElevenLabs 503: busy"
    for jid in ("i6-c", "i6-g"):
        child = db_session.get(MediaJob, jid)
        assert child.status == "failed"
        assert child.retry_count == orchestrator.MAX_RETRIES


def test_job_inside_horizon_is_still_retried(db_session, monkeypatch):
    monkeypatch.setenv("MEDIA_DRY_RUN", "true")
    _user(db_session, "u-i6-recent")
    db_session.add_all(
        [
            MediaJob(
                id="i6-rp",
                user_id="u-i6-recent",
                kind="tts",
                provider="stub",
                status="failed",
                retry_count=1,
                input_json="{}",
            ),
            MediaJob(
                id="i6-rc",
                user_id="u-i6-recent",
                kind="avatar_video",
                provider="stub",
                status="awaiting_dependency",
                parent_job_id="i6-rp",
            ),
        ]
    )
    db_session.commit()

    orchestrator.process_due(db_session)
    db_session.expire_all()

    assert db_session.get(MediaJob, "i6-rp").status == "processing"
    assert db_session.get(MediaJob, "i6-rc").status == "awaiting_dependency"


# ── 2. missing or invalid credentials are terminal on the first attempt ──────


def test_missing_credentials_fail_terminally_on_first_attempt(db_session, no_keys):
    _user(db_session, "u-i6-nokey")
    tracker = orchestrator.submit_pipeline(
        db_session, "u-i6-nokey", pipeline="talking_head", spec={"script": "hello"}
    )
    # No worker tick: the submit itself must settle the whole run.
    jobs = {j.stage_index: j for j in _run_jobs(db_session, tracker.pipeline_run_id)}
    assert jobs[0].status == "failed"
    assert jobs[0].retry_count == orchestrator.MAX_RETRIES
    assert "isn't configured" in (jobs[0].error_message or "")
    assert jobs[1].status == "failed"
    assert jobs[1].retry_count == orchestrator.MAX_RETRIES


def test_missing_credentials_failure_is_not_requeued_by_worker(db_session, no_keys):
    _user(db_session, "u-i6-nokey2")
    tracker = orchestrator.submit_pipeline(
        db_session, "u-i6-nokey2", pipeline="audio_only", spec={"script": "hello"}
    )
    summary = orchestrator.process_due(db_session)
    db_session.refresh(tracker)
    assert tracker.status == "failed"
    assert tracker.retry_count == orchestrator.MAX_RETRIES
    assert summary["processed"] == 0


@pytest.mark.parametrize(
    "status_code, retryable",
    [(401, False), (403, False), (429, True), (500, True), (503, True)],
)
def test_http_auth_errors_are_not_retryable(no_keys, monkeypatch, status_code, retryable):
    import requests

    class _Resp:
        def __init__(self):
            self.status_code = status_code
            self.text = "nope"
            self.content = b""

    monkeypatch.setenv("ELEVENLABS_API_KEY", "bad-key")  # pragma: allowlist secret
    monkeypatch.setenv("ELEVENLABS_VOICE_ID", "v1")
    monkeypatch.setattr(requests, "post", lambda *a, **k: _Resp())
    result = get_provider(MediaKind.TTS, "elevenlabs_tts").start({"script": "hi"})
    assert result.ok is False
    assert result.retryable is retryable


def test_not_implemented_provider_is_not_retryable():
    result = NotImplementedProvider(MediaKind.GEN_IMAGE, "ideogram").start({})
    assert result.ok is False
    assert result.retryable is False


def test_transient_provider_error_still_retries(db_session, monkeypatch):
    """A generic provider error keeps the old transient behaviour."""
    monkeypatch.setenv("MEDIA_DRY_RUN", "true")
    _user(db_session, "u-i6-trans")
    job = MediaJob(
        id="i6-t",
        user_id="u-i6-trans",
        kind="tts",
        provider="stub",
        status="processing",
        input_json="{}",
    )
    db_session.add(job)
    db_session.commit()
    orchestrator._apply_result(db_session, job, MediaResult(ok=False, error="timeout"))
    assert job.status == "failed"
    assert job.retry_count == 1


# ── 3. fan-in (cinematic) ────────────────────────────────────────────────────


def _cinematic(db, uid):
    tracker = orchestrator.submit_pipeline(
        db, uid, pipeline="cinematic", spec={"scenes": ["a", "b"], "script": "hi"}
    )
    return tracker.pipeline_run_id


def test_cinematic_missing_credentials_fails_whole_run(db_session, no_keys):
    _user(db_session, "u-i6-cine")
    run_id = _cinematic(db_session, "u-i6-cine")
    orchestrator.process_due(db_session)
    db_session.expire_all()
    jobs = _run_jobs(db_session, run_id)
    assert jobs and all(j.status == "failed" for j in jobs)
    assert all(j.retry_count == orchestrator.MAX_RETRIES for j in jobs)


def test_cinematic_aged_clip_failure_fails_fan_in_stages(db_session, monkeypatch):
    monkeypatch.setenv("MEDIA_DRY_RUN", "true")
    _user(db_session, "u-i6-cage")
    run_id = _cinematic(db_session, "u-i6-cage")
    clip = next(j for j in _run_jobs(db_session, run_id) if j.kind == "gen_clip")
    clip.status = "failed"
    clip.retry_count = 1
    clip.created_at = _aged()
    db_session.commit()

    orchestrator.process_due(db_session)
    db_session.expire_all()

    clip = db_session.get(MediaJob, clip.id)
    assert clip.status == "failed"
    assert clip.retry_count == orchestrator.MAX_RETRIES
    jobs = _run_jobs(db_session, run_id)
    assert all(j.status != "awaiting_dependency" for j in jobs)
    assemblers = [j for j in jobs if j.kind == "assemble"]
    assert assemblers and all(a.status == "failed" for a in assemblers)


def test_fan_in_waits_while_a_dep_can_still_retry(db_session, monkeypatch):
    """A dep that failed transiently and may yet succeed must not fail its fan-in stage."""
    monkeypatch.setenv("MEDIA_DRY_RUN", "true")
    _user(db_session, "u-i6-cwait")
    run_id = _cinematic(db_session, "u-i6-cwait")
    clip = next(j for j in _run_jobs(db_session, run_id) if j.kind == "gen_clip")
    clip.status = "failed"
    clip.retry_count = 1
    db_session.commit()

    assert orchestrator._promote_fanin(db_session) == 0
    concat = next(
        j
        for j in _run_jobs(db_session, run_id)
        if j.kind == "assemble" and clip.id in json.loads(j.input_json).get("_depends_on", [])
    )
    assert concat.status == "awaiting_dependency"


# ── 4. refunds ───────────────────────────────────────────────────────────────


def _charged_image_job(db, uid, **over):
    _user(db, uid, credits=100)
    credit_service.deduct_credits(db, uid, 10, description="image", reference_id=f"{uid}-job")
    fields = {
        "id": f"{uid}-job",
        "user_id": uid,
        "kind": "gen_image",
        "provider": "flux",
        "status": "failed",
        "retry_count": 1,
        "input_json": json.dumps({"prompt": "a lighthouse"}),
        "credits_charged": 10,
    }
    fields.update(over)
    job = MediaJob(**fields)
    db.add(job)
    db.commit()
    return job


def test_aged_charged_job_is_refunded_by_the_worker(db_session, monkeypatch):
    monkeypatch.setenv("MEDIA_DRY_RUN", "true")
    job = _charged_image_job(db_session, "u-i6-ref1", created_at=_aged())
    assert credit_service.live_balance(db_session, "u-i6-ref1") == 90

    summary = orchestrator.process_due(db_session)
    db_session.expire_all()

    job = db_session.get(MediaJob, job.id)
    assert job.retry_count == orchestrator.MAX_RETRIES
    assert job.credits_charged == 0
    assert summary["refunded"] == 1
    assert credit_service.live_balance(db_session, "u-i6-ref1") == 100


def test_missing_key_on_retry_refunds_in_the_same_tick(db_session, no_keys):
    job = _charged_image_job(db_session, "u-i6-ref2")
    orchestrator.process_due(db_session)
    db_session.expire_all()

    job = db_session.get(MediaJob, job.id)
    assert job.status == "failed"
    assert job.retry_count == orchestrator.MAX_RETRIES
    assert job.credits_charged == 0
    assert credit_service.live_balance(db_session, "u-i6-ref2") == 100
