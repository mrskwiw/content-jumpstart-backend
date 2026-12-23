"""BUGS #319: the #292 outcome-unknown rule for Threads, Pinterest, Facebook, Instagram,
TikTok and YouTube.

Once the request that creates the public post has been sent, a timeout, a dropped
connection, a 5xx or an unreadable 2xx may still mean the post is live, so the publisher
reports ``outcome_unknown`` and the orchestrator never auto-retries it. Failures before
that request was sent (DNS, refused, connect timeout) and definite refusals (4xx,
including 429) stay ordinary failures. In the multi-step flows only the step that makes
the post public is outcome-unknown: an unpublished Threads/Instagram container or an
empty YouTube upload session is never visible to anyone.
"""

from contextlib import contextmanager

import pytest
import requests
import urllib3
from requests.structures import CaseInsensitiveDict

from backend.services.distribution import publishers as pub

MEDIA = "https://cdn.example/x.png"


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

    def iter_content(self, chunk_size=1):
        yield b"video"


def _dns_failure() -> requests.exceptions.ConnectionError:
    reason = urllib3.exceptions.NewConnectionError(None, "Failed to resolve 'api.example'")
    return requests.exceptions.ConnectionError(
        urllib3.exceptions.MaxRetryError(None, "/x", reason=reason)
    )


def _reset_after_send() -> requests.exceptions.ConnectionError:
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


# name: (factory, media_url, create (method, url suffix), pre-create step responses,
#        create success response, display name)
PLATFORMS = {
    "facebook-text": (
        lambda: pub.FacebookPublisher(access_token="tok", account_ref="PAGE"),
        None,
        ("post", "/PAGE/feed"),
        {},
        _Resp(200, {"id": "PAGE_1"}),
        "Facebook",
    ),
    "facebook-photo": (
        lambda: pub.FacebookPublisher(access_token="tok", account_ref="PAGE"),
        MEDIA,
        ("post", "/PAGE/photos"),
        {},
        _Resp(200, {"id": "P1", "post_id": "PAGE_1"}),
        "Facebook",
    ),
    "instagram": (
        lambda: pub.InstagramPublisher(access_token="tok", account_ref="IG"),
        MEDIA,
        ("post", "/IG/media_publish"),
        {("post", "/IG/media"): _Resp(200, {"id": "C1"})},
        _Resp(200, {"id": "M1"}),
        "Instagram",
    ),
    "threads": (
        lambda: pub.ThreadsPublisher(access_token="tok", account_ref="TU"),
        None,
        ("post", "/TU/threads_publish"),
        {("post", "/TU/threads"): _Resp(200, {"id": "C1"})},
        _Resp(200, {"id": "T1"}),
        "Threads",
    ),
    "pinterest": (
        lambda: pub.PinterestPublisher(access_token="tok", account_ref="BOARD"),
        MEDIA,
        ("post", "/v5/pins"),
        {},
        _Resp(201, {"id": "PIN1"}),
        "Pinterest",
    ),
    "tiktok": (
        lambda: pub.TikTokPublisher(access_token="tok"),
        "https://cdn.example/x.mp4",
        ("post", "/video/init/"),
        {},
        _Resp(200, {"data": {"publish_id": "PUB1"}}),
        "TikTok",
    ),
    "youtube": (
        lambda: pub.YouTubePublisher(access_token="tok"),
        "https://cdn.example/x.mp4",
        ("put", "/upload-session"),
        {
            ("post", "part=snippet,status"): _Resp(
                200, headers={"location": "https://up.example/upload-session"}
            )
        },
        _Resp(200, {"id": "VID1"}),
        "YouTube",
    ),
}


def _route(monkeypatch, name, create_outcome, pre_outcome=None):
    """Answer every POST/PUT: ``create_outcome`` (a response or an exception factory) for
    the create step; the canned pre-create responses (or ``pre_outcome`` for all of them)
    for every other step. Returns the list of (method, url) calls."""
    _make, _media, (create_method, create_suffix), pre, _ok, _display = PLATFORMS[name]
    calls = []

    def answer(outcome):
        if callable(outcome):
            raise outcome()
        return outcome

    def handler(method):
        def call(url, **kw):
            calls.append((method, url))
            if method == create_method and url.endswith(create_suffix):
                return answer(create_outcome)
            for (m, suffix), resp in pre.items():
                if m == method and url.endswith(suffix):
                    return answer(pre_outcome if pre_outcome is not None else resp)
            raise AssertionError(f"unexpected {method.upper()} {url}")

        return call

    @contextmanager
    def fake_source(url, *, timeout, **kw):
        yield _Resp(200, headers={"Content-Type": "video/mp4"})

    monkeypatch.setattr(requests, "post", handler("post"))
    monkeypatch.setattr(requests, "put", handler("put"))
    monkeypatch.setattr(pub, "safe_stream_get", fake_source)
    return calls


def _creates(name, calls):
    _m, _media, (method, suffix), *_rest = PLATFORMS[name]
    return sum(1 for m, u in calls if m == method and u.endswith(suffix))


def _publish(name):
    make, media, *_rest = PLATFORMS[name]
    return make().publish("hello world", media)


def _assert_unknown(r, display):
    assert not r.success
    assert r.outcome_unknown is True
    assert r.retryable is False
    assert r.error.startswith("Outcome unknown")
    assert f"check {display} before retrying" in r.error


@pytest.mark.parametrize("name", sorted(PLATFORMS))
def test_success_still_publishes(monkeypatch, name):
    ok = PLATFORMS[name][4]
    calls = _route(monkeypatch, name, ok)
    r = _publish(name)
    assert r.success, r.error
    assert r.platform_post_id
    assert _creates(name, calls) == 1


@pytest.mark.parametrize("name", sorted(PLATFORMS))
@pytest.mark.parametrize("failure", sorted(AFTER_SEND))
def test_failure_after_the_create_was_sent_is_outcome_unknown(monkeypatch, name, failure):
    calls = _route(monkeypatch, name, AFTER_SEND[failure])
    _assert_unknown(_publish(name), PLATFORMS[name][5])
    assert _creates(name, calls) == 1  # never re-sent in-publisher


@pytest.mark.parametrize("name", sorted(PLATFORMS))
@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_create_5xx_is_outcome_unknown(monkeypatch, name, status):
    _route(monkeypatch, name, _Resp(status, text="upstream broke"))
    r = _publish(name)
    _assert_unknown(r, PLATFORMS[name][5])
    assert str(status) in r.error


@pytest.mark.parametrize("name", sorted(PLATFORMS))
def test_unreadable_2xx_create_response_is_outcome_unknown(monkeypatch, name):
    """A 2xx we can't parse probably means the post exists — never re-post it."""
    _route(monkeypatch, name, _Resp(200, ValueError("not json"), text="<html>"))
    _assert_unknown(_publish(name), PLATFORMS[name][5])


@pytest.mark.parametrize("name", sorted(PLATFORMS))
@pytest.mark.parametrize("failure", sorted(BEFORE_SEND))
def test_failure_before_the_create_was_sent_is_an_ordinary_failure(monkeypatch, name, failure):
    _route(monkeypatch, name, BEFORE_SEND[failure])
    r = _publish(name)
    assert not r.success
    assert r.outcome_unknown is False


@pytest.mark.parametrize("name", sorted(PLATFORMS))
@pytest.mark.parametrize("status", [400, 403, 429])
def test_create_4xx_is_an_ordinary_failure(monkeypatch, name, status):
    """A 4xx is a definite refusal: nothing was created, so a retry is safe."""
    _route(monkeypatch, name, _Resp(status, text="refused"))
    r = _publish(name)
    assert not r.success
    assert r.outcome_unknown is False
    assert str(status) in r.error
    assert r.retryable is (status == 429)


PRE_STEP = sorted(n for n in PLATFORMS if PLATFORMS[n][3])


@pytest.mark.parametrize("name", PRE_STEP)
@pytest.mark.parametrize(
    "outcome",
    [
        lambda: requests.exceptions.ReadTimeout("read timed out"),
        _Resp(502, text="upstream broke"),
    ],
    ids=["timeout", "5xx"],
)
def test_pre_create_step_failure_is_not_outcome_unknown(monkeypatch, name, outcome):
    """A container / upload session is never public: losing it creates no post."""
    calls = _route(monkeypatch, name, AssertionError, pre_outcome=outcome)
    r = _publish(name)
    assert not r.success
    assert r.outcome_unknown is False
    assert _creates(name, calls) == 0


@pytest.mark.parametrize("name", PRE_STEP)
def test_pre_create_step_5xx_is_retryable(monkeypatch, name):
    _route(monkeypatch, name, AssertionError, pre_outcome=_Resp(503, text="down"))
    r = _publish(name)
    assert r.retryable is True and r.outcome_unknown is False
