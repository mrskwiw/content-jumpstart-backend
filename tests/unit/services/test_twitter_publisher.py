"""MEDIA-FOLLOWUPS Task 5: X publishes images (upload, alt text, tweet)."""

import pytest
import requests

from backend.services.distribution import publishers as pub
from backend.services.distribution.image_payload import ImagePayload, ImagePayloadError

UPLOAD = "https://api.x.com/2/media/upload"
META = "https://api.x.com/2/media/metadata"
TWEETS = "https://api.twitter.com/2/tweets"


class _Resp:
    def __init__(self, status, payload=None, text=""):
        self.status_code = status
        self._payload = payload or {}
        self.text = text

    def json(self):
        return self._payload


class Net:
    """Records every POST in order and replays scripted responses per URL."""

    def __init__(self):
        self.calls = []
        self.responses = {
            UPLOAD: _Resp(200, {"data": {"id": "M123"}}),
            META: _Resp(200, {}),
            TWEETS: _Resp(201, {"data": {"id": "T9"}}),
        }

    def post(self, url, **kw):
        self.calls.append((url, kw))
        return self.responses[url]

    def urls(self):
        return [c[0] for c in self.calls]


@pytest.fixture
def net(monkeypatch):
    n = Net()
    monkeypatch.setattr(requests, "post", n.post)
    monkeypatch.setattr(
        pub,
        "fetch_image",
        lambda url, *, platform: ImagePayload(b"BYTES", "image/png", 10, 10),
    )
    return n


def _pub():
    return pub.TwitterPublisher(access_token="tok")


def test_text_tweet_unchanged(net):
    r = _pub().publish("hello")
    assert r.success, r.error
    assert net.urls() == [TWEETS]
    assert net.calls[0][1]["json"] == {"text": "hello"}
    assert r.platform_post_id == "T9"


def test_image_upload_then_metadata_then_tweet(net):
    r = _pub().publish("hi", "https://img/x.png", alt_text="a cat")
    assert r.success, r.error
    assert net.urls() == [UPLOAD, META, TWEETS]
    up = net.calls[0][1]
    assert up["files"]["media"][1] == b"BYTES"
    assert up["files"]["media"][2] == "image/png"
    assert up["data"] == {"media_category": "tweet_image"}
    assert "media_type" not in up["data"]
    assert up["headers"]["Authorization"] == "Bearer tok"
    assert net.calls[1][1]["json"] == {
        "id": "M123",
        "metadata": {"alt_text": {"text": "a cat"}},
    }
    assert net.calls[2][1]["json"] == {"text": "hi", "media": {"media_ids": ["M123"]}}


def test_no_metadata_call_without_alt_text(net):
    r = _pub().publish("hi", "https://img/x.png")
    assert r.success, r.error
    assert net.urls() == [UPLOAD, TWEETS]


def test_alt_text_truncated_to_1000(net):
    _pub().publish("hi", "https://img/x.png", alt_text="a" * 1500)
    text = net.calls[1][1]["json"]["metadata"]["alt_text"]["text"]
    assert len(text) == 1000


def test_scope_403_gives_reconnect_message(net):
    net.responses[UPLOAD] = _Resp(403, text='{"detail":"Forbidden: missing scope media.write"}')
    r = _pub().publish("hi", "https://img/x.png")
    assert not r.success
    assert r.error.startswith("Reconnect X to allow image posts (X said: ")
    assert r.error.endswith(").")
    assert net.urls() == [UPLOAD]


def test_upload_failure_no_tweet(net):
    net.responses[UPLOAD] = _Resp(500, text="boom")
    r = _pub().publish("hi", "https://img/x.png")
    assert not r.success
    assert r.error.endswith(".")
    assert r.retryable
    assert TWEETS not in net.urls()


def test_metadata_failure_no_tweet(net):
    net.responses[META] = _Resp(400, text="bad alt")
    r = _pub().publish("hi", "https://img/x.png", alt_text="x")
    assert not r.success
    assert TWEETS not in net.urls()


def test_image_payload_error_surfaces_and_no_calls(net, monkeypatch):
    def boom(url, *, platform):
        raise ImagePayloadError("Unsupported image type.")

    monkeypatch.setattr(pub, "fetch_image", boom)
    r = _pub().publish("hi", "https://img/x.png")
    assert r.error == "Unsupported image type."
    assert net.calls == []


def test_metadata_200_with_errors_no_tweet(net):
    net.responses[META] = _Resp(200, {"errors": [{"detail": "bad alt"}]})
    r = _pub().publish("hi", "https://img/x.png", alt_text="x")
    assert not r.success
    assert r.error.endswith(".")
    assert TWEETS not in net.urls()


def test_text_only_403_forbidden_shows_x_message_not_reconnect(net):
    net.responses[TWEETS] = _Resp(
        403,
        text='{"title":"Forbidden","detail":"You are not allowed to create a Tweet with duplicate content."}',
    )
    r = _pub().publish("hello")
    assert not r.success
    assert not r.error.startswith("Reconnect X")
    assert "duplicate content" in r.error
    assert r.error.endswith(".")


def test_tweet_step_403_after_upload_is_not_reconnect(net):
    net.responses[TWEETS] = _Resp(403, text='{"title":"Forbidden","detail":"duplicate"}')
    r = _pub().publish("hi", "https://img/x.png")
    assert not r.success
    assert not r.error.startswith("Reconnect X")
    assert net.urls() == [UPLOAD, TWEETS]


def test_tweet_step_429_is_retryable_with_image(net):
    net.responses[TWEETS] = _Resp(429, text="try later")
    r = _pub().publish("hi", "https://img/x.png")
    assert not r.success
    assert r.retryable
    assert not r.outcome_unknown
    assert r.error.endswith(".")
    assert net.urls() == [UPLOAD, TWEETS]


@pytest.mark.parametrize("status", [500, 503])
def test_tweet_step_5xx_is_outcome_unknown_with_image(net, status):
    """BUGS #292: X may have created the tweet before failing, so it is never auto-retried."""
    net.responses[TWEETS] = _Resp(status, text="try later")
    r = _pub().publish("hi", "https://img/x.png")
    assert not r.success
    assert r.outcome_unknown
    assert not r.retryable
    assert r.error.endswith(".")
    assert net.urls() == [UPLOAD, TWEETS]


def test_tweet_step_400_with_image_not_retryable(net):
    net.responses[TWEETS] = _Resp(400, text="bad media id")
    r = _pub().publish("hi", "https://img/x.png")
    assert not r.success
    assert not r.retryable
    assert r.error.endswith(".")


def test_non_json_201_tweet_response_not_retryable_sentence(net):
    class _Bad(_Resp):
        def json(self):
            raise ValueError("not json")

    net.responses[TWEETS] = _Bad(201, text="<html>")
    r = _pub().publish("hi", "https://img/x.png")
    assert not r.success
    assert r.retryable is False
    assert r.error.endswith(".")
    assert net.urls() == [UPLOAD, TWEETS]
