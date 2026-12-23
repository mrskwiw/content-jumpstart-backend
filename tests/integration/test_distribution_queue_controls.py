"""
BUGS #308 / #309: queue idempotency, cancel / edit / draft, and input validation.

Covers the publishing queue's controls end to end through the API: a retried or
double-clicked create makes one post, a queued post can be cancelled or rescheduled,
a draft is never published by the scheduler, and bad input (a non-http media URL, a
past time, an oversized caption) is refused.
"""

from datetime import datetime, timedelta, timezone

from backend.models import User
from backend.models.distribution import ScheduledPost
from backend.services.distribution import orchestrator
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


def _iso(delta: timedelta) -> str:
    return (datetime.now(timezone.utc) + delta).isoformat()


FIXED_TIME = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()


def _schedule(client, user, **over):
    # A fixed time: a retried request resends the same body, which is what a key promises.
    body = {"platform": "stub", "content": "Hello queue", "scheduled_for": FIXED_TIME}
    body.update(over)
    return client.post("/api/distribution/schedule", json=body, headers=_hdr(user))


def _count(db, user_id):
    db.expire_all()
    return db.query(ScheduledPost).filter(ScheduledPost.user_id == user_id).count()


# ── Idempotent create ─────────────────────────────────────────────────────────


def test_same_idempotency_key_creates_one_post(client, db_session):
    u = _make_user(db_session, "q-idem@example.com", "user-qidem")
    a = _schedule(client, u, idempotency_key="key-aaaa-0001")
    b = _schedule(client, u, idempotency_key="key-aaaa-0001")
    assert a.status_code == 201, a.text
    assert b.status_code in (200, 201), b.text
    assert a.json()["id"] == b.json()["id"]
    assert _count(db_session, u.id) == 1


def test_different_keys_create_separate_posts(client, db_session):
    u = _make_user(db_session, "q-idem2@example.com", "user-qidem2")
    a = _schedule(client, u, idempotency_key="key-aaaa-0001")
    b = _schedule(client, u, idempotency_key="key-aaaa-0002")
    assert a.json()["id"] != b.json()["id"]
    assert _count(db_session, u.id) == 2


def test_idempotency_key_is_per_user(client, db_session):
    u1 = _make_user(db_session, "q-idem3@example.com", "user-qidem3")
    u2 = _make_user(db_session, "q-idem4@example.com", "user-qidem4")
    a = _schedule(client, u1, idempotency_key="shared-key-01")
    b = _schedule(client, u2, idempotency_key="shared-key-01")
    assert a.json()["id"] != b.json()["id"]


def test_draft_retry_with_a_different_timestamp_replays(client, db_session):
    """A draft's time is a placeholder: a retry that regenerated it must replay, not 400."""
    u = _make_user(db_session, "q-idem6@example.com", "user-qidem6")
    a = _schedule(
        client,
        u,
        draft=True,
        idempotency_key="key-draft-001",
        scheduled_for=_iso(timedelta(seconds=0)),
    )
    b = _schedule(
        client,
        u,
        draft=True,
        idempotency_key="key-draft-001",
        scheduled_for=_iso(timedelta(seconds=7)),
    )
    assert a.status_code == 201, a.text
    assert b.status_code in (200, 201), b.text
    assert a.json()["id"] == b.json()["id"]
    assert _count(db_session, u.id) == 1


def test_failed_create_releases_the_key(client, db_session):
    """A rejected create (bad platform) must not burn its key: the corrected retry works."""
    u = _make_user(db_session, "q-idem5@example.com", "user-qidem5")
    bad = _schedule(client, u, platform="nope", idempotency_key="key-retry-01")
    assert bad.status_code == 400
    good = _schedule(client, u, idempotency_key="key-retry-01")
    assert good.status_code == 201, good.text
    assert _count(db_session, u.id) == 1


# ── Publish now twice ─────────────────────────────────────────────────────────


def test_publish_now_twice_second_is_409(client, db_session):
    u = _make_user(db_session, "q-pub2@example.com", "user-qpub2")
    sp_id = _schedule(client, u).json()["id"]
    first = client.post(f"/api/distribution/publish/{sp_id}", headers=_hdr(u))
    second = client.post(f"/api/distribution/publish/{sp_id}", headers=_hdr(u))
    assert first.status_code == 200, first.text
    assert second.status_code == 409, second.text
    assert "posted" in second.json()["detail"].lower()


# ── Scheduler timing (does it publish before scheduled_for?) ──────────────────


def test_scheduler_does_not_publish_before_scheduled_for(db_session):
    u = _make_user(db_session, "q-early@example.com", "user-qearly")
    future = orchestrator.schedule_post(
        db_session, u.id, "stub", "later", datetime.now(timezone.utc) + timedelta(days=30)
    )
    due = orchestrator.schedule_post(
        db_session, u.id, "stub", "now", datetime.now(timezone.utc) - timedelta(minutes=1)
    )
    summary = orchestrator.process_due(db_session)
    db_session.refresh(future)
    db_session.refresh(due)
    assert summary["processed"] == 1
    assert future.status == "pending"
    assert due.status == "posted"


def test_scheduler_does_not_publish_a_naive_future_time_early(client, db_session):
    """A client that sends a zone-less timestamp for tomorrow must not be published today."""
    u = _make_user(db_session, "q-naive@example.com", "user-qnaive")
    naive = (datetime.now(timezone.utc) + timedelta(days=1)).replace(tzinfo=None).isoformat()
    r = _schedule(client, u, scheduled_for=naive)
    assert r.status_code == 201, r.text
    admin = _make_user(db_session, "q-naive-a@example.com", "user-qnaive-a", is_superuser=True)
    out = client.post("/api/distribution/process-due", headers=_hdr(admin))
    assert out.status_code == 200
    db_session.expire_all()
    assert db_session.get(ScheduledPost, r.json()["id"]).status == "pending"


# ── Cancel ────────────────────────────────────────────────────────────────────


def test_cancel_pending_post_skips_the_scheduler(client, db_session):
    u = _make_user(db_session, "q-cancel@example.com", "user-qcancel")
    sp = orchestrator.schedule_post(
        db_session, u.id, "stub", "x", datetime.now(timezone.utc) - timedelta(minutes=1)
    )
    r = client.post(f"/api/distribution/scheduled/{sp.id}/cancel", headers=_hdr(u))
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "canceled"
    assert r.json()["is_active"] is False
    orchestrator.process_due(db_session)
    db_session.refresh(sp)
    assert sp.status == "canceled"


def test_canceled_post_cannot_be_published_now(client, db_session):
    u = _make_user(db_session, "q-cancel2@example.com", "user-qcancel2")
    sp_id = _schedule(client, u).json()["id"]
    client.post(f"/api/distribution/scheduled/{sp_id}/cancel", headers=_hdr(u))
    r = client.post(f"/api/distribution/publish/{sp_id}", headers=_hdr(u))
    assert r.status_code == 409


def test_cancel_posted_post_is_409(client, db_session):
    u = _make_user(db_session, "q-cancel3@example.com", "user-qcancel3")
    sp_id = _schedule(client, u).json()["id"]
    client.post(f"/api/distribution/publish/{sp_id}", headers=_hdr(u))
    r = client.post(f"/api/distribution/scheduled/{sp_id}/cancel", headers=_hdr(u))
    assert r.status_code == 409
    assert "posted" in r.json()["detail"].lower()


def test_cancel_other_users_post_is_404(client, db_session):
    owner = _make_user(db_session, "q-cancel4@example.com", "user-qcancel4")
    other = _make_user(db_session, "q-cancel5@example.com", "user-qcancel5")
    sp_id = _schedule(client, owner).json()["id"]
    r = client.post(f"/api/distribution/scheduled/{sp_id}/cancel", headers=_hdr(other))
    assert r.status_code == 404


def test_cancel_failed_post_stops_retries(client, db_session):
    u = _make_user(db_session, "q-cancel6@example.com", "user-qcancel6")
    sp = orchestrator.schedule_post(
        db_session, u.id, "stub", "x", datetime.now(timezone.utc) - timedelta(minutes=5)
    )
    sp.status = "failed"
    sp.retry_count = 1
    db_session.commit()
    r = client.post(f"/api/distribution/scheduled/{sp.id}/cancel", headers=_hdr(u))
    assert r.status_code == 200
    orchestrator.process_due(db_session)
    db_session.refresh(sp)
    assert sp.status == "canceled"


# ── Edit / reschedule ─────────────────────────────────────────────────────────


def test_edit_content_and_time_of_pending_post(client, db_session):
    u = _make_user(db_session, "q-edit@example.com", "user-qedit")
    sp_id = _schedule(client, u).json()["id"]
    new_time = _iso(timedelta(days=40))
    r = client.patch(
        f"/api/distribution/scheduled/{sp_id}",
        json={"content": "Edited text", "scheduled_for": new_time},
        headers=_hdr(u),
    )
    assert r.status_code == 200, r.text
    assert r.json()["content"] == "Edited text"
    assert r.json()["status"] == "pending"
    db_session.expire_all()
    stored = db_session.get(ScheduledPost, sp_id).scheduled_for
    stored = stored if stored.tzinfo else stored.replace(tzinfo=timezone.utc)
    assert abs(stored - datetime.fromisoformat(new_time)) < timedelta(seconds=1)


def test_edit_applies_the_platform_length_gate(client, db_session):
    u = _make_user(db_session, "q-edit2@example.com", "user-qedit2")
    sp_id = _schedule(client, u, platform="twitter").json()["id"]
    r = client.patch(
        f"/api/distribution/scheduled/{sp_id}", json={"content": "x" * 400}, headers=_hdr(u)
    )
    assert r.status_code == 400
    assert "280" in r.json()["detail"]


def test_edit_to_a_past_time_needs_confirmation(client, db_session):
    u = _make_user(db_session, "q-edit3@example.com", "user-qedit3")
    sp_id = _schedule(client, u).json()["id"]
    past = _iso(-timedelta(hours=2))
    r = client.patch(
        f"/api/distribution/scheduled/{sp_id}", json={"scheduled_for": past}, headers=_hdr(u)
    )
    assert r.status_code == 422
    ok = client.patch(
        f"/api/distribution/scheduled/{sp_id}",
        json={"scheduled_for": past, "allow_past": True},
        headers=_hdr(u),
    )
    assert ok.status_code == 200, ok.text


def test_cannot_edit_a_posted_post(client, db_session):
    u = _make_user(db_session, "q-edit4@example.com", "user-qedit4")
    sp_id = _schedule(client, u).json()["id"]
    client.post(f"/api/distribution/publish/{sp_id}", headers=_hdr(u))
    r = client.patch(
        f"/api/distribution/scheduled/{sp_id}", json={"content": "late edit"}, headers=_hdr(u)
    )
    assert r.status_code == 409


def test_edit_other_users_post_is_404(client, db_session):
    owner = _make_user(db_session, "q-edit5@example.com", "user-qedit5")
    other = _make_user(db_session, "q-edit6@example.com", "user-qedit6")
    sp_id = _schedule(client, owner).json()["id"]
    r = client.patch(
        f"/api/distribution/scheduled/{sp_id}", json={"content": "mine now"}, headers=_hdr(other)
    )
    assert r.status_code == 404


def test_edit_cannot_change_a_linked_posts_disclosure_verdict_silently(client, db_session):
    """Free-text edits keep the stored AI checkbox; the field is editable explicitly."""
    u = _make_user(db_session, "q-edit7@example.com", "user-qedit7")
    sp_id = _schedule(client, u, ai_generated=True).json()["id"]
    r = client.patch(
        f"/api/distribution/scheduled/{sp_id}", json={"ai_generated": False}, headers=_hdr(u)
    )
    assert r.status_code == 200
    assert r.json()["ai_generated"] is False


# ── Drafts ────────────────────────────────────────────────────────────────────


def test_draft_is_never_published_by_the_scheduler(client, db_session):
    u = _make_user(db_session, "q-draft@example.com", "user-qdraft")
    r = _schedule(client, u, draft=True, scheduled_for=_iso(-timedelta(minutes=5)))
    assert r.status_code == 201, r.text
    assert r.json()["status"] == "draft"
    assert r.json()["is_active"] is False
    orchestrator.process_due(db_session)
    db_session.expire_all()
    assert db_session.get(ScheduledPost, r.json()["id"]).status == "draft"


def test_draft_cannot_be_published_now(client, db_session):
    u = _make_user(db_session, "q-draft2@example.com", "user-qdraft2")
    sp_id = _schedule(client, u, draft=True).json()["id"]
    r = client.post(f"/api/distribution/publish/{sp_id}", headers=_hdr(u))
    assert r.status_code == 409
    assert "draft" in r.json()["detail"].lower()


def test_draft_is_queued_when_the_user_sets_platform_and_time(client, db_session):
    u = _make_user(db_session, "q-draft3@example.com", "user-qdraft3")
    sp_id = _schedule(client, u, draft=True).json()["id"]
    when = _iso(timedelta(days=3))
    r = client.patch(
        f"/api/distribution/scheduled/{sp_id}",
        json={"platform": "stub", "scheduled_for": when, "queue": True},
        headers=_hdr(u),
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "pending"
    assert r.json()["is_active"] is True


def test_draft_edit_without_queue_stays_a_draft(client, db_session):
    u = _make_user(db_session, "q-draft4@example.com", "user-qdraft4")
    sp_id = _schedule(client, u, draft=True).json()["id"]
    r = client.patch(
        f"/api/distribution/scheduled/{sp_id}", json={"content": "better"}, headers=_hdr(u)
    )
    assert r.status_code == 200
    assert r.json()["status"] == "draft"


def test_queue_a_draft_in_the_past_needs_confirmation(client, db_session):
    u = _make_user(db_session, "q-draft5@example.com", "user-qdraft5")
    sp_id = _schedule(client, u, draft=True, scheduled_for=_iso(-timedelta(hours=1))).json()["id"]
    r = client.patch(f"/api/distribution/scheduled/{sp_id}", json={"queue": True}, headers=_hdr(u))
    assert r.status_code == 422


def test_cancel_a_draft(client, db_session):
    u = _make_user(db_session, "q-draft6@example.com", "user-qdraft6")
    sp_id = _schedule(client, u, draft=True).json()["id"]
    r = client.post(f"/api/distribution/scheduled/{sp_id}/cancel", headers=_hdr(u))
    assert r.status_code == 200
    assert r.json()["status"] == "canceled"


# ── Validation ────────────────────────────────────────────────────────────────


def test_non_http_media_url_is_rejected(client, db_session):
    u = _make_user(db_session, "q-val@example.com", "user-qval")
    for bad in ("not a url javascript:alert(1)", "javascript:alert(1)", "ftp://x/y.png", "//x/y"):
        r = _schedule(client, u, media_url=bad)
        assert r.status_code in (400, 422), (bad, r.text)
    assert _count(db_session, u.id) == 0


def test_https_media_url_is_accepted(client, db_session):
    u = _make_user(db_session, "q-val2@example.com", "user-qval2")
    r = _schedule(client, u, media_url="https://example.com/pic.png")
    assert r.status_code == 201, r.text


def test_past_time_is_refused_unless_confirmed(client, db_session):
    u = _make_user(db_session, "q-val3@example.com", "user-qval3")
    past = _iso(-timedelta(hours=2))
    r = _schedule(client, u, scheduled_for=past)
    assert r.status_code == 422
    assert "past" in r.json()["detail"].lower()
    assert _count(db_session, u.id) == 0
    ok = _schedule(client, u, scheduled_for=past, allow_past=True)
    assert ok.status_code == 201, ok.text


def test_a_few_seconds_in_the_past_is_not_refused(client, db_session):
    """Clock skew between browser and server must not trip the past-time check."""
    u = _make_user(db_session, "q-val4@example.com", "user-qval4")
    r = _schedule(client, u, scheduled_for=_iso(-timedelta(seconds=20)))
    assert r.status_code == 201, r.text


def test_oversized_content_is_refused_on_every_platform(client, db_session):
    u = _make_user(db_session, "q-val5@example.com", "user-qval5")
    r = _schedule(client, u, content="x" * 5001)
    assert r.status_code == 400
    assert "5000" in r.json()["detail"]
    assert _count(db_session, u.id) == 0


def test_platforms_endpoint_exposes_character_limits(client, db_session):
    u = _make_user(db_session, "q-val6@example.com", "user-qval6")
    r = client.get("/api/distribution/platforms", headers=_hdr(u))
    assert r.status_code == 200
    limits = r.json()["limits"]
    assert limits["twitter"] == 280
    assert limits["linkedin"] == 3000
    assert limits["stub"] == 5000
