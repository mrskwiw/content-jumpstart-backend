"""
BUGS #308: a double-clicked "Confirm & start" must start one run, not two.

``POST /api/media/generate`` takes an ``idempotency_key``. A retry (or a second click)
with the same key replays the first run instead of starting and billing another.
"""

from backend.models import User
from backend.models.media import MediaJob
from backend.utils.auth import create_access_token, get_password_hash

PW = "Zx9!qWmp7Kt#"  # pragma: allowlist secret


def _make_user(db, email, uid):
    u = User(
        id=uid,
        email=email,
        hashed_password=get_password_hash(PW),
        full_name="Op",
        is_active=True,
        is_superuser=False,
    )
    db.add(u)
    db.commit()
    db.refresh(u)
    return u


def _hdr(user):
    return {"Authorization": f"Bearer {create_access_token(data={'sub': user.id})}"}


def _generate(client, user, key=None, script="hello"):
    body = {"pipeline": "talking_head", "spec": {"script": script}, "confirm": True}
    if key:
        body["idempotency_key"] = key
    return client.post("/api/media/generate", json=body, headers=_hdr(user))


def _jobs(db, user_id):
    db.expire_all()
    return db.query(MediaJob).filter(MediaJob.user_id == user_id).all()


def test_same_key_starts_one_run(client, db_session, monkeypatch):
    monkeypatch.setenv("MEDIA_DRY_RUN", "true")
    u = _make_user(db_session, "mg-idem@example.com", "user-mgidem")
    a = _generate(client, u, key="run-key-0001")
    b = _generate(client, u, key="run-key-0001")
    assert a.status_code == 200, a.text
    assert b.status_code == 200, b.text
    assert a.json()["root_job"]["id"] == b.json()["root_job"]["id"]
    assert a.json()["root_job"]["pipeline_run_id"] == b.json()["root_job"]["pipeline_run_id"]
    assert b.json()["confirmed"] is True
    # talking_head = 2 stages, started once.
    assert len(_jobs(db_session, u.id)) == 2


def test_different_keys_start_separate_runs(client, db_session, monkeypatch):
    monkeypatch.setenv("MEDIA_DRY_RUN", "true")
    u = _make_user(db_session, "mg-idem2@example.com", "user-mgidem2")
    a = _generate(client, u, key="run-key-0001")
    b = _generate(client, u, key="run-key-0002")
    assert a.json()["root_job"]["pipeline_run_id"] != b.json()["root_job"]["pipeline_run_id"]
    assert len(_jobs(db_session, u.id)) == 4


def test_key_is_scoped_to_the_user(client, db_session, monkeypatch):
    monkeypatch.setenv("MEDIA_DRY_RUN", "true")
    u1 = _make_user(db_session, "mg-idem3@example.com", "user-mgidem3")
    u2 = _make_user(db_session, "mg-idem4@example.com", "user-mgidem4")
    a = _generate(client, u1, key="shared-key-01")
    b = _generate(client, u2, key="shared-key-01")
    assert a.json()["root_job"]["id"] != b.json()["root_job"]["id"]


def test_no_key_keeps_the_old_behaviour(client, db_session, monkeypatch):
    monkeypatch.setenv("MEDIA_DRY_RUN", "true")
    u = _make_user(db_session, "mg-idem5@example.com", "user-mgidem5")
    assert _generate(client, u).status_code == 200
    assert _generate(client, u).status_code == 200
    assert len(_jobs(db_session, u.id)) == 4


def test_failed_start_releases_the_key(client, db_session, monkeypatch):
    """A refused start (over budget / unavailable) must leave the key reusable."""
    monkeypatch.delenv("MEDIA_DRY_RUN", raising=False)
    u = _make_user(db_session, "mg-idem6@example.com", "user-mgidem6")
    bad = _generate(client, u, key="run-key-0009")
    assert bad.status_code in (400, 402), bad.text
    monkeypatch.setenv("MEDIA_DRY_RUN", "true")
    good = _generate(client, u, key="run-key-0009")
    assert good.status_code == 200, good.text


def test_invalid_key_is_rejected(client, db_session, monkeypatch):
    monkeypatch.setenv("MEDIA_DRY_RUN", "true")
    u = _make_user(db_session, "mg-idem7@example.com", "user-mgidem7")
    assert _generate(client, u, key="short").status_code == 422


def test_record_completion_failure_creates_no_jobs_and_frees_the_key(
    client, db_session, monkeypatch
):
    """The record is completed in the same commit that creates the jobs: if completing it
    fails, no job exists, nothing was billed, and the key is free for a retry."""
    from backend.services import request_records

    monkeypatch.setenv("MEDIA_DRY_RUN", "true")
    u = _make_user(db_session, "mg-idem-fail@example.com", "user-mgidemf")

    def boom(*a, **k):
        raise RuntimeError("db hiccup")

    monkeypatch.setattr(request_records, "complete", boom)
    failed = _generate(client, u, key="run-key-fail1")
    assert failed.status_code == 500
    assert len(_jobs(db_session, u.id)) == 0

    monkeypatch.undo()
    monkeypatch.setenv("MEDIA_DRY_RUN", "true")
    retry = _generate(client, u, key="run-key-fail1")
    assert retry.status_code == 200, retry.text
    assert len(_jobs(db_session, u.id)) == 2


def test_failure_after_the_jobs_commit_keeps_the_claim(client, db_session, monkeypatch):
    """An exception after the jobs are committed (e.g. while submitting the root to the
    provider) must not release the key: a same-key retry replays the existing run
    instead of starting and billing a second one."""
    from backend.services.media import orchestrator

    monkeypatch.setenv("MEDIA_DRY_RUN", "true")
    u = _make_user(db_session, "mg-idem-post@example.com", "user-mgidemp")

    def boom(*a, **k):
        raise RuntimeError("provider exploded")

    monkeypatch.setattr(orchestrator, "_submit_job", boom)
    failed = _generate(client, u, key="run-key-post1")
    assert failed.status_code == 500
    jobs = _jobs(db_session, u.id)
    assert len(jobs) == 2

    monkeypatch.undo()
    monkeypatch.setenv("MEDIA_DRY_RUN", "true")
    retry = _generate(client, u, key="run-key-post1")
    assert retry.status_code in (200, 409), retry.text
    if retry.status_code == 200:
        assert retry.json().get("replayed") is True
        assert retry.json()["root_job"]["pipeline_run_id"] == jobs[0].pipeline_run_id
    assert len(_jobs(db_session, u.id)) == 2
