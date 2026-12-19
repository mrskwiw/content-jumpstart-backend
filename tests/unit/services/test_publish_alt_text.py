"""MEDIA-FOLLOWUPS Task 3: alt text flows from the linked Post to every publisher."""

import inspect
from datetime import datetime, timezone

import pytest
from sqlalchemy import text

from backend.models.distribution import ScheduledPost
from backend.models.post import Post
from backend.models.user import User
from backend.services.distribution import orchestrator
from backend.services.distribution import publishers as pub


@pytest.fixture
def stub(monkeypatch):
    s = pub.StubPublisher("tok")
    monkeypatch.setattr(orchestrator, "get_publisher", lambda *a, **k: s)
    return s


def _user(db):
    u = User(
        id="u-alt",
        email="alt@example.com",
        hashed_password="x",
        full_name="Alt",
        is_active=True,
    )
    db.add(u)
    db.commit()
    return u


def _post(db, alt="A barista"):
    p = Post(id="post-alt", project_id="proj", run_id="run", content="hello", image_alt_text=alt)
    db.add(p)
    db.commit()
    return p


def _sp(db, *, post_id=None, media_url=None):
    sp = ScheduledPost(
        id="sp-alt",
        user_id="u-alt",
        post_id=post_id,
        platform="stub",
        content="hello",
        media_url=media_url,
        scheduled_for=datetime.now(timezone.utc),
        status="pending",
    )
    db.add(sp)
    db.commit()
    return sp


def test_alt_text_passed_from_linked_post(db_session, stub):
    _user(db_session)
    _post(db_session)
    sp = _sp(db_session, post_id="post-alt", media_url="https://cdn.example/x.png")
    orchestrator._publish(db_session, sp)
    assert sp.status == "posted"
    assert stub.last_alt_text == "A barista"
    assert stub.last_media_url == "https://cdn.example/x.png"


def test_no_alt_text_when_unlinked(db_session, stub):
    _user(db_session)
    sp = _sp(db_session, media_url="https://cdn.example/x.png")
    orchestrator._publish(db_session, sp)
    assert stub.last_alt_text is None


def test_no_alt_text_without_media(db_session, stub):
    _user(db_session)
    _post(db_session)
    sp = _sp(db_session, post_id="post-alt", media_url=None)
    orchestrator._publish(db_session, sp)
    assert stub.last_alt_text is None


def test_every_publisher_accepts_alt_text_kwarg():
    classes = [
        pub.StubPublisher,
        pub.NotImplementedPublisher,
        pub.BasePublisher,
        *pub._REAL_PUBLISHERS.values(),
    ]
    assert len(classes) >= 12
    for cls in classes:
        p = inspect.signature(cls.publish).parameters
        assert "alt_text" in p, cls.__name__
        assert p["alt_text"].kind is inspect.Parameter.KEYWORD_ONLY
        assert p["alt_text"].default is None


def test_publish_fails_when_media_asset_missing(db_session, monkeypatch):
    _user(db_session)
    calls = []

    class _Spy:
        def publish(self, *a, **k):
            calls.append((a, k))

    monkeypatch.setattr(orchestrator, "get_publisher", lambda *a, **k: _Spy())
    sp = _sp(db_session, media_url="media-asset://gone")
    orchestrator._publish(db_session, sp)
    assert sp.status == "failed"
    assert "image" in (sp.error_message or "").lower()
    assert calls == []


def test_publish_uses_media_committed_after_the_post_was_loaded(db_session, stub):
    """attach_media returned 200 with image B after this row was loaded holding image A:
    the claim must refresh so B (not the stale A) is what gets published."""
    db_session.expire_on_commit = False  # as in production (backend/database.py)
    _user(db_session)
    sp = _sp(db_session, media_url="https://cdn.example/a.png")
    db_session.execute(
        text("UPDATE scheduled_posts SET media_url='https://cdn.example/b.png' WHERE id='sp-alt'")
    )
    db_session.commit()
    assert sp.media_url == "https://cdn.example/a.png"  # stale in memory (expire_on_commit=False)
    orchestrator._publish(db_session, sp)
    assert sp.status == "posted"
    assert stub.last_media_url == "https://cdn.example/b.png"


def test_claim_lost_to_a_concurrent_status_change_publishes_nothing(db_session, stub):
    db_session.expire_on_commit = False  # as in production (backend/database.py)
    _user(db_session)
    sp = _sp(db_session, media_url="https://cdn.example/a.png")
    db_session.execute(text("UPDATE scheduled_posts SET status='posting' WHERE id='sp-alt'"))
    db_session.commit()
    result = orchestrator._publish(db_session, sp)
    assert result is sp
    assert sp.status == "posting"  # the winner's state, re-read
    assert not hasattr(stub, "last_media_url")  # publisher never called
    assert db_session.query(orchestrator.PostedContent).count() == 0


def test_failed_post_is_still_claimed_and_retried(db_session, stub):
    _user(db_session)
    sp = _sp(db_session, media_url=None)
    sp.status = "failed"
    sp.retry_count = 1
    db_session.commit()
    orchestrator._publish(db_session, sp)
    assert sp.status == "posted"


@pytest.mark.parametrize("status", ["posting", "posted"])
def test_post_loaded_already_claimed_is_not_republished(db_session, stub, status):
    _user(db_session)
    sp = _sp(db_session, media_url="https://cdn.example/a.png")
    sp.status = status
    db_session.commit()
    orchestrator._publish(db_session, sp)
    assert sp.status == status
    assert not hasattr(stub, "last_media_url")


@pytest.mark.parametrize("step", ["_publishable_content", "_disclose"])
def test_error_after_the_claim_fails_the_post_instead_of_leaving_it_posting(
    db_session, stub, monkeypatch, caplog, step
):
    """Final review: the claim commits 'posting' first, so an unexpected error in the
    pre-send steps must fail the post (retryable), not strand it in 'posting'."""
    db_session.expire_on_commit = False  # as in production (backend/database.py)
    _user(db_session)
    sp = _sp(db_session, media_url="https://cdn.example/a.png")

    def _boom(*a, **k):
        raise RuntimeError("database went away")

    monkeypatch.setattr(orchestrator, step, _boom)
    with caplog.at_level("ERROR"):
        result = orchestrator._publish(db_session, sp)
    assert result is sp
    db_session.refresh(sp)
    assert sp.status == "failed"
    assert sp.retry_count == 1
    msg = sp.error_message or ""
    assert msg[:1].isupper() and msg.endswith(".")
    assert "database went away" not in msg  # no raw exception text for the user
    assert not hasattr(stub, "last_media_url")  # publisher never called
    assert any(r.exc_info for r in caplog.records)  # logged with the traceback
