"""MEDIA-FOLLOWUPS Task 4: LinkedIn publishes via the Posts + Images REST API."""

import pytest
import requests
from requests.structures import CaseInsensitiveDict

from backend.services.distribution import publishers as pub
from backend.services.distribution.image_payload import ImagePayload, ImagePayloadError

PERSON = "urn:li:person:M1"
IMG = "urn:li:image:C5"


class _Resp:
    def __init__(self, status, payload=None, headers=None, text=""):
        self.status_code = status
        self._payload = payload or {}
        self.headers = CaseInsensitiveDict(headers or {})
        self.text = text

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


class Net:
    """Records every requests call in order and replays scripted post responses."""

    def __init__(self):
        self.calls = []
        self.post_responses = []
        self.put_response = _Resp(201)

    def get(self, url, **kw):
        self.calls.append(("GET", url, kw))
        return _Resp(200, {"sub": "M1"})

    def post(self, url, **kw):
        self.calls.append(("POST", url, kw))
        if url.endswith("/images?action=initializeUpload"):
            return _Resp(200, {"value": {"uploadUrl": "https://up.example/u", "image": IMG}})
        if self.post_responses:
            return self.post_responses.pop(0)
        return _Resp(201, headers={"x-restli-id": "urn:li:share:99"})

    def put(self, url, **kw):
        self.calls.append(("PUT", url, kw))
        return self.put_response

    def posts(self):
        return [c for c in self.calls if c[0] == "POST" and c[1].endswith("/posts")]


@pytest.fixture
def net(monkeypatch):
    n = Net()
    monkeypatch.setattr(requests, "get", n.get)
    monkeypatch.setattr(requests, "post", n.post)
    monkeypatch.setattr(requests, "put", n.put)
    monkeypatch.setattr(
        pub,
        "fetch_image",
        lambda url, *, platform: ImagePayload(b"BYTES", "image/jpeg", 10, 10),
    )
    monkeypatch.delenv("LINKEDIN_API_VERSION", raising=False)
    return n


def _pub(account_ref=None):
    p = pub.LinkedInPublisher(access_token="tok", account_ref=account_ref)
    p.sleeps = []
    p.sleep = p.sleeps.append
    return p


def test_text_post_uses_rest_posts_with_version_header(net):
    r = _pub().publish("hello")
    assert r.success, r.error
    kind, url, kw = net.posts()[0]
    assert url == "https://api.linkedin.com/rest/posts"
    assert kw["headers"]["LinkedIn-Version"] == "202611"
    assert kw["headers"]["X-Restli-Protocol-Version"] == "2.0.0"
    assert "content" not in kw["json"]
    assert kw["json"]["commentary"] == "hello"
    assert kw["json"]["visibility"] == "PUBLIC"
    assert kw["json"]["lifecycleState"] == "PUBLISHED"
    assert kw["json"]["distribution"]["feedDistribution"] == "MAIN_FEED"
    assert r.platform_post_id == "urn:li:share:99"
    assert r.platform_url == "https://www.linkedin.com/feed/update/urn:li:share:99"
    assert not any("ugcPosts" in c[1] for c in net.calls)


def test_version_header_from_env(net, monkeypatch):
    monkeypatch.setenv("LINKEDIN_API_VERSION", "202612")
    _pub().publish("hello")
    assert net.posts()[0][2]["headers"]["LinkedIn-Version"] == "202612"


def test_image_post_three_steps_in_order(net):
    r = _pub().publish("hi", "https://img/x.jpg", alt_text="A barista")
    assert r.success, r.error
    steps = [(c[0], c[1]) for c in net.calls if not c[1].endswith("/userinfo")]
    assert steps == [
        ("POST", "https://api.linkedin.com/rest/images?action=initializeUpload"),
        ("PUT", "https://up.example/u"),
        ("POST", "https://api.linkedin.com/rest/posts"),
    ]
    init = net.calls[1][2]
    assert init["json"] == {"initializeUploadRequest": {"owner": PERSON}}
    put = [c for c in net.calls if c[0] == "PUT"][0][2]
    assert put["data"] == b"BYTES"
    assert put["headers"]["Content-Type"] == "image/jpeg"
    assert put["headers"]["Authorization"] == "Bearer tok"
    media = net.posts()[0][2]["json"]["content"]["media"]
    assert media == {"id": IMG, "altText": "A barista"}


def test_image_post_without_alt_text_omits_altText(net):
    _pub().publish("hi", "https://img/x.jpg")
    media = net.posts()[0][2]["json"]["content"]["media"]
    assert media == {"id": IMG}


def test_commentary_escapes_every_reserved_char_and_keeps_newlines():
    # The '#' here is followed by '*', so it is not a hashtag and is escaped like the rest.
    out = pub.escape_little_text("a\\b|{}@[]()<>#*_~\nnext")
    assert out == "a\\\\b\\|\\{\\}\\@\\[\\]\\(\\)\\<\\>\\#\\*\\_\\~\nnext"


# Final review (spec v1.3): a word-initial #tag becomes the hashtag template so it stays
# clickable; any other '#' is escaped as before.
@pytest.mark.parametrize(
    "text, expected",
    [
        ("#hashtag", r"{hashtag|\#|hashtag}"),
        ("#snake_case", r"{hashtag|\#|snake\_case}"),
        ("C# and #", r"C\# and \#"),
        ("issue#4", r"issue\#4"),
        ("#one #two", r"{hashtag|\#|one} {hashtag|\#|two}"),
        ("line\n#next", "line\n" + r"{hashtag|\#|next}"),
        ("(#paren)", r"\({hashtag|\#|paren}\)"),
        ("#café 🚀", r"{hashtag|\#|café} 🚀"),
        # BUGS #294: a tag needs at least one letter; "#1" / "#2026" are not hashtags.
        ("#2026", r"\#2026"),
        ("we are #1", r"we are \#1"),
        ("it&#39;s", r"it&\#39;s"),
        ("#2026review", r"{hashtag|\#|2026review}"),
        ("#_1", r"\#\_1"),
        # Combining marks stay in the tag (Devanagari; decomposed NFD "e" + U+0301).
        ("#\u0939\u093f\u0902\u0926\u0940 x", "{hashtag|\\#|\u0939\u093f\u0902\u0926\u0940} x"),
        ("#cafe\u0301 x", "{hashtag|\\#|cafe\u0301} x"),
        # A scheme-less URL's fragment is not a hashtag either.
        ("x.com/#a #b", r"x.com/\#a {hashtag|\#|b}"),
        # A '#' inside a URL is a fragment, not a hashtag.
        ("https://x.com/#top #tag", r"https://x.com/\#top {hashtag|\#|tag}"),
        ("www.x.com/app/#/route", r"www.x.com/app/\#/route"),
    ],
)
def test_commentary_word_initial_hashtags_use_the_template(text, expected):
    assert pub.escape_little_text(text) == expected


def test_commentary_is_escaped_in_post_body(net):
    _pub().publish("#tag (x) C#")
    assert net.posts()[0][2]["json"]["commentary"] == r"{hashtag|\#|tag} \(x\) C\#"


def test_org_author_when_account_ref(net):
    _pub("123").publish("hello")
    assert net.posts()[0][2]["json"]["author"] == "urn:li:organization:123"
    assert not any(c[0] == "GET" for c in net.calls)


def test_person_author_from_userinfo(net):
    _pub().publish("hello")
    assert net.posts()[0][2]["json"]["author"] == PERSON


def _not_ready():
    return _Resp(422, text='{"message":"Media asset is still PROCESSING"}')


def test_retries_when_media_not_ready_then_succeeds(net):
    net.post_responses = [
        _not_ready(),
        _not_ready(),
        _Resp(201, headers={"x-restli-id": "urn:li:share:7"}),
    ]
    p = _pub()
    r = p.publish("hi", "https://img/x.jpg")
    assert r.success, r.error
    assert p.sleeps == [2, 4]
    assert len(net.posts()) == 3


def test_gives_up_after_three_retries(net):
    net.post_responses = [_not_ready() for _ in range(4)]
    p = _pub()
    r = p.publish("hi", "https://img/x.jpg")
    assert not r.success
    assert r.error == (
        "LinkedIn was still processing the image after 3 retries: "
        "Media asset is still PROCESSING."
    )
    assert p.sleeps == [2, 4, 8]
    assert len(net.posts()) == 4


def test_non_media_4xx_does_not_retry(net):
    net.post_responses = [_Resp(400, text="bad commentary")]
    p = _pub()
    r = p.publish("hi")
    assert not r.success
    assert r.error == "LinkedIn rejected the post (HTTP 400): bad commentary."
    assert p.sleeps == []


def test_upload_failure_returns_error_and_no_post_call(net):
    net.put_response = _Resp(403, text="forbidden")
    r = _pub().publish("hi", "https://img/x.jpg")
    assert not r.success
    assert r.error == "LinkedIn did not accept the image upload (HTTP 403): forbidden."
    assert net.posts() == []


def test_image_payload_error_surfaces_as_result_error(net, monkeypatch):
    def boom(url, *, platform):
        raise ImagePayloadError("Unsupported image type")

    monkeypatch.setattr(pub, "fetch_image", boom)
    r = _pub().publish("hi", "https://img/x.jpg")
    assert not r.success
    assert r.error == "Unsupported image type"
    assert net.posts() == []


def test_rejected_post_prefers_json_message_over_raw_body(net):
    net.post_responses = [_Resp(422, text='{"message":"Duplicate content."}')]
    r = _pub().publish("hi")
    assert r.error == "LinkedIn rejected the post (HTTP 422): Duplicate content."


def test_rejected_post_truncates_non_json_body_to_300_chars(net):
    net.post_responses = [_Resp(400, text="x" * 500)]
    r = _pub().publish("hi")
    assert r.error == f"LinkedIn rejected the post (HTTP 400): {'x' * 300}."


def test_catch_all_non_json_initialize_upload_is_a_sentence(net, monkeypatch):
    class BadJson(_Resp):
        def json(self):
            raise ValueError("Expecting value: line 1 column 1 (char 0)")

    orig = net.post

    def post(url, **kw):
        if url.endswith("/images?action=initializeUpload"):
            net.calls.append(("POST", url, kw))
            return BadJson(200)
        return orig(url, **kw)

    monkeypatch.setattr(requests, "post", post)
    r = _pub().publish("hi", "https://img/x.jpg")
    assert r.error == ("LinkedIn publish failed: Expecting value: line 1 column 1 (char 0).")


def test_catch_all_missing_sub_is_a_sentence(net, monkeypatch):
    monkeypatch.setattr(requests, "get", lambda url, **kw: _Resp(200, {}))
    r = _pub().publish("hi")
    assert r.error == "LinkedIn publish failed: missing 'sub' in the profile response."
