"""MEDIA-FOLLOWUPS Task 3: alt text flows from the linked Post to every publisher."""

import inspect
from datetime import datetime, timezone

import pytest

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
