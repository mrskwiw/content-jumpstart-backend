"""MEDIA-WIZARD-01 steps 3-4: image prompts per post, then submit + charge + refund.

Claude is mocked; providers run as the dry-run stub. Covers ownership/IDOR,
charge-then-create atomicity (insufficient credits leaves nothing behind), and
the refund sweep: exactly once, on cancel and on terminal failure, never on a
failure that can still retry.
"""

import json
from datetime import datetime, timedelta, timezone

import pytest

from backend.models import Client, Project, User
from backend.models.credit import CreditTransaction
from backend.models.media import MediaJob
from backend.models.post import Post
from backend.services import credit_lots, credit_service
from backend.services.media import orchestrator, visuals
from backend.utils.auth import create_access_token, get_password_hash

PW = "Zx9!qWmp7Kt#"  # pragma: allowlist secret


def _user(db, uid, superuser=False, credits=0):
    u = User(
        id=uid,
        email=f"{uid}@example.com",
        hashed_password=get_password_hash(PW),
        full_name="Op",
        is_active=True,
        is_superuser=superuser,
    )
    db.add(u)
    db.commit()
    if credits:
        credit_lots.grant(db, uid, credits, source="test")
        db.commit()
    return u


def _hdr(user):
    return {"Authorization": f"Bearer {create_access_token(data={'sub': user.id})}"}


def _posts(db, owner_id, tag, n=2, platform="linkedin"):
    db.add(Client(id=f"cl-{tag}", user_id=owner_id, name="Acme"))
    db.add(
        Project(
            id=f"pr-{tag}",
            user_id=owner_id,
            client_id=f"cl-{tag}",
            name="P",
            templates=["1"],
            template_quantities={"1": n},
            num_posts=n,
            status="active",
        )
    )
    posts = []
    for i in range(n):
        p = Post(
            id=f"po-{tag}-{i}",
            project_id=f"pr-{tag}",
            run_id="run-x",
            content=f"Post {i} about lighthouses and teamwork.",
            target_platform=platform,
        )
        db.add(p)
        posts.append(p)
    db.commit()
    return posts


class _FakeClaude:
    def __init__(self, text=None):
        self.calls = []
        self.text = text

    def create_message(self, messages, **kwargs):
        self.calls.append((messages, kwargs))
        if self.text is not None:
            return self.text
        ids = json.loads(messages[0]["content"].split("POSTS_JSON:", 1)[1])
        return json.dumps(
            {
                "prompts": [
                    {"post_id": p["post_id"], "prompt": f"photo for {p['post_id']}"} for p in ids
                ]
            }
        )


@pytest.fixture
def dry(monkeypatch):
    monkeypatch.setenv("MEDIA_DRY_RUN", "true")
    return monkeypatch


@pytest.fixture
def claude(monkeypatch):
    fake = _FakeClaude()
    monkeypatch.setattr(visuals, "_prompt_client", lambda: fake)
    return fake


def _balance(db, uid):
    return credit_service.live_balance(db, uid)


# ── Step 3: prompts ───────────────────────────────────────────────────────────


def test_prompts_one_per_post_with_platform_size(client, db_session, dry, claude):
    u = _user(db_session, "v-p1")
    posts = _posts(db_session, u.id, "p1", platform="twitter")
    r = client.post(
        "/api/media/visuals/prompts",
        json={"post_ids": [p.id for p in posts]},
        headers=_hdr(u),
    )
    assert r.status_code == 200, r.text
    items = r.json()["prompts"]
    assert [i["post_id"] for i in items] == [p.id for p in posts]
    assert items[0]["prompt"] == f"photo for {posts[0].id}"
    assert (items[0]["width"], items[0]["height"]) == visuals.SIZE_BY_PLATFORM["twitter"]
    assert len(claude.calls) == 1
    # The system prompt forbids text and logos in the image.
    assert "no text" in claude.calls[0][1]["system"].lower()


def test_prompts_spend_no_credits(client, db_session, dry, claude):
    u = _user(db_session, "v-p2", credits=50)
    posts = _posts(db_session, u.id, "p2")
    client.post("/api/media/visuals/prompts", json={"post_ids": [posts[0].id]}, headers=_hdr(u))
    assert _balance(db_session, u.id) == 50


def test_prompts_for_someone_elses_post_is_404(client, db_session, dry, claude):
    owner = _user(db_session, "v-own")
    other = _user(db_session, "v-oth")
    theirs = _posts(db_session, owner.id, "p3", n=1)
    r = client.post(
        "/api/media/visuals/prompts", json={"post_ids": [theirs[0].id]}, headers=_hdr(other)
    )
    assert r.status_code == 404
    assert claude.calls == []


def test_prompts_refused_when_images_unavailable(client, db_session, monkeypatch, claude):
    monkeypatch.delenv("MEDIA_DRY_RUN", raising=False)
    monkeypatch.delenv("BFL_API_KEY", raising=False)
    u = _user(db_session, "v-p4")
    posts = _posts(db_session, u.id, "p4", n=1)
    r = client.post("/api/media/visuals/prompts", json={"post_ids": [posts[0].id]}, headers=_hdr(u))
    assert r.status_code == 400
    assert claude.calls == []


def test_prompts_batch_limit(client, db_session, dry, claude):
    u = _user(db_session, "v-p5")
    ids = [f"x{i}" for i in range(visuals.MAX_BATCH + 1)]
    r = client.post("/api/media/visuals/prompts", json={"post_ids": ids}, headers=_hdr(u))
    assert r.status_code == 422


def test_prompts_bad_model_output_is_502(client, db_session, dry, monkeypatch):
    monkeypatch.setattr(visuals, "_prompt_client", lambda: _FakeClaude(text="not json"))
    u = _user(db_session, "v-p6")
    posts = _posts(db_session, u.id, "p6", n=1)
    r = client.post("/api/media/visuals/prompts", json={"post_ids": [posts[0].id]}, headers=_hdr(u))
    assert r.status_code == 502


# ── Step 4: estimate, submit, charge ──────────────────────────────────────────


def _items(posts):
    return [{"post_id": p.id, "prompt": f"a lighthouse {p.id}"} for p in posts]


def test_estimate_creates_nothing_and_charges_nothing(client, db_session, dry):
    u = _user(db_session, "v-e1", credits=100)
    posts = _posts(db_session, u.id, "e1", n=3)
    r = client.post(
        "/api/media/visuals", json={"items": _items(posts), "confirm": False}, headers=_hdr(u)
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["images"] == 3 and body["credits"] == 30
    assert "cost_cents" in body
    assert db_session.query(MediaJob).filter_by(user_id=u.id).count() == 0
    assert _balance(db_session, u.id) == 100


def test_submit_charges_and_creates_tagged_jobs(client, db_session, dry):
    u = _user(db_session, "v-s1", credits=100)
    posts = _posts(db_session, u.id, "s1", n=2)
    r = client.post(
        "/api/media/visuals", json={"items": _items(posts), "confirm": True}, headers=_hdr(u)
    )
    assert r.status_code == 200, r.text
    assert r.json()["credits"] == 20
    assert _balance(db_session, u.id) == 80
    jobs = db_session.query(MediaJob).filter_by(user_id=u.id).all()
    assert {j.post_id for j in jobs} == {p.id for p in posts}
    for j in jobs:
        assert j.kind == "gen_image" and j.credits_charged == 10
        assert j.client_id == "cl-s1" and j.project_id == "pr-s1"
        assert json.loads(j.input_json)["prompt"].startswith("a lighthouse")
    tx = db_session.query(CreditTransaction).filter_by(user_id=u.id, reference_type="media_visuals")
    assert sum(t.amount for t in tx) == -20


def test_insufficient_credits_leaves_nothing_behind(client, db_session, dry):
    u = _user(db_session, "v-s2", credits=15)
    posts = _posts(db_session, u.id, "s2", n=2)
    r = client.post(
        "/api/media/visuals", json={"items": _items(posts), "confirm": True}, headers=_hdr(u)
    )
    assert r.status_code == 402
    db_session.expire_all()
    assert db_session.query(MediaJob).filter_by(user_id=u.id).count() == 0
    assert _balance(db_session, u.id) == 15


def test_submit_for_someone_elses_post_is_404_and_free(client, db_session, dry):
    owner = _user(db_session, "v-s3o")
    other = _user(db_session, "v-s3x", credits=100)
    theirs = _posts(db_session, owner.id, "s3", n=1)
    mine = _posts(db_session, other.id, "s3b", n=1)
    r = client.post(
        "/api/media/visuals",
        json={"items": _items(mine + theirs), "confirm": True},
        headers=_hdr(other),
    )
    assert r.status_code == 404
    assert db_session.query(MediaJob).filter_by(user_id=other.id).count() == 0
    assert _balance(db_session, other.id) == 100


def test_submit_refused_when_images_unavailable(client, db_session, monkeypatch):
    monkeypatch.delenv("MEDIA_DRY_RUN", raising=False)
    monkeypatch.delenv("BFL_API_KEY", raising=False)
    u = _user(db_session, "v-s4", credits=100)
    posts = _posts(db_session, u.id, "s4", n=1)
    r = client.post(
        "/api/media/visuals", json={"items": _items(posts), "confirm": True}, headers=_hdr(u)
    )
    assert r.status_code == 400
    assert _balance(db_session, u.id) == 100


def test_budget_cap_rejects_before_charging(client, db_session, dry):
    dry.setenv("MEDIA_MAX_MONTHLY_COST_CENTS", "1")
    u = _user(db_session, "v-s5", credits=100)
    posts = _posts(db_session, u.id, "s5", n=2)
    r = client.post(
        "/api/media/visuals", json={"items": _items(posts), "confirm": True}, headers=_hdr(u)
    )
    assert r.status_code == 402
    assert _balance(db_session, u.id) == 100
    assert db_session.query(MediaJob).filter_by(user_id=u.id).count() == 0


def test_empty_prompt_is_422(client, db_session, dry):
    u = _user(db_session, "v-s6", credits=100)
    posts = _posts(db_session, u.id, "s6", n=1)
    r = client.post(
        "/api/media/visuals",
        json={"items": [{"post_id": posts[0].id, "prompt": "  "}], "confirm": True},
        headers=_hdr(u),
    )
    assert r.status_code == 422


# ── Step 4: refund sweep ──────────────────────────────────────────────────────


def _submitted(db, uid, tag, credits=100, n=1):
    u = _user(db, uid, credits=credits)
    posts = _posts(db, u.id, tag, n=n)
    visuals.submit_visuals(db, u, [visuals.VisualItem(post_id=p.id, prompt="x") for p in posts])
    jobs = db.query(MediaJob).filter_by(user_id=u.id).all()
    return u, jobs


def test_terminal_failure_refunds_exactly_once(db_session, dry):
    u, (job,) = _submitted(db_session, "v-r1", "r1")
    assert _balance(db_session, u.id) == 90
    job.status = "failed"
    job.retry_count = orchestrator.MAX_RETRIES
    db_session.commit()
    assert visuals.refund_failed_visuals(db_session) == 1
    assert visuals.refund_failed_visuals(db_session) == 0
    assert _balance(db_session, u.id) == 100
    db_session.refresh(job)
    assert job.credits_charged == 0


def test_retryable_failure_is_not_refunded(db_session, dry):
    u, (job,) = _submitted(db_session, "v-r2", "r2")
    job.status = "failed"
    job.retry_count = 1
    db_session.commit()
    assert visuals.refund_failed_visuals(db_session) == 0
    assert _balance(db_session, u.id) == 90


def test_failure_past_retry_horizon_is_refunded(db_session, dry):
    u, (job,) = _submitted(db_session, "v-r3", "r3")
    job.status = "failed"
    job.retry_count = 1
    job.created_at = orchestrator._now() - orchestrator.RETRY_HORIZON - timedelta(minutes=1)
    db_session.commit()
    assert visuals.refund_failed_visuals(db_session) == 1
    assert _balance(db_session, u.id) == 100


def test_cancel_refunds(client, db_session, dry):
    u, (job,) = _submitted(db_session, "v-r4", "r4")
    r = client.post(f"/api/media/jobs/{job.id}/cancel", headers=_hdr(u))
    assert r.status_code == 200, r.text
    db_session.expire_all()
    assert _balance(db_session, u.id) == 100


def test_done_job_keeps_its_charge(db_session, dry):
    u, (job,) = _submitted(db_session, "v-r5", "r5")
    orchestrator.process_due(db_session)
    db_session.refresh(job)
    assert job.status == "done"
    assert visuals.refund_failed_visuals(db_session) == 0
    assert _balance(db_session, u.id) == 90


def test_process_due_runs_the_refund_sweep(db_session, dry):
    u, (job,) = _submitted(db_session, "v-r6", "r6")
    job.status = "failed"
    job.retry_count = orchestrator.MAX_RETRIES
    db_session.commit()
    orchestrator.process_due(db_session)
    assert _balance(db_session, u.id) == 100


def test_provider_exception_at_submit_fails_and_refunds(db_session, dry, monkeypatch):
    def boom(db, job):
        raise RuntimeError("provider exploded")

    monkeypatch.setattr(orchestrator, "_submit_job", boom)
    u, (job,) = _submitted(db_session, "v-r7", "r7")
    db_session.refresh(job)
    assert job.status == "failed"
    assert _balance(db_session, u.id) == 100


def test_two_sweeps_holding_the_same_job_refund_once(db_session, dry):
    # Both workers read the job as refundable before either acts (stale snapshot).
    u, (job,) = _submitted(db_session, "v-r8", "r8")
    job.status = "failed"
    job.retry_count = orchestrator.MAX_RETRIES
    db_session.commit()
    snapshot = (job.id, job.user_id, job.credits_charged)
    assert visuals._refund_one(db_session, *snapshot) is True
    assert visuals._refund_one(db_session, *snapshot) is False
    assert _balance(db_session, u.id) == 100


# ── Step 5: choose a visual, progress, scheduling ─────────────────────────────


def _done_image(db, uid, tag, credits=100):
    u, (job,) = _submitted(db, uid, tag, credits=credits)
    orchestrator.process_due(db)
    db.refresh(job)
    assert job.status == "done" and job.output_asset_id
    return u, job


def test_set_and_clear_visual(client, db_session, dry):
    u, job = _done_image(db_session, "v-c1", "c1")
    r = client.put(
        f"/api/posts/{job.post_id}/visual",
        json={"media_asset_id": job.output_asset_id},
        headers=_hdr(u),
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["media_asset_id"] == job.output_asset_id
    assert body["visual_url"]
    got = client.get(f"/api/posts/{job.post_id}", headers=_hdr(u)).json()
    assert got["media_asset_id"] == job.output_asset_id
    r = client.put(
        f"/api/posts/{job.post_id}/visual", json={"media_asset_id": None}, headers=_hdr(u)
    )
    assert r.status_code == 200 and r.json()["media_asset_id"] is None


def test_cannot_set_someone_elses_asset(client, db_session, dry):
    _, job = _done_image(db_session, "v-c2a", "c2a")
    other = _user(db_session, "v-c2b")
    mine = _posts(db_session, other.id, "c2b", n=1)[0]
    r = client.put(
        f"/api/posts/{mine.id}/visual",
        json={"media_asset_id": job.output_asset_id},
        headers=_hdr(other),
    )
    assert r.status_code == 404


def test_cannot_set_visual_on_someone_elses_post(client, db_session, dry):
    u, job = _done_image(db_session, "v-c3a", "c3a")
    other = _user(db_session, "v-c3b")
    r = client.put(
        f"/api/posts/{job.post_id}/visual",
        json={"media_asset_id": job.output_asset_id},
        headers=_hdr(other),
    )
    assert r.status_code in (403, 404)


def test_asset_from_another_project_is_400(client, db_session, dry):
    u, job = _done_image(db_session, "v-c4", "c4")
    elsewhere = _posts(db_session, u.id, "c4b", n=1)[0]
    r = client.put(
        f"/api/posts/{elsewhere.id}/visual",
        json={"media_asset_id": job.output_asset_id},
        headers=_hdr(u),
    )
    assert r.status_code == 400


def test_non_image_asset_is_400(client, db_session, dry):
    from backend.models.media import MediaAsset

    u, job = _done_image(db_session, "v-c5", "c5")
    asset = db_session.get(MediaAsset, job.output_asset_id)
    asset.mime = "video/mp4"
    db_session.commit()
    r = client.put(
        f"/api/posts/{job.post_id}/visual",
        json={"media_asset_id": job.output_asset_id},
        headers=_hdr(u),
    )
    assert r.status_code == 400


def test_progress_lists_jobs_and_thumbnails(client, db_session, dry):
    u, job = _done_image(db_session, "v-g1", "g1")
    r = client.get(f"/api/media/visuals?post_ids={job.post_id}", headers=_hdr(u))
    assert r.status_code == 200, r.text
    (entry,) = r.json()["posts"]
    assert entry["post_id"] == job.post_id
    assert entry["jobs"][0]["status"] == "done"
    assert entry["jobs"][0]["thumbnail_url"]


def test_progress_for_someone_elses_post_is_404(client, db_session, dry):
    _, job = _done_image(db_session, "v-g2a", "g2a")
    other = _user(db_session, "v-g2b")
    r = client.get(f"/api/media/visuals?post_ids={job.post_id}", headers=_hdr(other))
    assert r.status_code == 404


def _schedule(db, uid, post, media_url=None):
    from datetime import datetime, timezone

    from backend.services.distribution import orchestrator as dist

    return dist.schedule_post(
        db,
        uid,
        "stub",
        "hello",
        datetime.now(timezone.utc) + timedelta(days=1),
        post_id=post.id,
        media_url=media_url,
    )


def test_scheduling_uses_the_posts_visual(db_session, dry):
    u, job = _done_image(db_session, "v-d1", "d1")
    post = db_session.get(Post, job.post_id)
    post.media_asset_id = job.output_asset_id
    db_session.commit()
    sp = _schedule(db_session, u.id, post)
    assert sp.media_url == f"media-asset://{job.output_asset_id}"


def test_explicit_media_url_wins(db_session, dry):
    u, job = _done_image(db_session, "v-d2", "d2")
    post = db_session.get(Post, job.post_id)
    post.media_asset_id = job.output_asset_id
    db_session.commit()
    sp = _schedule(db_session, u.id, post, media_url="https://example.com/x.png")
    assert sp.media_url == "https://example.com/x.png"


def test_teammates_visual_is_not_attached_by_default(db_session, dry):
    # The publisher signs only assets the scheduler owns; attaching someone else's
    # would fail at publish time, so the default skips it.
    u, job = _done_image(db_session, "v-d3", "d3")
    post = db_session.get(Post, job.post_id)
    post.media_asset_id = job.output_asset_id
    db_session.commit()
    boss = _user(db_session, "v-d3-admin", superuser=True)
    sp = _schedule(db_session, boss.id, post)
    assert sp.media_url is None


def test_teammates_visual_not_attached_warns_at_schedule_time(db_session, dry):
    """BUGS #291: the post is scheduled text-only, and the caller is told so."""
    u, job = _done_image(db_session, "v-d3w", "d3w")
    post = db_session.get(Post, job.post_id)
    post.media_asset_id = job.output_asset_id
    db_session.commit()
    boss = _user(db_session, "v-d3w-admin", superuser=True)
    sp = _schedule(db_session, boss.id, post)
    assert sp.media_url is None
    assert len(sp.schedule_warnings) == 1
    assert "teammate" in sp.schedule_warnings[0]
    assert "without" in sp.schedule_warnings[0]


def test_owned_visual_gives_no_schedule_warning(db_session, dry):
    u, job = _done_image(db_session, "v-d3o", "d3o")
    post = db_session.get(Post, job.post_id)
    post.media_asset_id = job.output_asset_id
    db_session.commit()
    assert _schedule(db_session, u.id, post).schedule_warnings == []


def test_post_without_a_visual_gives_no_schedule_warning(db_session, dry):
    u, job = _done_image(db_session, "v-d3n", "d3n")
    post = db_session.get(Post, job.post_id)
    post.media_asset_id = None
    db_session.commit()
    assert _schedule(db_session, u.id, post).schedule_warnings == []


def test_explicit_media_url_gives_no_schedule_warning(db_session, dry):
    u, job = _done_image(db_session, "v-d3e", "d3e")
    post = db_session.get(Post, job.post_id)
    post.media_asset_id = job.output_asset_id
    db_session.commit()
    boss = _user(db_session, "v-d3e-admin", superuser=True)
    sp = _schedule(db_session, boss.id, post, media_url="https://example.com/x.png")
    assert sp.schedule_warnings == []


def test_schedule_endpoint_returns_the_warning(client, db_session, dry):
    u, job = _done_image(db_session, "v-d3r", "d3r")
    post = db_session.get(Post, job.post_id)
    post.media_asset_id = job.output_asset_id
    db_session.commit()
    boss = _user(db_session, "v-d3r-admin", superuser=True)
    r = client.post(
        "/api/distribution/schedule",
        headers=_hdr(boss),
        json={
            "platform": "stub",
            "content": "hello",
            "scheduled_for": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
            "post_id": post.id,
        },
    )
    assert r.status_code == 201, r.text
    assert r.json()["has_media"] is False
    assert any("teammate" in w for w in r.json()["warnings"])
    # The warning belongs to the scheduling response only, not the later queue listing.
    q = client.get("/api/distribution/queue", headers=_hdr(boss))
    assert q.json()[0]["warnings"] == []


# ── Codex review of acc5a63 ───────────────────────────────────────────────────


def test_a_queued_job_is_submitted_to_the_provider_once(db_session, dry, monkeypatch):
    # The worker (process_due) races the request handler for freshly committed
    # jobs. Whoever claims first submits; the other must not call the provider.
    from backend.services.media import providers

    starts = []
    real_start = providers.StubProvider.start

    def counting_start(self, spec):
        starts.append(spec.get("prompt"))
        return real_start(self, spec)

    monkeypatch.setattr(providers.StubProvider, "start", counting_start)
    real_submit = orchestrator._submit_job
    raced = []

    def racing_submit(db, job):
        if not raced:
            raced.append(True)
            orchestrator.process_due(db)  # the worker gets there first
        return real_submit(db, job)

    monkeypatch.setattr(orchestrator, "_submit_job", racing_submit)
    u, jobs = _submitted(db_session, "v-k1", "k1", n=2)
    assert len(starts) == 2, starts


def test_stale_submitting_claim_fails_closed_and_refunds(db_session, dry, monkeypatch):
    # The provider may have accepted the request before the submitter died, so a
    # stale claim is never resubmitted (that could pay twice): it fails and the
    # credits come back (Codex review of 8bcd2e5).
    from backend.services.media import providers

    u, (job,) = _submitted(db_session, "v-k2", "k2")
    job.status = "submitting"
    job.updated_at = orchestrator._now() - orchestrator.SUBMIT_CLAIM_TIMEOUT - timedelta(minutes=1)
    db_session.commit()
    starts = []
    monkeypatch.setattr(
        providers.StubProvider, "start", lambda self, spec: starts.append(1) or None
    )
    orchestrator.process_due(db_session)
    db_session.refresh(job)
    assert job.status == "failed"
    assert starts == []
    assert _balance(db_session, u.id) == 100


def test_cancel_during_submit_is_not_overwritten(db_session, dry, monkeypatch):
    from sqlalchemy import update

    from backend.services.media import providers

    real_start = providers.StubProvider.start

    def start_then_cancelled(self, spec):
        # The user cancels while the provider call is in flight.
        db_session.execute(
            update(MediaJob).where(MediaJob.status == "submitting").values(status="canceled")
        )
        db_session.commit()
        return real_start(self, spec)

    monkeypatch.setattr(providers.StubProvider, "start", start_then_cancelled)
    u, (job,) = _submitted(db_session, "v-k6", "k6")
    db_session.expire_all()
    job = db_session.get(MediaJob, job.id)
    assert job.status == "canceled"
    orchestrator.process_due(db_session)
    db_session.refresh(job)
    assert job.status == "canceled"
    assert _balance(db_session, u.id) == 100


def test_submit_takes_a_write_lock_on_the_user_row_first(db_session, dry):
    # FOR UPDATE is a no-op on SQLite; a real UPDATE of the user row serializes
    # this user's confirms on SQLite and Postgres alike (Codex review of 8bcd2e5).
    from sqlalchemy import event

    u = _user(db_session, "v-k7", credits=100)
    posts = _posts(db_session, u.id, "k7", n=1)
    seen = []
    engine = db_session.get_bind()

    def capture(conn, cursor, statement, params, context, executemany):
        seen.append(statement.strip().split()[0:3])

    event.listen(engine, "before_cursor_execute", capture)
    try:
        visuals.submit_visuals(db_session, u, [visuals.VisualItem(post_id=posts[0].id, prompt="x")])
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    first_update = next(i for i, s in enumerate(seen) if s[:2] == ["UPDATE", "users"])
    first_job = next(i for i, s in enumerate(seen) if s[:3] == ["INSERT", "INTO", "media_jobs"])
    assert first_update < first_job


def test_pending_images_count_against_the_monthly_budget(client, db_session, dry):
    per_image = visuals._image_cost_cents()
    dry.setenv("MEDIA_MAX_MONTHLY_COST_CENTS", str(per_image * 2))
    u = _user(db_session, "v-k3", credits=100)
    posts = _posts(db_session, u.id, "k3", n=3)
    first = client.post(
        "/api/media/visuals", json={"items": _items(posts[:2]), "confirm": True}, headers=_hdr(u)
    )
    assert first.status_code == 200, first.text
    # The first two are still rendering (cost not yet recorded) but are reserved.
    second = client.post(
        "/api/media/visuals", json={"items": _items(posts[2:]), "confirm": True}, headers=_hdr(u)
    )
    assert second.status_code == 402, second.text
    assert _balance(db_session, u.id) == 80


def test_retried_confirm_with_same_key_charges_once(client, db_session, dry):
    u = _user(db_session, "v-k4", credits=100)
    posts = _posts(db_session, u.id, "k4", n=2)
    body = {"items": _items(posts), "confirm": True, "idempotency_key": "retry-key-0001"}
    a = client.post("/api/media/visuals", json=body, headers=_hdr(u))
    b = client.post("/api/media/visuals", json=body, headers=_hdr(u))
    assert a.status_code == 200 and b.status_code == 200, (a.text, b.text)
    assert sorted(a.json()["job_ids"]) == sorted(b.json()["job_ids"])
    assert _balance(db_session, u.id) == 80
    assert db_session.query(MediaJob).filter_by(user_id=u.id).count() == 2


def test_same_key_from_another_user_is_independent(client, db_session, dry):
    a_user = _user(db_session, "v-k5a", credits=100)
    b_user = _user(db_session, "v-k5b", credits=100)
    pa = _posts(db_session, a_user.id, "k5a", n=1)
    pb = _posts(db_session, b_user.id, "k5b", n=1)
    key = "shared-key-0001"
    ra = client.post(
        "/api/media/visuals",
        json={"items": _items(pa), "confirm": True, "idempotency_key": key},
        headers=_hdr(a_user),
    )
    rb = client.post(
        "/api/media/visuals",
        json={"items": _items(pb), "confirm": True, "idempotency_key": key},
        headers=_hdr(b_user),
    )
    assert ra.status_code == 200 and rb.status_code == 200
    assert set(ra.json()["job_ids"]).isdisjoint(rb.json()["job_ids"])
    # Credits are one shared pool (Bug #316): each charge was 10, drawn from the pool.
    from backend.services import credit_service

    assert credit_service.pool_balance(db_session) == 180


# ── Codex review of 6862f89 ───────────────────────────────────────────────────


def test_job_is_not_processing_before_its_provider_handle_is_saved(db_session, dry, monkeypatch):
    # A worker must never see "processing" without the external id to poll with.
    from sqlalchemy import text

    seen = []
    real_apply = orchestrator._apply_result

    def spy(db, job, result):
        seen.append(
            db.execute(
                text("SELECT status, external_id FROM media_jobs WHERE id = :i"), {"i": job.id}
            ).one()
        )
        return real_apply(db, job, result)

    monkeypatch.setattr(orchestrator, "_apply_result", spy)
    _submitted(db_session, "v-m1", "m1")
    assert seen and seen[0][0] == "submitting"


def test_claim_check_and_result_commit_together(db_session, dry):
    # The ownership re-check and the result must land in ONE transaction, so a
    # cancel can't slip in between (the re-check holds the row's write lock).
    from sqlalchemy import event

    u = _user(db_session, "v-m2", credits=100)
    posts = _posts(db_session, u.id, "m2", n=1)
    log = []
    engine = db_session.get_bind()

    def on_sql(conn, cursor, statement, params, context, executemany):
        log.append(("sql", " ".join(statement.split())[:120]))

    def on_commit(conn):
        log.append(("commit", ""))

    event.listen(engine, "before_cursor_execute", on_sql)
    event.listen(engine, "commit", on_commit)
    try:
        visuals.submit_visuals(db_session, u, [visuals.VisualItem(post_id=posts[0].id, prompt="x")])
    finally:
        event.remove(engine, "before_cursor_execute", on_sql)
        event.remove(engine, "commit", on_commit)
    # The result write is the first statement carrying the provider's external id;
    # the re-check is the last guarded status UPDATE before it.
    result_write = next(
        i for i, (kind, s) in enumerate(log) if kind == "sql" and "external_id=" in s
    )
    recheck = max(
        i
        for i, (kind, s) in enumerate(log[:result_write])
        if kind == "sql" and s.startswith("UPDATE media_jobs SET status=?") and "status = ?" in s
    )
    assert not any(kind == "commit" for kind, _ in log[recheck:result_write])


# ── Codex review of a47987f ───────────────────────────────────────────────────


def test_stale_cancel_does_not_overwrite_a_finished_job(db_session, dry):
    # The cancel read the job while it was rendering; the submitter finished it
    # before the cancel's write landed. The cancel must not turn "done" into
    # "canceled" (and so must not refund a delivered image).
    from sqlalchemy import update

    u, (job,) = _submitted(db_session, "v-n1", "n1")
    assert job.status == "processing"  # what the cancel saw
    db_session.execute(
        update(MediaJob)
        .where(MediaJob.id == job.id)
        .values(status="done")
        .execution_options(synchronize_session=False)
    )
    db_session.commit()
    # The app's sessions keep stale objects (expire_on_commit=False): forge that.
    from sqlalchemy.orm.attributes import set_committed_value

    set_committed_value(job, "status", "processing")
    orchestrator.cancel_job(db_session, job)
    db_session.expire_all()
    assert db_session.get(MediaJob, job.id).status == "done"
    assert _balance(db_session, u.id) == 90


def test_stale_cancel_run_does_not_overwrite_a_finished_job(db_session, dry):
    from sqlalchemy import update

    u, (job,) = _submitted(db_session, "v-n2", "n2")
    db_session.execute(
        update(MediaJob)
        .where(MediaJob.id == job.id)
        .values(status="done")
        .execution_options(synchronize_session=False)
    )
    db_session.commit()
    from sqlalchemy.orm.attributes import set_committed_value

    set_committed_value(job, "status", "processing")
    assert orchestrator.cancel_run(db_session, job.pipeline_run_id, u.id) == 0
    db_session.expire_all()
    assert db_session.get(MediaJob, job.id).status == "done"


# ── Whole-branch review: credits can't be bypassed ────────────────────────────


def test_generate_endpoint_cannot_make_uncharged_images(client, db_session, dry):
    # Images cost 10 credits each and are charged only by /visuals. The older
    # /generate path charges nothing, so it must not create image jobs.
    u = _user(db_session, "v-w1", credits=100)
    r = client.post(
        "/api/media/generate",
        json={"kind": "gen_image", "spec": {"prompt": "a lighthouse"}, "confirm": True},
        headers=_hdr(u),
    )
    assert r.status_code == 400
    assert "Add visual" in r.json()["detail"]
    assert db_session.query(MediaJob).filter_by(user_id=u.id).count() == 0


def test_reused_key_with_a_different_request_is_409(client, db_session, dry):
    # Codex review of d41b44a: a replay must be the same request, or the new
    # prompt would be silently ignored while the UI reports success.
    u = _user(db_session, "v-w2", credits=100)
    posts = _posts(db_session, u.id, "w2", n=1)
    key = "replay-key-0002"
    first = client.post(
        "/api/media/visuals",
        json={"items": _items(posts), "confirm": True, "idempotency_key": key},
        headers=_hdr(u),
    )
    assert first.status_code == 200, first.text
    changed = [{"post_id": posts[0].id, "prompt": "a completely different prompt"}]
    second = client.post(
        "/api/media/visuals",
        json={"items": changed, "confirm": True, "idempotency_key": key},
        headers=_hdr(u),
    )
    assert second.status_code == 409, second.text
    assert _balance(db_session, u.id) == 90
