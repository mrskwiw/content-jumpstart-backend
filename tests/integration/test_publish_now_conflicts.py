"""BUGS #290: publish-now refuses, with 409, a post it must not publish.

Already posted, already being published (``posting``), a lost claim (another worker took
the post between the router's read and our claim), or a non-publishable status all used
to return 200 with the current row. ``process_due`` also counted a lost claim as a failure.
"""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from backend.models import User
from backend.models.distribution import ScheduledPost
from backend.services.distribution import orchestrator
from backend.services.distribution.publishers import PublishResult
from backend.utils.auth import create_access_token, get_password_hash

PW = "Zx9!qWmp7Kt#"  # pragma: allowlist secret


class _CountingPublisher:
    def __init__(self):
        self.calls = 0

    def publish(self, *a, **k):
        self.calls += 1
        return PublishResult(success=True, platform_post_id="p1", platform_url="https://x/1")


@pytest.fixture
def fake(monkeypatch):
    pub = _CountingPublisher()
    monkeypatch.setattr(orchestrator, "get_publisher", lambda *a, **k: pub)
    return pub


def _user(db, uid="u-pn"):
    u = User(
        id=uid,
        email=f"{uid}@example.com",
        hashed_password=get_password_hash(PW),
        full_name="Op",
        is_active=True,
    )
    db.add(u)
    db.commit()
    return u


def _hdr(user):
    return {"Authorization": f"Bearer {create_access_token(data={'sub': user.id})}"}


def _sp(db, sp_id, user_id="u-pn", *, status="pending", claimed_at=None, platform="stub"):
    sp = ScheduledPost(
        id=sp_id,
        user_id=user_id,
        platform=platform,
        content="hello",
        scheduled_for=datetime.now(timezone.utc) - timedelta(minutes=5),
        status=status,
        retry_count=0,
        claimed_at=claimed_at,
    )
    db.add(sp)
    db.commit()
    return sp


def _status(db, sp_id):
    return db.execute(
        text("SELECT status FROM scheduled_posts WHERE id = :i"), {"i": sp_id}
    ).scalar()


def _steal_claims(monkeypatch, db):
    """Another worker claims the post just before we try to (the lost-claim race)."""
    real_claim = orchestrator._claim

    def claim(session, sp, **kw):
        db.execute(
            text("UPDATE scheduled_posts SET status = 'posting' WHERE id = :i"), {"i": sp.id}
        )
        db.commit()
        return real_claim(session, sp, **kw)

    monkeypatch.setattr(orchestrator, "_claim", claim)


# ── the endpoint ──────────────────────────────────────────────────────────────


def test_publish_now_on_a_post_being_published_is_409(client, db_session, fake):
    u = _user(db_session)
    _sp(db_session, "sp-pn-busy", status="posting", claimed_at=datetime.now(timezone.utc))

    r = client.post("/api/distribution/publish/sp-pn-busy", headers=_hdr(u))

    assert r.status_code == 409, r.text
    assert r.json()["detail"] == "Already publishing"
    assert fake.calls == 0
    assert _status(db_session, "sp-pn-busy") == "posting"


def test_publish_now_on_a_posted_post_is_409(client, db_session, fake):
    u = _user(db_session)
    _sp(db_session, "sp-pn-done", status="posted")

    r = client.post("/api/distribution/publish/sp-pn-done", headers=_hdr(u))

    assert r.status_code == 409
    assert r.json()["detail"] == "Already posted"
    assert fake.calls == 0


def test_publish_now_on_a_canceled_post_is_409(client, db_session, fake):
    u = _user(db_session)
    _sp(db_session, "sp-pn-cxl", status="canceled")

    r = client.post("/api/distribution/publish/sp-pn-cxl", headers=_hdr(u))

    assert r.status_code == 409
    assert "canceled" in r.json()["detail"]
    assert fake.calls == 0


def test_publish_now_that_loses_the_claim_is_409(client, db_session, fake, monkeypatch):
    u = _user(db_session)
    _sp(db_session, "sp-pn-race")
    _steal_claims(monkeypatch, db_session)

    r = client.post("/api/distribution/publish/sp-pn-race", headers=_hdr(u))

    assert r.status_code == 409, r.text
    assert r.json()["detail"] == "Already publishing"
    assert fake.calls == 0
    assert _status(db_session, "sp-pn-race") == "posting"  # the winner's claim, untouched


def test_publish_now_on_a_stranded_post_fails_it_and_says_why(client, db_session, fake):
    """A ``posting`` row past its lease (BUGS #293) is failed, not re-published; the user
    is told to check the platform. A plain second click (e.g. a stale tab) is refused; the
    retry must say the user checked (``acknowledge_unknown``, BUGS #354)."""
    u = _user(db_session)
    stale = datetime.now(timezone.utc) - orchestrator.POSTING_LEASE - timedelta(minutes=1)
    _sp(db_session, "sp-pn-stuck", status="posting", claimed_at=stale, platform="stub")

    r = client.post("/api/distribution/publish/sp-pn-stuck", headers=_hdr(u))

    assert r.status_code == 409
    assert "outcome is unknown" in r.json()["detail"]
    assert "before retrying" in r.json()["detail"]
    assert fake.calls == 0
    assert _status(db_session, "sp-pn-stuck") == "failed"

    plain = client.post("/api/distribution/publish/sp-pn-stuck", headers=_hdr(u))
    assert plain.status_code == 409
    assert "may already be" in plain.json()["detail"]
    assert fake.calls == 0

    legacy = client.post(
        "/api/distribution/publish/sp-pn-stuck?acknowledge_unknown=true", headers=_hdr(u)
    )
    assert legacy.status_code == 409  # no attempt version: could be a replay
    assert fake.calls == 0

    seen = client.get("/api/distribution/queue", headers=_hdr(u)).json()
    retry_count = next(p["retry_count"] for p in seen if p["id"] == "sp-pn-stuck")
    again = client.post(
        "/api/distribution/publish/sp-pn-stuck"
        f"?acknowledge_unknown=true&expected_retry_count={retry_count}",
        headers=_hdr(u),
    )
    assert again.status_code == 200, again.text
    assert again.json()["status"] == "posted"
    assert fake.calls == 1


def test_publish_now_still_publishes_a_pending_post(client, db_session, fake):
    u = _user(db_session)
    _sp(db_session, "sp-pn-ok")

    r = client.post("/api/distribution/publish/sp-pn-ok", headers=_hdr(u))

    assert r.status_code == 200, r.text
    assert r.json()["status"] == "posted"
    assert fake.calls == 1


def test_publish_now_on_another_users_post_is_still_404(client, db_session, fake):
    _user(db_session, "u-pn-owner")
    other = _user(db_session, "u-pn-other")
    _sp(db_session, "sp-pn-theirs", user_id="u-pn-owner", status="posting")

    r = client.post("/api/distribution/publish/sp-pn-theirs", headers=_hdr(other))

    assert r.status_code == 404


# ── the reusable refusal ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "status,detail",
    [("posting", "Already publishing"), ("posted", "Already posted")],
)
def test_ensure_publishable_refuses(db_session, status, detail):
    _user(db_session)
    sp = _sp(db_session, f"sp-ep-{status}", status=status, claimed_at=datetime.now(timezone.utc))
    with pytest.raises(orchestrator.PublishConflict, match=detail):
        orchestrator.ensure_publishable(db_session, sp)


@pytest.mark.parametrize("status", ["pending", "failed"])
def test_ensure_publishable_allows(db_session, status):
    _user(db_session)
    sp = _sp(db_session, f"sp-ep-{status}", status=status)
    orchestrator.ensure_publishable(db_session, sp)  # no exception


# ── process_due counts ────────────────────────────────────────────────────────


def test_process_due_does_not_count_a_lost_claim_as_a_failure(db_session, fake, monkeypatch):
    db_session.expire_on_commit = False
    _user(db_session)
    _sp(db_session, "sp-pd-race")
    _steal_claims(monkeypatch, db_session)

    summary = orchestrator.process_due(db_session)

    assert summary["failed"] == 0
    assert summary["published"] == 0
    assert summary["processed"] == 0
    assert summary["skipped"] == 1
    assert fake.calls == 0


def test_process_due_does_not_count_a_lost_retry_claim(db_session, fake, monkeypatch):
    db_session.expire_on_commit = False
    _user(db_session)
    _sp(db_session, "sp-pd-retry", status="failed")
    _steal_claims(monkeypatch, db_session)

    summary = orchestrator.process_due(db_session)

    assert summary["retried"] == 0
    assert summary["processed"] == 0
    assert summary["skipped"] == 1
    assert fake.calls == 0


def test_process_due_counts_real_outcomes(db_session, fake):
    db_session.expire_on_commit = False
    _user(db_session)
    _sp(db_session, "sp-pd-ok")

    summary = orchestrator.process_due(db_session)

    assert summary["published"] == 1
    assert summary["processed"] == 1
    assert summary["skipped"] == 0
    assert fake.calls == 1


# ── a reschedule between the tick's SELECT and the claim (review fix) ──────────


def _reschedule_before_claim(monkeypatch, db, sp_id):
    """The user postpones the post after the tick selected it as due, before its claim."""
    real_claim = orchestrator._claim

    def claim(session, sp, **kw):
        db.execute(
            text("UPDATE scheduled_posts SET scheduled_for = :t WHERE id = :i"),
            {"t": datetime.now(timezone.utc) + timedelta(days=2), "i": sp_id},
        )
        db.commit()
        return real_claim(session, sp, **kw)

    monkeypatch.setattr(orchestrator, "_claim", claim)


def test_cron_does_not_publish_a_post_rescheduled_after_selection(db_session, fake, monkeypatch):
    db_session.expire_on_commit = False
    _user(db_session)
    _sp(db_session, "sp-pd-resched")
    _reschedule_before_claim(monkeypatch, db_session, "sp-pd-resched")

    summary = orchestrator.process_due(db_session)

    assert summary["skipped"] == 1
    assert summary["processed"] == 0
    assert fake.calls == 0
    assert _status(db_session, "sp-pd-resched") == "pending"


def test_publish_now_still_claims_a_future_post(db_session, fake):
    db_session.expire_on_commit = False
    _user(db_session)
    sp = _sp(db_session, "sp-pn-future")
    sp.scheduled_for = datetime.now(timezone.utc) + timedelta(days=2)
    db_session.commit()

    orchestrator.publish_now(db_session, sp)

    assert fake.calls == 1
    assert _status(db_session, "sp-pn-future") == "posted"
