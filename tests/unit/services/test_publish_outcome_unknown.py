"""BUGS #292: never auto-retry a create once it was sent and the outcome is unknown.

A timeout, a 5xx, or a dropped connection after the create request went out may still have
published the post. Retrying it could post it twice on a live account, so the publisher
reports ``outcome_unknown`` and the orchestrator fails the post without auto-retrying.
Failures before the request was sent (DNS, connect timeout, refused connection) still retry.
"""

from datetime import datetime, timezone

import pytest
import requests
import urllib3
from requests.structures import CaseInsensitiveDict

from backend.models.distribution import ScheduledPost
from backend.models.user import User
from backend.services.distribution import orchestrator
from backend.services.distribution import publishers as pub
from backend.services.distribution.image_payload import ImagePayload


class _Resp:
    def __init__(self, status, payload=None, headers=None, text=""):
        self.status_code = status
        self._payload = payload if payload is not None else {}
        self.headers = CaseInsensitiveDict(headers or {})
        self.text = text

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


def _dns_failure() -> requests.exceptions.ConnectionError:
    """What requests raises when the host never resolved: the request was never sent."""
    # NewConnectionError exists in urllib3 1.26 (the pinned version) and 2.x alike.
    reason = urllib3.exceptions.NewConnectionError(None, "Failed to resolve 'api.example'")
    return requests.exceptions.ConnectionError(
        urllib3.exceptions.MaxRetryError(None, "/x", reason=reason)
    )


def _reset_after_send() -> requests.exceptions.ConnectionError:
    """A connection dropped mid-exchange: the request may have been processed."""
    reason = urllib3.exceptions.ProtocolError("Connection aborted.", ConnectionResetError())
    return requests.exceptions.ConnectionError(reason)


AFTER_SEND = {
    "read-timeout": lambda: requests.exceptions.ReadTimeout("read timed out"),
    "reset": _reset_after_send,
    "chunked": lambda: requests.exceptions.ChunkedEncodingError("broken"),
}
BEFORE_SEND = {
    "connect-timeout": lambda: requests.exceptions.ConnectTimeout("connect timed out"),
    "dns": _dns_failure,
}


@pytest.fixture
def no_image(monkeypatch):
    monkeypatch.setattr(
        pub, "fetch_image", lambda url, *, platform: ImagePayload(b"B", "image/png", 10, 10)
    )


def _route(monkeypatch, create_suffix, create_outcome, others=None):
    """Answer every POST: ``create_outcome`` (a response or an exception factory) for the
    create call, the canned ``others`` responses for every other call."""
    calls = []
    others = others or {}

    def post(url, **kw):
        calls.append(url)
        if url.endswith(create_suffix):
            if callable(create_outcome):
                raise create_outcome()
            return create_outcome
        for suffix, resp in others.items():
            if url.endswith(suffix):
                return resp
        raise AssertionError(f"unexpected POST {url}")

    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setattr(requests, "get", lambda url, **kw: _Resp(200, {"sub": "M1"}))
    monkeypatch.setattr(requests, "put", lambda url, **kw: _Resp(201))
    return calls


# ── publishers ────────────────────────────────────────────────────────────────

LINKEDIN_OTHERS = {
    "/images?action=initializeUpload": _Resp(
        200, {"value": {"uploadUrl": "https://up.example/u", "image": "urn:li:image:1"}}
    )
}
BLUESKY_OTHERS = {
    "com.atproto.server.createSession": _Resp(200, {"accessJwt": "j", "did": "did:plc:a"}),
    "com.atproto.repo.uploadBlob": _Resp(200, {"blob": {"ref": "b"}}),
}
X_OTHERS = {"/2/media/upload": _Resp(200, {"data": {"id": "M1"}})}

PUBLISHERS = {
    # name: (factory, create-url suffix, other responses, display name)
    "linkedin": (
        lambda: _linkedin(),
        "/rest/posts",
        LINKEDIN_OTHERS,
        "LinkedIn",
    ),
    "twitter": (
        lambda: pub.TwitterPublisher(access_token="tok"),
        "/2/tweets",
        X_OTHERS,
        "X",
    ),
    "bluesky": (
        lambda: pub.BlueskyPublisher(access_token="pw", account_ref="me.bsky.social"),
        "com.atproto.repo.createRecord",
        BLUESKY_OTHERS,
        "Bluesky",
    ),
}


def _linkedin():
    p = pub.LinkedInPublisher(access_token="tok")
    p.sleep = lambda s: None
    return p


def _assert_unknown(r, display):
    assert not r.success
    assert r.outcome_unknown is True
    assert r.retryable is False
    assert f"check {display} before retrying" in r.error
    assert r.error.startswith("Outcome unknown")
    assert r.error.endswith(".")


@pytest.mark.parametrize("platform", sorted(PUBLISHERS))
@pytest.mark.parametrize("media", [None, "https://img/x.png"])
@pytest.mark.parametrize("failure", sorted(AFTER_SEND))
def test_failure_after_the_create_was_sent_is_outcome_unknown(
    monkeypatch, no_image, platform, media, failure
):
    make, suffix, others, display = PUBLISHERS[platform]
    calls = _route(monkeypatch, suffix, AFTER_SEND[failure], others)
    r = make().publish("hello", media)
    _assert_unknown(r, display)
    assert sum(1 for c in calls if c.endswith(suffix)) == 1  # never re-sent in-publisher


@pytest.mark.parametrize("platform", sorted(PUBLISHERS))
@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_create_5xx_is_outcome_unknown(monkeypatch, no_image, platform, status):
    make, suffix, others, display = PUBLISHERS[platform]
    _route(monkeypatch, suffix, _Resp(status, text="upstream broke"), others)
    _assert_unknown(make().publish("hello"), display)


@pytest.mark.parametrize("platform", ["twitter", "bluesky"])
def test_unreadable_2xx_create_response_is_outcome_unknown(monkeypatch, no_image, platform):
    """A 2xx we can't parse probably means the post exists — never re-post it."""
    make, suffix, others, display = PUBLISHERS[platform]
    _route(monkeypatch, suffix, _Resp(201, ValueError("not json"), text="<html>"), others)
    _assert_unknown(make().publish("hello"), display)


@pytest.mark.parametrize("status", [200, 202])
def test_linkedin_unexpected_2xx_create_is_outcome_unknown(monkeypatch, no_image, status):
    """LinkedIn answers a create with 201; any other 2xx may still mean the post exists."""
    _route(monkeypatch, "/rest/posts", _Resp(status, text=""), LINKEDIN_OTHERS)
    _assert_unknown(_linkedin().publish("hello"), "LinkedIn")


@pytest.mark.parametrize("platform", sorted(PUBLISHERS))
@pytest.mark.parametrize("failure", sorted(BEFORE_SEND))
def test_failure_before_the_create_was_sent_is_an_ordinary_failure(
    monkeypatch, no_image, platform, failure
):
    make, suffix, others, _display = PUBLISHERS[platform]
    _route(monkeypatch, suffix, BEFORE_SEND[failure], others)
    r = make().publish("hello")
    assert not r.success
    assert r.outcome_unknown is False


@pytest.mark.parametrize("platform", sorted(PUBLISHERS))
def test_create_429_is_an_ordinary_retryable_failure(monkeypatch, no_image, platform):
    """A 429 is a definite refusal: nothing was created, so a retry is safe."""
    make, suffix, others, _display = PUBLISHERS[platform]
    _route(monkeypatch, suffix, _Resp(429, text="slow down"), others)
    r = make().publish("hello")
    assert not r.success
    assert r.outcome_unknown is False
    if platform == "bluesky":
        assert r.retryable is True


@pytest.mark.parametrize("status", [202, 204])
def test_x_unexpected_2xx_create_is_outcome_unknown(monkeypatch, no_image, status):
    """X answers a create with 200/201; any other 2xx may still mean the tweet exists."""
    make, suffix, others, display = PUBLISHERS["twitter"]
    _route(monkeypatch, suffix, _Resp(status, text=""), others)
    _assert_unknown(make().publish("hello"), display)


@pytest.mark.parametrize("platform", sorted(PUBLISHERS))
def test_pre_create_step_timeout_is_not_outcome_unknown(monkeypatch, no_image, platform):
    """A timeout on a step BEFORE the create (session, upload) created nothing."""
    make, suffix, others, _display = PUBLISHERS[platform]
    first = next(iter(others))

    def post(url, **kw):
        if url.endswith(first):
            raise requests.exceptions.ReadTimeout("read timed out")
        raise AssertionError(f"create must not be reached: {url}")

    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setattr(requests, "get", lambda url, **kw: _Resp(200, {"sub": "M1"}))
    r = make().publish("hello", "https://img/x.png")
    assert not r.success
    assert r.outcome_unknown is False


# ── orchestrator ──────────────────────────────────────────────────────────────


class _FixedPublisher:
    def __init__(self, result):
        self.result = result
        self.calls = 0

    def publish(self, *a, **k):
        self.calls += 1
        return self.result


def _user(db):
    db.add(User(id="u-ou", email="ou@example.com", hashed_password="x", full_name="O"))
    db.commit()


def _sp(db, status="pending", retry_count=0):
    sp = ScheduledPost(
        id="sp-ou",
        user_id="u-ou",
        platform="stub",
        content="hello",
        scheduled_for=datetime.now(timezone.utc),
        status=status,
        retry_count=retry_count,
    )
    db.add(sp)
    db.commit()
    return sp


UNKNOWN_ERROR = "Outcome unknown — check LinkedIn before retrying: read timed out."


def _unknown() -> pub.PublishResult:
    return pub.PublishResult(success=False, error=UNKNOWN_ERROR, outcome_unknown=True)


def test_outcome_unknown_fails_the_post_and_is_not_auto_retried(db_session, monkeypatch):
    db_session.expire_on_commit = False
    _user(db_session)
    sp = _sp(db_session)
    fake = _FixedPublisher(_unknown())
    monkeypatch.setattr(orchestrator, "get_publisher", lambda *a, **k: fake)

    orchestrator._publish(db_session, sp)
    db_session.refresh(sp)
    assert sp.status == "failed"
    assert sp.error_message == UNKNOWN_ERROR
    assert not orchestrator.scheduled_post_is_active(sp)  # the calendar shows "gave up"

    summary = orchestrator.process_due(db_session)  # the cron must not re-send it
    assert fake.calls == 1
    assert summary["retried"] == 0
    db_session.refresh(sp)
    assert sp.status == "failed"


def test_ordinary_failure_is_still_auto_retried(db_session, monkeypatch):
    db_session.expire_on_commit = False
    _user(db_session)
    sp = _sp(db_session)
    fake = _FixedPublisher(pub.PublishResult(success=False, error="DNS failed.", retryable=True))
    monkeypatch.setattr(orchestrator, "get_publisher", lambda *a, **k: fake)

    orchestrator._publish(db_session, sp)
    assert sp.status == "failed" and sp.retry_count == 1
    orchestrator.process_due(db_session)
    assert fake.calls == 2


def test_outcome_unknown_keeps_a_higher_retry_count(db_session, monkeypatch):
    """A user's manual retry of an exhausted post never lowers its retry count."""
    db_session.expire_on_commit = False
    _user(db_session)
    sp = _sp(db_session, status="failed", retry_count=5)
    monkeypatch.setattr(orchestrator, "get_publisher", lambda *a, **k: _FixedPublisher(_unknown()))
    orchestrator._publish(db_session, sp)
    assert sp.retry_count == 6


def test_outcome_unknown_post_is_flagged_for_the_queue(db_session, monkeypatch):
    """Codex review of 76ee1fd9: the queue's "Try again" must know a failed post may be
    live, so the row can ask the user to check the platform first."""
    db_session.expire_on_commit = False
    _user(db_session)
    sp = _sp(db_session)
    monkeypatch.setattr(orchestrator, "get_publisher", lambda *a, **k: _FixedPublisher(_unknown()))
    orchestrator._publish(db_session, sp)
    db_session.refresh(sp)
    assert orchestrator.is_outcome_unknown(sp) is True


def test_outcome_unknown_without_the_lead_is_still_flagged(db_session, monkeypatch):
    db_session.expire_on_commit = False
    _user(db_session)
    sp = _sp(db_session)
    bare = pub.PublishResult(success=False, error="read timed out", outcome_unknown=True)
    monkeypatch.setattr(orchestrator, "get_publisher", lambda *a, **k: _FixedPublisher(bare))
    orchestrator._publish(db_session, sp)
    db_session.refresh(sp)
    assert orchestrator.is_outcome_unknown(sp) is True
    assert "read timed out" in sp.error_message


def test_ordinary_failure_is_not_flagged(db_session, monkeypatch):
    db_session.expire_on_commit = False
    _user(db_session)
    sp = _sp(db_session)
    plain = pub.PublishResult(success=False, error="HTTP 401", retryable=False)
    monkeypatch.setattr(orchestrator, "get_publisher", lambda *a, **k: _FixedPublisher(plain))
    orchestrator._publish(db_session, sp)
    db_session.refresh(sp)
    assert orchestrator.is_outcome_unknown(sp) is False


def test_stale_sweep_failure_is_flagged(db_session):
    _user(db_session)
    sp = _sp(db_session)
    sp.status = "failed"
    sp.error_message = orchestrator._STALE_REASON_PREFIX + " - check LinkedIn first."
    db_session.commit()
    assert orchestrator.is_outcome_unknown(sp) is True


def _failed_unknown(db_session):
    _user(db_session)
    sp = _sp(db_session)
    sp.status = "failed"
    sp.error_message = UNKNOWN_ERROR
    sp.retry_count = orchestrator.MAX_RETRIES
    db_session.commit()
    return sp


def test_publish_now_refuses_a_maybe_live_post_without_acknowledgement(db_session, monkeypatch):
    """Codex review of 79e29f8b: a stale queue tab's "Publish now" must not resend a post
    whose outcome became unknown after the tab loaded. The server, not the UI, decides."""
    db_session.expire_on_commit = False
    sp = _failed_unknown(db_session)
    fake = _FixedPublisher(pub.PublishResult(success=True, platform_post_id="x"))
    monkeypatch.setattr(orchestrator, "get_publisher", lambda *a, **k: fake)
    with pytest.raises(orchestrator.PublishConflict, match="may already be"):
        orchestrator.publish_now(db_session, sp)
    assert fake.calls == 0
    db_session.refresh(sp)
    assert sp.status == "failed"


def test_publish_now_sends_a_maybe_live_post_once_acknowledged(db_session, monkeypatch):
    db_session.expire_on_commit = False
    sp = _failed_unknown(db_session)
    fake = _FixedPublisher(pub.PublishResult(success=True, platform_post_id="x"))
    monkeypatch.setattr(orchestrator, "get_publisher", lambda *a, **k: fake)
    orchestrator.publish_now(
        db_session, sp, acknowledge_unknown=True, expected_retry_count=sp.retry_count
    )
    assert fake.calls == 1
    assert sp.status == "posted"


def test_cron_claim_rechecks_the_retry_budget(db_session):
    """Codex review of 79e29f8b: process_due selects failed rows under the cap, but another
    publisher can exhaust a row's budget (unknown outcome) before the tick claims it."""
    db_session.expire_on_commit = False
    _user(db_session)
    sp = _sp(db_session)
    sp.status = "failed"
    sp.retry_count = 1
    db_session.commit()
    # Another writer records an unknown outcome on the same row after the tick selected it.
    db_session.query(ScheduledPost).filter(ScheduledPost.id == sp.id).update(
        {ScheduledPost.retry_count: orchestrator.MAX_RETRIES}, synchronize_session=False
    )
    db_session.commit()
    assert orchestrator._claim(db_session, sp, cron=True) is False


def test_cron_claim_rechecks_the_retry_window(db_session):
    from datetime import timedelta

    db_session.expire_on_commit = False
    _user(db_session)
    sp = _sp(db_session)
    sp.status = "failed"
    sp.retry_count = 0
    sp.scheduled_for = datetime.now(timezone.utc) - orchestrator.RETRY_WINDOW - timedelta(hours=1)
    db_session.commit()
    assert orchestrator._claim(db_session, sp, cron=True) is False


def test_claim_loses_when_another_attempt_ran_since_the_row_was_read(db_session):
    """Codex review of 149bd037: the claim compares the attempt it read, so a retry that
    another worker ran (and recorded) between the check and the claim wins."""
    db_session.expire_on_commit = False
    _user(db_session)
    sp = _sp(db_session)
    sp.status = "failed"
    sp.retry_count = 1
    db_session.commit()
    db_session.query(ScheduledPost).filter(ScheduledPost.id == sp.id).update(
        {ScheduledPost.retry_count: 2}, synchronize_session=False
    )
    db_session.commit()
    assert orchestrator._claim(db_session, sp) is False


def test_publish_now_refuses_a_stale_attempt(db_session, monkeypatch):
    db_session.expire_on_commit = False
    sp = _failed_unknown(db_session)
    fake = _FixedPublisher(pub.PublishResult(success=True, platform_post_id="x"))
    monkeypatch.setattr(orchestrator, "get_publisher", lambda *a, **k: fake)
    with pytest.raises(orchestrator.PublishConflict, match="just changed"):
        orchestrator.publish_now(
            db_session,
            sp,
            acknowledge_unknown=True,
            expected_retry_count=orchestrator.MAX_RETRIES - 1,
        )
    assert fake.calls == 0


def test_a_replayed_confirmation_is_refused(db_session, monkeypatch):
    """Two tabs confirm the same failed attempt; the first retry's outcome is unknown again.
    The second confirmation refers to the old platform check and must not send."""
    db_session.expire_on_commit = False
    sp = _failed_unknown(db_session)
    seen = sp.retry_count
    fake = _FixedPublisher(_unknown())
    monkeypatch.setattr(orchestrator, "get_publisher", lambda *a, **k: fake)
    orchestrator.publish_now(db_session, sp, acknowledge_unknown=True, expected_retry_count=seen)
    assert fake.calls == 1
    db_session.refresh(sp)
    assert sp.retry_count > seen
    with pytest.raises(orchestrator.PublishConflict):
        orchestrator.publish_now(
            db_session, sp, acknowledge_unknown=True, expected_retry_count=seen
        )
    assert fake.calls == 1


def test_stale_sweep_counts_an_attempt_past_the_cap(db_session):
    """Every attempt changes retry_count, the queue's version of a failed post."""
    from datetime import timedelta

    db_session.expire_on_commit = False
    _user(db_session)
    sp = _sp(db_session)
    sp.status = "posting"
    sp.retry_count = orchestrator.MAX_RETRIES + 1
    sp.claimed_at = datetime.now(timezone.utc) - orchestrator.POSTING_LEASE - timedelta(minutes=1)
    db_session.commit()
    orchestrator.fail_stale_posting(db_session, only_id=str(sp.id))
    db_session.refresh(sp)
    assert sp.status == "failed"
    assert sp.retry_count == orchestrator.MAX_RETRIES + 2


def test_acknowledgement_requires_the_attempt_version(db_session, monkeypatch):
    """Codex review of 6ec563d9: an acknowledgement without expected_retry_count (an old
    client, a hand-made request) could be replayed; it is refused."""
    db_session.expire_on_commit = False
    sp = _failed_unknown(db_session)
    fake = _FixedPublisher(pub.PublishResult(success=True, platform_post_id="x"))
    monkeypatch.setattr(orchestrator, "get_publisher", lambda *a, **k: fake)
    with pytest.raises(orchestrator.PublishConflict, match="reload"):
        orchestrator.publish_now(db_session, sp, acknowledge_unknown=True)
    assert fake.calls == 0
