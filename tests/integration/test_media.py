"""
Integration tests for Phase 12 — Media Generation (P12.1 backbone).

Exercises the full estimate → confirm → submit → poll → chain lifecycle via the
dry-run StubProvider, the superuser `process-due` worker, DAG chaining across
pipeline stages, the budget gate (HTTP 402), fail-closed behaviour without
dry-run, per-user ownership, cancellation, webhook HMAC verification, and manual
assembly. No real provider is ever contacted.
"""

from backend.models import Client, Deliverable, Project, User
from backend.utils.auth import create_access_token, get_password_hash

PW = "Zx9!qWmp7Kt#"  # pragma: allowlist secret


def _make_user(db, email, uid, is_superuser=False):
    u = User(
        id=uid,
        email=email,
        hashed_password=get_password_hash(PW),
        full_name="Op",
        is_active=True,
        is_superuser=is_superuser,
    )
    db.add(u)
    db.commit()
    db.refresh(u)
    return u


def _hdr(user):
    return {"Authorization": f"Bearer {create_access_token(data={'sub': user.id})}"}


def _dry_run(monkeypatch):
    monkeypatch.setenv("MEDIA_DRY_RUN", "true")


# ── Pipelines & estimation ────────────────────────────────────────────────────


def test_list_pipelines(client, db_session):
    u = _make_user(db_session, "media-pl@example.com", "user-mediapl")
    r = client.get("/api/media/pipelines", headers=_hdr(u))
    assert r.status_code == 200, r.text
    pipelines = r.json()["pipelines"]
    assert "talking_head" in pipelines and "cinematic" in pipelines
    # talking_head is TTS → avatar.
    kinds = [s["kind"] for s in pipelines["talking_head"]]
    assert kinds == ["tts", "avatar_video"]


def test_estimate_without_confirm_does_not_submit(client, db_session, monkeypatch):
    u = _make_user(db_session, "media-est@example.com", "user-mediaest")
    r = client.post(
        "/api/media/generate",
        json={"pipeline": "cinematic", "spec": {"prompt": "a sunset"}, "confirm": False},
        headers=_hdr(u),
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["confirmed"] is False
    assert body["estimate"]["total_cost_cents"] > 0
    # Nothing was created.
    assert client.get("/api/media/jobs", headers=_hdr(u)).json() == []


def test_unknown_pipeline_400(client, db_session):
    u = _make_user(db_session, "media-unk@example.com", "user-mediaunk")
    r = client.post(
        "/api/media/generate",
        json={"pipeline": "nope", "spec": {}, "confirm": True},
        headers=_hdr(u),
    )
    assert r.status_code == 400, r.text


# ── Submit → worker → chain ───────────────────────────────────────────────────


def test_generate_and_process_due_completes_pipeline(client, db_session, monkeypatch):
    _dry_run(monkeypatch)
    user = _make_user(db_session, "media-gen@example.com", "user-mediagen")
    admin = _make_user(db_session, "media-admin@example.com", "user-mediaadmin", is_superuser=True)

    r = client.post(
        "/api/media/generate",
        json={"pipeline": "talking_head", "spec": {"script": "hello"}, "confirm": True},
        headers=_hdr(user),
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["confirmed"] is True
    root = body["root_job"]
    # Stage 0 was submitted to the stub and is now in flight.
    assert root["status"] == "processing"
    assert root["external_id"]

    # The worker (superuser) drives every user's in-flight jobs to completion.
    proc = client.post("/api/media/process-due", headers=_hdr(admin))
    assert proc.status_code == 200, proc.text

    jobs = client.get("/api/media/jobs?pipeline=talking_head", headers=_hdr(user)).json()
    assert len(jobs) == 2
    assert all(j["status"] == "done" for j in jobs)
    # Bug #307: the Jobs page shows when each job was created.
    assert all(j.get("created_at") for j in jobs)

    # The last stage produced a `final` asset; earlier stages produced clips.
    last = next(j for j in jobs if j["stage_index"] == 1)
    detail = client.get(f"/api/media/jobs/{last['id']}", headers=_hdr(user)).json()
    assert detail["assets"]
    asset = detail["assets"][0]
    assert asset["kind"] == "final"
    # url is now a durable storage key; the download endpoint mints a signed URL.
    assert asset["url"].startswith("media/")
    # Bug #311: dry-run never produced a file, so the download endpoints say so instead of
    # redirecting to a dead stub.local host.
    dl = client.get(
        f"/api/media/assets/{asset['id']}/download",
        headers=_hdr(user),
        follow_redirects=False,
    )
    assert dl.status_code == 409
    assert "dry run" in dl.json()["detail"].lower()
    assert "stub.local" not in dl.text
    # JSON variant for the SPA (a link can't carry the auth header).
    signed = client.get(f"/api/media/assets/{asset['id']}/url", headers=_hdr(user))
    assert signed.status_code == 409
    assert "dry run" in signed.json()["detail"].lower()
    assert "stub.local" not in signed.text


def test_gen_image_pipeline_end_to_end(client, db_session, monkeypatch):
    """IMAGE-GEN: kind=gen_image is reachable and its image asset persists under a
    real image extension (not an opaque .bin)."""
    _dry_run(monkeypatch)
    user = _make_user(db_session, "media-img@example.com", "user-mediaimg")
    admin = _make_user(
        db_session, "media-imgadm@example.com", "user-mediaimgadm", is_superuser=True
    )

    # MEDIA-WIZARD-01: images are charged per image and made only through the
    # visuals flow; /generate refuses them. The pipeline itself still runs the same,
    # so drive it through the orchestrator to keep checking persistence.
    from backend.services.media import orchestrator

    orchestrator.submit_pipeline(
        db_session, user.id, pipeline="gen_image", spec={"prompt": "a red bicycle"}
    )

    proc = client.post("/api/media/process-due", headers=_hdr(admin))
    assert proc.status_code == 200, proc.text

    jobs = client.get("/api/media/jobs?pipeline=gen_image", headers=_hdr(user)).json()
    assert len(jobs) == 1
    assert jobs[0]["status"] == "done"

    detail = client.get(f"/api/media/jobs/{jobs[0]['id']}", headers=_hdr(user)).json()
    asset = detail["assets"][0]
    # Stored under a real image extension so it downloads as an image, not a .bin blob.
    assert asset["url"].endswith(".png")

    dl = client.get(
        f"/api/media/assets/{asset['id']}/download",
        headers=_hdr(user),
        follow_redirects=False,
    )
    # Dry run produced no file: the endpoint says so rather than redirecting to a stub host.
    assert dl.status_code == 409


def test_client_scoped_gen_image_deliverable_is_categorized_as_image(
    client, db_session, monkeypatch
):
    """A client/project-scoped image run must catalog its Deliverable as `image`,
    not miscategorize it as `audio` (the audio/video-only default)."""
    _dry_run(monkeypatch)
    user = _make_user(db_session, "media-imgcli@example.com", "user-mediaimgcli")
    admin = _make_user(
        db_session, "media-imgcadm@example.com", "user-mediaimgcadm", is_superuser=True
    )
    db_session.add(Client(id="cli-img", user_id=user.id, name="Acme"))
    db_session.add(Project(id="prj-img", user_id=user.id, client_id="cli-img", name="Visuals"))
    db_session.commit()

    from backend.services.media import orchestrator

    orchestrator.submit_pipeline(
        db_session,
        user.id,
        pipeline="gen_image",
        spec={"prompt": "a red bicycle"},
        client_id="cli-img",
        project_id="prj-img",
    )
    assert client.post("/api/media/process-due", headers=_hdr(admin)).status_code == 200

    deliverable = (
        db_session.query(Deliverable).filter(Deliverable.client_id == "cli-img").one_or_none()
    )
    assert deliverable is not None
    assert deliverable.format == "image"


def test_generate_over_budget_returns_402(client, db_session, monkeypatch):
    _dry_run(monkeypatch)
    monkeypatch.setenv("MEDIA_MAX_JOB_COST_CENTS", "1")  # anything real is over budget
    user = _make_user(db_session, "media-budget@example.com", "user-mediabudget")
    r = client.post(
        "/api/media/generate",
        json={"pipeline": "cinematic", "spec": {"prompt": "expensive"}, "confirm": True},
        headers=_hdr(user),
    )
    assert r.status_code == 402, r.text
    # Fail-closed: no jobs created.
    assert client.get("/api/media/jobs", headers=_hdr(user)).json() == []


def test_fail_closed_without_dry_run(client, db_session, monkeypatch):
    # A real provider without credentials fails closed (no silent fallback). The
    # cinematic clip stage (kling) fails at submit; the terminal stage stays waiting.
    # MEDIA-WIZARD-01: the API now refuses an unavailable type before any job exists
    # (test_media_availability), so drive the orchestrator directly to keep proving
    # the provider layer still fails closed on its own.
    from backend.services.media import orchestrator

    monkeypatch.delenv("MEDIA_DRY_RUN", raising=False)
    monkeypatch.delenv("KLING_API_KEY", raising=False)
    user = _make_user(db_session, "media-real@example.com", "user-mediareal")
    r = client.post(
        "/api/media/generate",
        json={"pipeline": "cinematic", "spec": {"prompt": "x"}, "confirm": True},
        headers=_hdr(user),
    )
    assert r.status_code == 400, r.text
    orchestrator.submit_pipeline(db_session, user.id, pipeline="cinematic", spec={"prompt": "x"})
    jobs = client.get("/api/media/jobs?pipeline=cinematic", headers=_hdr(user)).json()
    clip = next(j for j in jobs if j["kind"] == "gen_clip")
    assert clip["status"] == "failed"
    # b54a2c6 stopped leaking raw env var names to users (_require_env): the job fails
    # closed with a generic "not configured" message that must not name the key.
    assert "isn't configured" in (clip["error_message"] or "")
    assert "KLING_API_KEY" not in (clip["error_message"] or "")


# ── Ownership, cancel ─────────────────────────────────────────────────────────


def test_job_not_visible_to_other_user(client, db_session, monkeypatch):
    _dry_run(monkeypatch)
    owner = _make_user(db_session, "media-own@example.com", "user-mediaown")
    other = _make_user(db_session, "media-oth@example.com", "user-mediaoth")
    root = client.post(
        "/api/media/generate",
        json={"pipeline": "audio_only", "spec": {"script": "x"}, "confirm": True},
        headers=_hdr(owner),
    ).json()["root_job"]
    r = client.get(f"/api/media/jobs/{root['id']}", headers=_hdr(other))
    assert r.status_code == 404


def test_cancel_job(client, db_session, monkeypatch):
    _dry_run(monkeypatch)
    user = _make_user(db_session, "media-cancel@example.com", "user-mediacancel")
    root = client.post(
        "/api/media/generate",
        json={"pipeline": "audio_only", "spec": {"script": "x"}, "confirm": True},
        headers=_hdr(user),
    ).json()["root_job"]
    c = client.post(f"/api/media/jobs/{root['id']}/cancel", headers=_hdr(user))
    assert c.status_code == 200, c.text
    assert c.json()["status"] == "canceled"
    # Cancelling a terminal job conflicts.
    again = client.post(f"/api/media/jobs/{root['id']}/cancel", headers=_hdr(user))
    assert again.status_code == 409


# ── Webhooks ──────────────────────────────────────────────────────────────────


def test_webhook_bad_signature_rejected(client, db_session, monkeypatch):
    monkeypatch.setenv("MEDIA_WEBHOOK_SECRET", "shh")  # pragma: allowlist secret
    r = client.post(
        "/api/media/webhooks/heygen",
        json={"external_id": "whatever"},
        headers={"X-Media-Signature": "wrong"},
    )
    assert r.status_code == 401, r.text


def test_webhook_fails_closed_without_secret_in_prod(client, db_session, monkeypatch):
    # No secret + not dev/dry-run == misconfiguration; reject rather than trust.
    monkeypatch.delenv("MEDIA_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("MEDIA_DRY_RUN", raising=False)
    monkeypatch.delenv("DEBUG_MODE", raising=False)
    r = client.post("/api/media/webhooks/heygen", json={"external_id": "x"})
    assert r.status_code == 401, r.text


def test_webhook_no_secret_completes_job(client, db_session, monkeypatch):
    _dry_run(monkeypatch)
    monkeypatch.delenv("MEDIA_WEBHOOK_SECRET", raising=False)
    user = _make_user(db_session, "media-wh@example.com", "user-mediawh")
    root = client.post(
        "/api/media/generate",
        json={"pipeline": "audio_only", "spec": {"script": "x"}, "confirm": True},
        headers=_hdr(user),
    ).json()["root_job"]

    r = client.post(
        "/api/media/webhooks/stub",
        json={"external_id": root["external_id"]},
    )
    assert r.status_code == 200, r.text
    assert r.json()["accepted"] is True

    detail = client.get(f"/api/media/jobs/{root['id']}", headers=_hdr(user)).json()
    assert detail["status"] == "done"


# ── Assemble ──────────────────────────────────────────────────────────────────


def test_assemble_dry_run_and_ownership(client, db_session, monkeypatch):
    _dry_run(monkeypatch)
    user = _make_user(db_session, "media-asm@example.com", "user-mediaasm")
    other = _make_user(db_session, "media-asm2@example.com", "user-mediaasm2")
    admin = _make_user(
        db_session, "media-asm-adm@example.com", "user-mediaasmadm", is_superuser=True
    )

    client.post(
        "/api/media/generate",
        json={"pipeline": "talking_head", "spec": {"script": "hi"}, "confirm": True},
        headers=_hdr(user),
    )
    client.post("/api/media/process-due", headers=_hdr(admin))

    # Collect a produced asset id.
    jobs = client.get("/api/media/jobs", headers=_hdr(user)).json()
    detail = client.get(f"/api/media/jobs/{jobs[0]['id']}", headers=_hdr(user)).json()
    asset_id = detail["assets"][0]["id"]

    ok = client.post("/api/media/assemble", json={"asset_ids": [asset_id]}, headers=_hdr(user))
    assert ok.status_code == 201, ok.text
    assert ok.json()["kind"] == "final"

    # Another user cannot assemble assets they don't own.
    denied = client.post("/api/media/assemble", json={"asset_ids": [asset_id]}, headers=_hdr(other))
    assert denied.status_code == 400


# ── Worker authz ──────────────────────────────────────────────────────────────


def test_process_due_requires_superuser(client, db_session):
    u = _make_user(db_session, "media-noadm@example.com", "user-medianoadm")
    r = client.post("/api/media/process-due", headers=_hdr(u))
    assert r.status_code == 403


# ── P12.5: durable media handoff to the publishing queue ──────────────────────


def test_publish_resolves_media_asset_ref(db_session, monkeypatch):
    """A `media-asset://<id>` media_url is signed FRESH at publish time (never stale),
    only for an asset the post's owner holds."""
    import pytest

    from datetime import datetime, timezone

    from backend.models.distribution import ScheduledPost
    from backend.models.media import MediaAsset, MediaJob
    from backend.services.distribution import orchestrator as dorch

    monkeypatch.setenv("MEDIA_DRY_RUN", "true")  # storage → StubStorage
    u = _make_user(db_session, "qh@example.com", "user-qh")
    db_session.add(
        MediaJob(
            id="mj", user_id=u.id, kind="tts", provider="stub", status="done", pipeline_run_id="r"
        )
    )
    db_session.add(
        MediaAsset(id="ma", user_id=u.id, job_id="mj", kind="final", url="media/u/mj/ma.mp4")
    )
    sp = ScheduledPost(
        id="sp1",
        user_id=u.id,
        platform="stub",
        content="hi",
        media_url="media-asset://ma",
        scheduled_for=datetime(2020, 1, 1, tzinfo=timezone.utc),
        status="pending",
        retry_count=0,
    )
    db_session.add(sp)
    db_session.commit()

    # Resolved to a fresh signed URL (stub storage).
    assert dorch._resolve_media_ref(db_session, sp).startswith("https://stub.local/")
    # A plain URL passes through unchanged.
    sp.media_url = "https://example.com/x.mp4"
    assert dorch._resolve_media_ref(db_session, sp) == "https://example.com/x.mp4"
    # An unowned/missing asset raises (→ the publish path marks the post failed).
    sp.media_url = "media-asset://nope"
    with pytest.raises(ValueError):
        dorch._resolve_media_ref(db_session, sp)
    # An asset that stored a full URL (a mis-migrated/legacy row) is REFUSED, not
    # trusted verbatim — every real asset stores a storage key.
    db_session.add(
        MediaAsset(
            id="ma2",
            user_id=u.id,
            job_id="mj",
            kind="final",
            url="https://evil.example/attacker.mp4",
        )
    )
    db_session.commit()
    sp.media_url = "media-asset://ma2"
    with pytest.raises(ValueError):
        dorch._resolve_media_ref(db_session, sp)


def test_schedule_validates_media_ref_up_front(client, db_session, monkeypatch):
    """A media-asset ref is validated at SCHEDULE time (fast 400), not deferred to
    a worker failure — so the UI can't report success on a bad asset id."""
    from backend.models.media import MediaAsset, MediaJob

    _dry_run(monkeypatch)
    u = _make_user(db_session, "sched@example.com", "user-sched")
    bad = client.post(
        "/api/distribution/schedule",
        json={
            "platform": "stub",
            "content": "x",
            "scheduled_for": "2020-01-01T00:00:00Z",
            "allow_past": True,
            "media_url": "media-asset://nope",
        },
        headers=_hdr(u),
    )
    assert bad.status_code == 400, bad.text

    db_session.add(
        MediaJob(
            id="mj2", user_id=u.id, kind="tts", provider="stub", status="done", pipeline_run_id="r2"
        )
    )
    db_session.add(
        MediaAsset(id="okasset", user_id=u.id, job_id="mj2", kind="final", url="media/u/mj2/ok.mp4")
    )
    db_session.commit()
    ok = client.post(
        "/api/distribution/schedule",
        json={
            "platform": "stub",
            "content": "x",
            "scheduled_for": "2020-01-01T00:00:00Z",
            "allow_past": True,
            "media_url": "media-asset://okasset",
        },
        headers=_hdr(u),
    )
    assert ok.status_code == 201, ok.text


# ── Bug #311: script length, estimate scaling, pipelines flag, retry ─────────


def test_script_over_limit_rejected_with_message(client, db_session, monkeypatch):
    _dry_run(monkeypatch)
    u = _make_user(db_session, "media-long@example.com", "user-medialong")
    r = client.post(
        "/api/media/generate",
        json={"pipeline": "audio_only", "spec": {"script": "x" * 100_000}, "confirm": False},
        headers=_hdr(u),
    )
    assert r.status_code == 400, r.text
    assert "too long" in r.json()["detail"].lower()
    assert "5,000" in r.json()["detail"]
    assert client.get("/api/media/jobs", headers=_hdr(u)).json() == []


def test_estimate_scales_with_script_length(client, db_session, monkeypatch):
    u = _make_user(db_session, "media-scale@example.com", "user-mediascale")

    def total(script: str) -> int:
        r = client.post(
            "/api/media/generate",
            json={"pipeline": "audio_only", "spec": {"script": script}, "confirm": False},
            headers=_hdr(u),
        )
        assert r.status_code == 200, r.text
        return r.json()["estimate"]["total_cost_cents"]

    assert total("word " * 400) > total("word " * 20)


def test_pipelines_reports_max_script_chars(client, db_session):
    u = _make_user(db_session, "media-max@example.com", "user-mediamax")
    body = client.get("/api/media/pipelines", headers=_hdr(u)).json()
    assert body["max_script_chars"] == 5000


def _failed_run(client, db_session, monkeypatch, email, uid):
    from backend.models.media import MediaJob

    _dry_run(monkeypatch)
    user = _make_user(db_session, email, uid)
    root = client.post(
        "/api/media/generate",
        json={"pipeline": "talking_head", "spec": {"script": "hello"}, "confirm": True},
        headers=_hdr(user),
    ).json()["root_job"]
    run_id = root["pipeline_run_id"]
    jobs = db_session.query(MediaJob).filter(MediaJob.pipeline_run_id == run_id).all()
    for j in jobs:
        j.status = "failed"
        j.error_message = "boom"
        j.retry_count = 3
    db_session.commit()
    return user, run_id


def test_retry_run_requeues_failed_stages(client, db_session, monkeypatch):
    from backend.models.media import MediaJob

    user, run_id = _failed_run(
        client, db_session, monkeypatch, "media-rt@example.com", "user-mediart"
    )
    r = client.post(f"/api/media/runs/{run_id}/retry", headers=_hdr(user))
    assert r.status_code == 200, r.text
    assert r.json()["retried"] == 2
    db_session.expire_all()
    by_idx = {
        j.stage_index: j
        for j in db_session.query(MediaJob).filter(MediaJob.pipeline_run_id == run_id).all()
    }
    # The root was resubmitted to the (stub) provider; the child waits for it.
    assert by_idx[0].status == "processing"
    assert by_idx[0].error_message is None and by_idx[0].retry_count == 0
    assert by_idx[1].status == "awaiting_dependency"
    # The worker then drives the whole run to done.
    admin = _make_user(
        db_session, "media-rt-admin@example.com", "user-mediartadm", is_superuser=True
    )
    for _ in range(3):
        client.post("/api/media/process-due", headers=_hdr(admin))
    jobs = client.get(f"/api/media/jobs?run_id={run_id}", headers=_hdr(user)).json()
    assert [j["status"] for j in jobs] == ["done", "done"]


def test_retry_run_conflicts_while_active_and_for_other_users(client, db_session, monkeypatch):
    user, run_id = _failed_run(
        client, db_session, monkeypatch, "media-rt2@example.com", "user-mediart2"
    )
    other = _make_user(db_session, "media-rt2o@example.com", "user-mediart2o")
    assert client.post(f"/api/media/runs/{run_id}/retry", headers=_hdr(other)).status_code == 404
    assert client.post(f"/api/media/runs/{run_id}/retry", headers=_hdr(user)).status_code == 200
    # Already running again: a second click must not start a second copy.
    assert client.post(f"/api/media/runs/{run_id}/retry", headers=_hdr(user)).status_code == 409


def test_retry_run_rejects_charged_image_jobs(client, db_session, monkeypatch):
    from backend.models.media import MediaJob

    user, run_id = _failed_run(
        client, db_session, monkeypatch, "media-rt3@example.com", "user-mediart3"
    )
    for j in db_session.query(MediaJob).filter(MediaJob.pipeline_run_id == run_id).all():
        j.credits_charged = 5
    db_session.commit()
    r = client.post(f"/api/media/runs/{run_id}/retry", headers=_hdr(user))
    assert r.status_code == 400, r.text


def test_retry_run_unblocks_child_of_finished_parent_in_one_step(client, db_session, monkeypatch):
    """A failed stage whose parent already finished is queued by the retry itself (the parent's
    completion hook won't fire again), carrying the parent's asset."""
    import json

    from backend.models.media import MediaJob

    _dry_run(monkeypatch)
    user = _make_user(db_session, "media-rt4@example.com", "user-mediart4")
    admin = _make_user(db_session, "media-rt4a@example.com", "user-mediart4a", is_superuser=True)
    root = client.post(
        "/api/media/generate",
        json={"pipeline": "talking_head", "spec": {"script": "hi"}, "confirm": True},
        headers=_hdr(user),
    ).json()["root_job"]
    run_id = root["pipeline_run_id"]
    client.post("/api/media/process-due", headers=_hdr(admin))  # stage 0 -> done, stage 1 queued
    child = (
        db_session.query(MediaJob)
        .filter(MediaJob.pipeline_run_id == run_id, MediaJob.stage_index == 1)
        .one()
    )
    child.status = "failed"
    child.error_message = "boom"
    db_session.commit()

    r = client.post(f"/api/media/runs/{run_id}/retry", headers=_hdr(user))
    assert r.status_code == 200, r.text
    assert r.json()["retried"] == 1
    db_session.expire_all()
    child = db_session.query(MediaJob).filter(MediaJob.id == child.id).one()
    assert child.status in ("queued", "processing")
    assert "_parent_asset_key" in json.loads(child.input_json)
