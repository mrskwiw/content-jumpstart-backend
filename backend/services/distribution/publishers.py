"""
Platform publisher abstraction for Phase 10 distribution.

Each platform is a `BasePublisher` that turns decrypted credentials + content
into a `PublishResult`. The whole schedule→publish→track loop works today via
`StubPublisher` (no network); real platforms are pluggable. LinkedIn is
implemented against the real API (adapted from the phase plan); the other
platforms are scaffolded and fail closed with a clear message until their
integration + platform app approval land.

Dry-run: set env `DISTRIBUTION_DRY_RUN=true` (or use a `platform="stub"`
credential) to route every publish to the stub — safe for demos and tests.
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

from backend.services.hashtags import hashtag_spans
from backend.services.distribution.image_payload import ImagePayloadError, fetch_image
from backend.services.distribution.net_guard import safe_stream_get

logger = logging.getLogger(__name__)


@dataclass
class PublishResult:
    success: bool
    platform_post_id: Optional[str] = None
    platform_url: Optional[str] = None
    error: Optional[str] = None
    # True when the failure is transient/upstream (network timeout, DNS, provider 5xx/429,
    # malformed upstream response) rather than a definitive rejection of the input/credential.
    # Lets callers distinguish "your input is bad" (e.g. HTTP 400) from "the provider is
    # down, retry later" (e.g. HTTP 502) instead of collapsing both into one status.
    retryable: bool = False
    # True when the create request was sent but its outcome is unknown (timeout, 5xx,
    # connection lost after send, unreadable 2xx): the post MAY be live. The orchestrator
    # never auto-retries such a failure, because a retry could publish it twice (BUGS #292).
    outcome_unknown: bool = False


def dry_run_enabled() -> bool:
    return os.getenv("DISTRIBUTION_DRY_RUN", "false").strip().lower() in ("1", "true", "yes")


def _never_sent(exc: BaseException) -> bool:
    """Whether a transport error proves the request never reached the platform.

    Only a connect timeout or a failed connection (DNS, refused) qualifies: no request
    bytes left this host. Anything else (a read timeout, a connection reset mid-exchange,
    a broken response) may come after the platform acted on the request.
    """
    import requests
    from urllib3.exceptions import NewConnectionError  # type: ignore[import-untyped]

    if isinstance(exc, requests.exceptions.ConnectTimeout):
        return True
    if isinstance(exc, requests.exceptions.ConnectionError) and exc.args:
        # requests wraps urllib3's MaxRetryError; its ``reason`` names the real failure.
        # NewConnectionError covers DNS (urllib3 2.x NameResolutionError subclasses it)
        # and a refused connection — both raised before any request bytes were written.
        reason = getattr(exc.args[0], "reason", None)
        return isinstance(reason, NewConnectionError)
    return False


def outcome_unknown_result(platform_name: str, detail: str) -> PublishResult:
    """A failure after the create was sent: the post may be live, so never auto-retry."""
    detail = detail.strip().rstrip(".")
    lead = f"Outcome unknown — check {platform_name} before retrying"
    return PublishResult(
        success=False,
        error=f"{lead}: {detail}." if detail else f"{lead}.",
        outcome_unknown=True,
    )


def send_create(platform_name: str, send: Callable[[], Any]) -> tuple[Any, Optional[PublishResult]]:
    """Make the one request that creates the post, classifying what can go wrong.

    Returns ``(response, None)`` when a response came back; a 5xx response is turned into
    ``(None, outcome_unknown_result)`` because the platform may have created the post before
    failing. A transport error before the request was sent is re-raised (the caller's
    ordinary, retryable failure path); one after it may have been sent becomes an
    outcome-unknown result (BUGS #292).
    """
    try:
        resp = send()
    except Exception as e:  # noqa: BLE001 - classified below
        if _never_sent(e):
            raise
        logger.warning("%s create request outcome unknown: %s", platform_name, e)
        return None, outcome_unknown_result(platform_name, str(e) or type(e).__name__)
    status = getattr(resp, "status_code", 0)
    if status >= 500:
        text = (getattr(resp, "text", "") or "").strip()[:300]
        return None, outcome_unknown_result(platform_name, f"HTTP {status} {text}".strip())
    return resp, None


def created_body(platform_name: str, resp: Any) -> tuple[dict, Optional[PublishResult]]:
    """Read the JSON body of an accepted create response.

    Returns ``(body, None)``, or ``({}, outcome_unknown_result)`` when the body can't be
    read: the platform accepted the create, so the post probably exists (BUGS #292).
    """
    try:
        body = resp.json()
    except (ValueError, AttributeError) as e:
        return {}, outcome_unknown_result(platform_name, f"unreadable response ({e})")
    return (body if isinstance(body, dict) else {}), None


def refused(what: str, resp: Any) -> PublishResult:
    """An ordinary failure for a request the platform answered with an error status.

    A 5xx or 429 on a step that creates nothing public is transient, so it is retryable;
    any other refusal is definitive. (A 5xx on the create itself never gets here:
    :func:`send_create` turns it into an outcome-unknown result.)
    """
    status = resp.status_code
    return PublishResult(
        success=False,
        error=f"{what} {status}: {(resp.text or '')[:300]}",
        retryable=status >= 500 or status == 429,
    )


class BasePublisher:
    platform: str = "base"

    def __init__(self, access_token: str, account_ref: Optional[str] = None, **kw):
        self.access_token = access_token
        self.account_ref = account_ref

    def publish(
        self,
        content: str,
        media_url: Optional[str] = None,
        *,
        ai_generated: bool = False,
        alt_text: Optional[str] = None,
    ) -> PublishResult:  # pragma: no cover
        """Publish ``content``.

        ``ai_generated`` (COMPLIANCE-01) asks the platform's NATIVE AI-content flag to be
        set where its API has one (TikTok, YouTube). Platforms without one ignore it; their
        visible label is already in ``content`` (distribution/disclosure.py).

        ``alt_text`` is the linked post's image description; publishers whose API
        accepts alt text for an image send it, others ignore it.
        """
        raise NotImplementedError

    def verify(self) -> PublishResult:
        """Prove a manually-entered credential works BEFORE it's persisted.

        Default: assume valid. OAuth platforms are validated by their consent handshake,
        so there's nothing to round-trip at manual-connect time. Publishers with
        app-password / manual auth (e.g. Bluesky) override this to actually authenticate,
        so a bad credential is rejected at connect time instead of failing at publish.
        """
        return PublishResult(success=True)


class StubPublisher(BasePublisher):
    """Deterministic no-network publisher for dry-run/demo/tests."""

    platform = "stub"

    def publish(
        self,
        content: str,
        media_url: Optional[str] = None,
        *,
        ai_generated: bool = False,
        alt_text: Optional[str] = None,
    ) -> PublishResult:
        import hashlib

        self.last_alt_text = alt_text
        self.last_media_url = media_url
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]
        return PublishResult(
            success=True,
            platform_post_id=f"stub_{digest}",
            # Nothing was published anywhere, so there is no public post to link to.
            platform_url=None,
        )


class NotImplementedPublisher(BasePublisher):
    """Fail-closed publisher for platforms whose integration isn't built yet."""

    def __init__(self, platform: str, *a, **kw):
        super().__init__(*a, **kw)
        self.platform = platform

    def publish(
        self,
        content: str,
        media_url: Optional[str] = None,
        *,
        ai_generated: bool = False,
        alt_text: Optional[str] = None,
    ) -> PublishResult:
        return PublishResult(
            success=False,
            error=(
                f"Publishing to '{self.platform}' is not implemented yet — it requires a "
                f"registered platform app + OAuth. Use DISTRIBUTION_DRY_RUN or a 'stub' "
                f"credential to exercise the flow."
            ),
        )

    def verify(self) -> PublishResult:
        # Fail closed: don't let a credential be stored for a platform we can't publish to.
        return self.publish("")


_LITTLE_TEXT_RESERVED = "|{}@[]()<>#*_~"


def _escape_reserved(text: str) -> str:
    """Backslash-escape every little-text reserved character, the backslash first so the
    escapes added for the other characters are not themselves doubled."""
    out = text.replace("\\", "\\\\")
    for ch in _LITTLE_TEXT_RESERVED:
        out = out.replace(ch, "\\" + ch)
    return out


def escape_little_text(text: str) -> str:
    """Build LinkedIn "little text" commentary that publishes verbatim.

    Reserved: ``\\ | { } @ [ ] ( ) < > # * _ ~`` each get a backslash, except that a
    word-initial ``#tag`` becomes the hashtag template ``{hashtag|\\#|tag}`` (tag itself
    escaped) so it stays clickable — a plain ``\\#tag`` renders as text (spec v1.3). Any
    other ``#`` (``C#``, ``issue#4``, a lone ``#``, a URL fragment) is escaped. Newlines and
    emoji are kept.
    """
    parts: list[str] = []
    pos = 0
    for start, end in hashtag_spans(text):
        parts.append(_escape_reserved(text[pos:start]))
        parts.append("{hashtag|\\#|" + _escape_reserved(text[start + 1 : end]) + "}")
        pos = end
    parts.append(_escape_reserved(text[pos:]))
    return "".join(parts)


_MEDIA_NOT_READY_MARKERS = ("processing", "not ready", "not available")
_MEDIA_RETRY_DELAYS = (2, 4, 8)


class LinkedInPublisher(BasePublisher):
    """LinkedIn post (text or image) via the versioned Posts + Images REST API."""

    platform = "linkedin"
    BASE_URL = "https://api.linkedin.com/v2"  # OIDC /userinfo only
    REST_URL = "https://api.linkedin.com/rest"

    def __init__(self, *args, sleep: Optional[Callable[[float], None]] = None, **kw):
        super().__init__(*args, **kw)
        # Injected so tests don't actually wait during media-not-ready retries.
        self.sleep: Callable[[float], None] = sleep or time.sleep

    def _rest_headers(self) -> dict:
        """Headers required on every ``rest/`` call (versioned API + Rest.li 2.0)."""
        return {
            "Authorization": f"Bearer {self.access_token}",
            "Content-Type": "application/json",
            "LinkedIn-Version": os.getenv("LINKEDIN_API_VERSION", "202611"),
            "X-Restli-Protocol-Version": "2.0.0",
        }

    @staticmethod
    def _detail(resp) -> str:
        """LinkedIn's JSON ``message`` if present, else the first 300 chars of the body."""
        text = (resp.text or "").strip()
        try:
            msg = json.loads(text).get("message")
            if isinstance(msg, str) and msg.strip():
                return msg.strip()
        except (ValueError, AttributeError):
            pass
        return text[:300]

    @staticmethod
    def _sentence(lead: str, detail: str) -> str:
        """``lead: detail.`` (or ``lead.`` when there is no detail), ending in one period."""
        detail = detail.strip().rstrip(".")
        return f"{lead}: {detail}." if detail else f"{lead}."

    @classmethod
    def _failure(cls, resp, what: str = "LinkedIn rejected the post") -> PublishResult:
        return PublishResult(
            success=False,
            error=cls._sentence(f"{what} (HTTP {resp.status_code})", cls._detail(resp)),
            retryable=resp.status_code >= 500 or resp.status_code == 429,
        )

    def _upload_image(self, headers: dict, author: str, media_url: str) -> tuple:
        """Run initializeUpload + PUT. Returns ``(image_urn, None)`` or ``(None, error)``."""
        import requests

        payload = fetch_image(media_url, platform="linkedin")
        init = requests.post(
            f"{self.REST_URL}/images?action=initializeUpload",
            headers=headers,
            json={"initializeUploadRequest": {"owner": author}},
            timeout=30,
        )
        if init.status_code not in (200, 201):
            return None, self._failure(init, "LinkedIn rejected the image upload request").error
        value = init.json().get("value") or {}
        upload_url, image_urn = value.get("uploadUrl"), value.get("image")
        if not upload_url or not image_urn:
            return None, "LinkedIn did not return an image upload URL."
        put = requests.put(
            upload_url,
            headers={
                "Authorization": f"Bearer {self.access_token}",
                "Content-Type": payload.mime,
            },
            data=payload.data,
            timeout=60,
        )
        if put.status_code not in (200, 201):
            return None, self._failure(put, "LinkedIn did not accept the image upload").error
        return image_urn, None

    def publish(
        self,
        content: str,
        media_url: Optional[str] = None,
        *,
        ai_generated: bool = False,
        alt_text: Optional[str] = None,
    ) -> PublishResult:
        import requests

        try:
            headers = self._rest_headers()
            author = (
                f"urn:li:organization:{self.account_ref}"
                if self.account_ref
                else self._person_urn(headers)
            )
            body: dict = {
                "author": author,
                "commentary": escape_little_text(content),
                "visibility": "PUBLIC",
                "distribution": {
                    "feedDistribution": "MAIN_FEED",
                    "targetEntities": [],
                    "thirdPartyDistributionChannels": [],
                },
                "lifecycleState": "PUBLISHED",
                "isReshareDisabledByAuthor": False,
            }
            if media_url:
                try:
                    image_urn, err = self._upload_image(headers, author, media_url)
                except ImagePayloadError as e:
                    return PublishResult(success=False, error=str(e))
                if err or not image_urn:
                    return PublishResult(success=False, error=err)
                media: dict = {"id": image_urn}
                if alt_text:
                    media["altText"] = alt_text
                body["content"] = {"media": media}

            delays = list(_MEDIA_RETRY_DELAYS) if media_url else []
            while True:
                resp, unknown = send_create(
                    "LinkedIn",
                    lambda: requests.post(
                        f"{self.REST_URL}/posts", headers=headers, json=body, timeout=30
                    ),
                )
                if unknown is not None:
                    return unknown
                if resp.status_code == 201:
                    post_id = resp.headers.get("x-restli-id", "")
                    return PublishResult(
                        success=True,
                        platform_post_id=post_id,
                        platform_url=f"https://www.linkedin.com/feed/update/{post_id}",
                    )
                if 200 <= resp.status_code < 300:
                    # Accepted, but not the documented 201: the post may exist (BUGS #292).
                    return outcome_unknown_result(
                        "LinkedIn", f"unexpected HTTP {resp.status_code} on create"
                    )
                text = (resp.text or "").lower()
                not_ready = 400 <= resp.status_code < 500 and any(
                    m in text for m in _MEDIA_NOT_READY_MARKERS
                )
                if not_ready and delays:
                    self.sleep(delays.pop(0))
                    continue
                if not_ready:
                    return PublishResult(
                        success=False,
                        error=self._sentence(
                            f"LinkedIn was still processing the image after "
                            f"{len(_MEDIA_RETRY_DELAYS)} retries",
                            self._detail(resp),
                        ),
                    )
                return self._failure(resp)
        except Exception as e:  # network / auth / parse
            logger.warning("LinkedIn publish failed: %s", e)
            return PublishResult(
                success=False, error=self._sentence("LinkedIn publish failed", str(e))
            )

    def _person_urn(self, headers: dict) -> str:
        import requests

        # Use the OpenID Connect userinfo endpoint, which matches the scopes the
        # connect flow requests (`openid profile`). The legacy /v2/me endpoint
        # needs r_liteprofile, which we do NOT request, so it would 403 on the
        # common personal-account publish path. Per LinkedIn's OIDC contract the
        # `sub` claim IS the member id, and urn:li:person:{sub} is the correct UGC
        # author URN (equivalent to persisting the id at connect time).
        resp = requests.get(f"{self.BASE_URL}/userinfo", headers=headers, timeout=30)
        resp.raise_for_status()
        sub = resp.json().get("sub")
        if not sub:
            raise ValueError("missing 'sub' in the profile response")
        return f"urn:li:person:{sub}"


_HTTP_TIMEOUT = 30


class TwitterPublisher(BasePublisher):
    """Post a tweet via the X API v2, optionally with one image and alt text.

    Image flow: upload (``/2/media/upload``) -> alt text (``/2/media/metadata``, only when
    given) -> tweet referencing the media id.
    """

    platform = "twitter"
    TWEETS_URL = "https://api.twitter.com/2/tweets"
    MEDIA_UPLOAD_URL = "https://api.x.com/2/media/upload"
    MEDIA_METADATA_URL = "https://api.x.com/2/media/metadata"
    ALT_TEXT_MAX = 1000

    @staticmethod
    def _failure(resp, what: str, *, media: bool = False) -> PublishResult:
        """Build a sentence-style failure.

        Only for media steps (``media=True``) does a scope/permission 401/403 ask for a
        reconnect; the tweet POST always surfaces X's own message.
        """
        body = (resp.text or "").strip()
        if (
            media
            and resp.status_code in (401, 403)
            and any(k in body.lower() for k in ("scope", "permission", "forbidden"))
        ):
            return PublishResult(
                success=False,
                error=f"Reconnect X to allow image posts (X said: {body[:200]}).",
            )
        return PublishResult(
            success=False,
            error=LinkedInPublisher._sentence(f"{what} (HTTP {resp.status_code})", body[:300]),
            retryable=resp.status_code >= 500 or resp.status_code == 429,
        )

    def _upload_media(self, headers: dict, media_url: str, alt_text: Optional[str]):
        """Upload the image (and alt text). Returns ``(media_id, None)`` or ``(None, result)``."""
        import requests

        image = fetch_image(media_url, platform="twitter")
        resp = requests.post(
            self.MEDIA_UPLOAD_URL,
            headers=headers,
            files={"media": ("image", image.data, image.mime)},
            data={"media_category": "tweet_image"},
            timeout=_HTTP_TIMEOUT,
        )
        if resp.status_code not in (200, 201):
            return None, self._failure(resp, "X rejected the image upload", media=True)
        media_id = str((resp.json().get("data") or {}).get("id") or "")
        if not media_id:
            return None, PublishResult(
                success=False,
                error="X did not return a media id for the image upload.",
                retryable=True,
            )
        if alt_text and alt_text.strip():
            meta = requests.post(
                self.MEDIA_METADATA_URL,
                headers=headers,
                json={
                    "id": media_id,
                    "metadata": {"alt_text": {"text": alt_text[: self.ALT_TEXT_MAX]}},
                },
                timeout=_HTTP_TIMEOUT,
            )
            if meta.status_code not in (200, 201):
                return None, self._failure(meta, "X rejected the image alt text", media=True)
            try:
                meta_errors = meta.json().get("errors")
            except (ValueError, AttributeError):
                meta_errors = None
            if meta_errors:
                return None, PublishResult(
                    success=False,
                    error=LinkedInPublisher._sentence(
                        "X rejected the image alt text", json.dumps(meta_errors)[:300]
                    ),
                )
        return media_id, None

    def publish(
        self,
        content: str,
        media_url: Optional[str] = None,
        *,
        ai_generated: bool = False,
        alt_text: Optional[str] = None,
    ) -> PublishResult:
        import requests

        headers = {"Authorization": f"Bearer {self.access_token}"}
        try:
            body: dict = {"text": content}
            if media_url:
                media_id, failed = self._upload_media(headers, media_url, alt_text)
                if failed is not None:
                    return failed
                body["media"] = {"media_ids": [media_id]}
            resp, unknown = send_create(
                "X",
                lambda: requests.post(
                    self.TWEETS_URL, headers=headers, json=body, timeout=_HTTP_TIMEOUT
                ),
            )
            if unknown is not None:
                return unknown
            if resp.status_code in (200, 201):
                try:
                    tweet_id = (resp.json().get("data") or {}).get("id", "")
                except (ValueError, AttributeError) as e:
                    # Accepted but unreadable: the tweet probably exists — never re-post it.
                    return outcome_unknown_result("X", f"unreadable response ({e})")
                return PublishResult(
                    success=True,
                    platform_post_id=tweet_id,
                    platform_url=f"https://twitter.com/i/web/status/{tweet_id}",
                )
            if 200 <= resp.status_code < 300:
                # Accepted, but not the documented 200/201: the tweet may exist (BUGS #292).
                return outcome_unknown_result("X", f"unexpected HTTP {resp.status_code} on create")
            return self._failure(resp, "X rejected the post")
        except ImagePayloadError as e:
            return PublishResult(success=False, error=str(e))
        except Exception as e:  # noqa: BLE001 - surface any failure as a result
            logger.warning("Twitter publish failed: %s", e)
            return PublishResult(
                success=False, error=LinkedInPublisher._sentence("X publish failed", str(e))
            )


class FacebookPublisher(BasePublisher):
    """Post to a Facebook Page feed (POST /{page-id}/feed).

    `account_ref` must be the Page id and `access_token` a Page access token.
    """

    platform = "facebook"
    GRAPH = "https://graph.facebook.com/v19.0"

    def publish(
        self,
        content: str,
        media_url: Optional[str] = None,
        *,
        ai_generated: bool = False,
        alt_text: Optional[str] = None,
    ) -> PublishResult:
        import requests

        if not self.account_ref:
            return PublishResult(
                success=False,
                error="Facebook requires account_ref (the Page id) on the connected account.",
            )
        try:
            # A media_url posts a photo; otherwise a plain text status. Either way it is
            # one request that publishes the post, so it is the outcome-unknown create
            # (BUGS #319).
            if media_url:
                url = f"{self.GRAPH}/{self.account_ref}/photos"
                data = {"url": media_url, "caption": content, "access_token": self.access_token}
            else:
                url = f"{self.GRAPH}/{self.account_ref}/feed"
                data = {"message": content, "access_token": self.access_token}
            resp, unknown = send_create(
                "Facebook", lambda: requests.post(url, data=data, timeout=_HTTP_TIMEOUT)
            )
            if unknown is not None:
                return unknown
            if resp.status_code >= 400:
                return refused("Facebook Graph", resp)
            body, unknown = created_body("Facebook", resp)
            if unknown is not None:
                return unknown
            pid = body.get("post_id") or body.get("id") or ""
            return PublishResult(
                success=True,
                platform_post_id=pid,
                platform_url=f"https://www.facebook.com/{pid}",
            )
        except Exception as e:  # noqa: BLE001
            logger.warning("Facebook publish failed: %s", e)
            return PublishResult(success=False, error=str(e))


class InstagramPublisher(BasePublisher):
    """Publish an Instagram post via the two-step Graph content-publishing flow.

    `account_ref` must be the IG Business/Creator user id. Instagram requires
    media — a `media_url` (public image URL) is mandatory.
    """

    platform = "instagram"
    GRAPH = "https://graph.facebook.com/v19.0"

    def publish(
        self,
        content: str,
        media_url: Optional[str] = None,
        *,
        ai_generated: bool = False,
        alt_text: Optional[str] = None,
    ) -> PublishResult:
        import requests

        if not self.account_ref:
            return PublishResult(
                success=False, error="Instagram requires account_ref (the IG user id)."
            )
        if not media_url:
            return PublishResult(
                success=False,
                error="Instagram requires an image — attach a public media_url to the post.",
            )
        try:
            # 1) Create a media container. A container is unpublished and never visible
            # (Meta discards unused ones after 24h), so a failure here created no post and
            # stays an ordinary, retryable failure.
            create = requests.post(
                f"{self.GRAPH}/{self.account_ref}/media",
                data={
                    "image_url": media_url,
                    "caption": content,
                    "access_token": self.access_token,
                },
                timeout=_HTTP_TIMEOUT,
            )
            if create.status_code >= 400:
                return refused("Instagram container", create)
            creation_id = create.json().get("id")
            if not creation_id:
                return PublishResult(success=False, error="Instagram container returned no id")
            # 2) Publish the container: the step that makes the post public, so it is the
            # outcome-unknown create (BUGS #319).
            publish, unknown = send_create(
                "Instagram",
                lambda: requests.post(
                    f"{self.GRAPH}/{self.account_ref}/media_publish",
                    data={"creation_id": creation_id, "access_token": self.access_token},
                    timeout=_HTTP_TIMEOUT,
                ),
            )
            if unknown is not None:
                return unknown
            if publish.status_code >= 400:
                return refused("Instagram publish", publish)
            body, unknown = created_body("Instagram", publish)
            if unknown is not None:
                return unknown
            mid = body.get("id", "")
            return PublishResult(
                success=True,
                platform_post_id=mid,
                platform_url=f"https://www.instagram.com/p/{mid}",
            )
        except Exception as e:  # noqa: BLE001
            logger.warning("Instagram publish failed: %s", e)
            return PublishResult(success=False, error=str(e))


class TikTokPublisher(BasePublisher):
    """Publish a video to TikTok via the Content Posting API (PULL_FROM_URL).

    TikTok is video-only, so a `media_url` (public video URL) is mandatory.
    """

    platform = "tiktok"
    INIT = "https://open.tiktokapis.com/v2/post/publish/video/init/"

    def publish(
        self,
        content: str,
        media_url: Optional[str] = None,
        *,
        ai_generated: bool = False,
        alt_text: Optional[str] = None,
    ) -> PublishResult:
        import requests

        if not media_url:
            return PublishResult(
                success=False, error="TikTok requires a video — attach a public media_url."
            )
        try:
            # With PULL_FROM_URL this one init request is the create: TikTok pulls the
            # video and posts it with no further call from us, so it is outcome-unknown on
            # a timeout or 5xx (BUGS #319).
            resp, unknown = send_create(
                "TikTok",
                lambda: requests.post(
                    self.INIT,
                    headers={
                        "Authorization": f"Bearer {self.access_token}",
                        "Content-Type": "application/json; charset=UTF-8",
                    },
                    json={
                        "post_info": {
                            "title": content[:150],
                            "privacy_level": "SELF_ONLY",
                            # COMPLIANCE-01: TikTok's native "AI-generated" label.
                            "is_aigc": ai_generated,
                        },
                        "source_info": {"source": "PULL_FROM_URL", "video_url": media_url},
                    },
                    timeout=_HTTP_TIMEOUT,
                ),
            )
            if unknown is not None:
                return unknown
            if resp.status_code >= 400:
                return refused("TikTok", resp)
            body, unknown = created_body("TikTok", resp)
            if unknown is not None:
                return unknown
            publish_id = (body.get("data") or {}).get("publish_id", "")
            # Publishing is async on TikTok's side; we record the publish_id.
            return PublishResult(success=True, platform_post_id=publish_id, platform_url=None)
        except Exception as e:  # noqa: BLE001
            logger.warning("TikTok publish failed: %s", e)
            return PublishResult(success=False, error=str(e))


class YouTubePublisher(BasePublisher):
    """Upload a video to YouTube (Data API v3, resumable upload from a URL).

    YouTube is video-only, so a `media_url` (public video URL) is mandatory. The
    video bytes are streamed from media_url into a resumable upload session.
    """

    platform = "youtube"
    UPLOAD = "https://www.googleapis.com/upload/youtube/v3/videos"

    def publish(
        self,
        content: str,
        media_url: Optional[str] = None,
        *,
        ai_generated: bool = False,
        alt_text: Optional[str] = None,
    ) -> PublishResult:
        import json as _json

        import requests

        if not media_url:
            return PublishResult(
                success=False, error="YouTube requires a video — attach a public media_url."
            )
        try:
            title = (content.splitlines()[0] if content else "Untitled")[:95]
            metadata = {
                "snippet": {"title": title, "description": content},
                "status": {
                    "privacyStatus": "private",
                    # COMPLIANCE-01: YouTube's native altered/synthetic-content disclosure.
                    "containsSyntheticMedia": ai_generated,
                },
            }
            # 1) Open a resumable session. A session holds no video until the upload
            # completes, so a failure here created nothing and stays an ordinary,
            # retryable failure.
            init = requests.post(
                f"{self.UPLOAD}?uploadType=resumable&part=snippet,status",
                headers={
                    "Authorization": f"Bearer {self.access_token}",
                    "Content-Type": "application/json; charset=UTF-8",
                },
                data=_json.dumps(metadata),
                timeout=_HTTP_TIMEOUT,
            )
            if init.status_code >= 400:
                return refused("YouTube init", init)
            if "location" not in init.headers:
                return PublishResult(
                    success=False, error=f"YouTube init {init.status_code}: {init.text[:300]}"
                )
            session_url = init.headers["location"]
            # 2) Stream the source video into the session. media_url is
            # operator-supplied and fetched server-side here, so it goes through
            # the SSRF guard (rejects internal/loopback/link-local targets and
            # re-validates every redirect hop). session_url is LinkedIn/Google-
            # issued, not user input, so it is not guarded.
            with safe_stream_get(media_url, timeout=_HTTP_TIMEOUT) as src:
                src.raise_for_status()
                # The upload PUT is the create: YouTube makes the video when the last
                # byte lands, so a timeout or 5xx here is outcome-unknown (BUGS #319).
                # A source read failing mid-stream also lands here; it is reported as
                # unknown too, the safe side, since we can't tell it from a lost reply.
                up, unknown = send_create(
                    "YouTube",
                    lambda: requests.put(
                        session_url,
                        headers={"Content-Type": src.headers.get("Content-Type", "video/*")},
                        data=src.iter_content(chunk_size=1024 * 1024),
                        timeout=300,
                    ),
                )
            if unknown is not None:
                return unknown
            if up.status_code >= 400:
                return refused("YouTube upload", up)
            body, unknown = created_body("YouTube", up)
            if unknown is not None:
                return unknown
            vid = body.get("id", "")
            return PublishResult(
                success=True,
                platform_post_id=vid,
                platform_url=f"https://www.youtube.com/watch?v={vid}",
            )
        except Exception as e:  # noqa: BLE001
            logger.warning("YouTube publish failed: %s", e)
            return PublishResult(success=False, error=str(e))


class BlueskyPublisher(BasePublisher):
    """Bluesky text post via the AT Protocol (DIST-EXPAND).

    Bluesky uses app-password auth (not OAuth): the credential's ``account_ref`` is the
    handle/DID and ``access_token`` is an app password. Publish is two calls — exchange the
    app password for a session, then create a feed post. Credentials are connected via the
    manual ``POST /api/distribution/credentials`` endpoint (there is no OAuth flow)."""

    platform = "bluesky"

    _DEFAULT_HOST = "https://bsky.social"

    def _base(self) -> Optional[str]:
        # The AT Protocol service host, env-configurable so an instance whose accounts live
        # on another/self-hosted PDS can point at it (per-tenant deployment = one PDS per
        # instance). Exhaustive semantics:
        #   • TRULY UNSET (var absent)               → default bsky.social (the common case)
        #   • PRESENT-BUT-BLANK / not an http(s) URL → None, so publish() fails closed.
        # A blank value is a misconfiguration (templated-but-empty), NOT an opt-out — silently
        # defaulting it could publish to the wrong PDS with the wrong credentials. os.getenv
        # returns None only when the var is absent, so blank ("" / whitespace) is distinguished
        # from unset here. Scheme match is case-insensitive (URL schemes are, per RFC 3986) and
        # normalized to lowercase. Full per-handle DID discovery is a future enhancement.
        raw = os.getenv("BLUESKY_PDS_URL")
        if raw is None:
            return f"{self._DEFAULT_HOST}/xrpc"
        scheme, sep, rest = raw.strip().rstrip("/").partition("://")
        if sep != "://" or scheme.lower() not in ("http", "https") or not rest:
            return None
        return f"{scheme.lower()}://{rest}/xrpc"

    def _authenticate(self):
        """Open an AT Protocol session (createSession) without posting anything.

        Returns ``(session, None)`` on success — session is a dict with ``base``, ``handle``,
        ``jwt``, ``did`` — or ``(None, PublishResult)`` carrying the failure for the caller to
        return. Shared by :meth:`publish` and :meth:`verify` so both reject a bad host / missing
        handle / bad app password identically.
        """
        import requests

        base = self._base()
        if base is None:
            return None, PublishResult(
                success=False,
                error="BLUESKY_PDS_URL is set but is not a valid http(s) URL — fix the instance config",
            )
        handle = self.account_ref
        if not handle:
            return None, PublishResult(
                success=False,
                error="Bluesky requires the account handle (set account_ref on the credential)",
            )
        sess = requests.post(
            f"{base}/com.atproto.server.createSession",
            json={"identifier": handle, "password": self.access_token},
            timeout=_HTTP_TIMEOUT,
        )
        if sess.status_code >= 400:
            # 5xx / 429 = the PDS is unhealthy or rate-limiting us, not a bad credential →
            # transient. 4xx (401/400/403) = the handle/app password was rejected → definitive.
            transient = sess.status_code >= 500 or sess.status_code == 429
            return None, PublishResult(
                success=False,
                retryable=transient,
                error=f"Bluesky auth {sess.status_code}: {sess.text[:200]}",
            )
        sd = sess.json() or {}
        jwt, did = sd.get("accessJwt"), sd.get("did")
        if not jwt or not did:
            # A 2xx with no accessJwt/did is a broken contract (AT Protocol schema drift or a
            # bug), NOT a transient blip — retrying forever would just mask the defect. Raise so
            # it surfaces (verify → 500; publish → a recorded failure) rather than looking like
            # either bad input or a retryable outage. Log only the FIELD NAMES — a malformed
            # payload can still carry a live accessJwt/refreshJwt, so never log the values.
            logger.error(
                "Bluesky createSession returned 2xx but missing accessJwt/did (keys=%s)",
                sorted(sd.keys()) if isinstance(sd, dict) else type(sd).__name__,
            )
            raise ValueError("Bluesky createSession returned 2xx without accessJwt/did")
        return {"base": base, "handle": handle, "jwt": jwt, "did": did}, None

    def verify(self) -> PublishResult:
        """Authenticate the handle + app password (createSession) WITHOUT posting, so a bad
        credential is rejected at connect time rather than creating a false "connected" state
        that only fails at publish. No record is created.

        Only *known transport failures* (connection/DNS/timeout) are reported as retryable —
        the provider is down, not the input. Any other exception (JSON/parse, contract failure,
        an unexpected bug) is deliberately NOT caught here: it propagates so a broken verifier
        surfaces as a real error instead of masquerading as a transient outage.
        """
        import requests

        try:
            _session, err = self._authenticate()
            return err or PublishResult(success=True)
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
            logger.warning("Bluesky verify transport error: %s", e)
            return PublishResult(
                success=False, retryable=True, error=f"Bluesky verify network error: {e}"
            )

    def publish(
        self,
        content: str,
        media_url: Optional[str] = None,
        *,
        ai_generated: bool = False,
        alt_text: Optional[str] = None,
    ) -> PublishResult:
        import requests
        from datetime import datetime, timezone

        try:
            # Fetch (and shrink to Bluesky's blob cap) before any network call to the PDS.
            payload = fetch_image(media_url, platform="bluesky") if media_url else None
            session, err = self._authenticate()
            if err:
                return err
            base, handle, jwt, did = (
                session["base"],
                session["handle"],
                session["jwt"],
                session["did"],
            )
            created_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            record: dict = {"text": content, "createdAt": created_at}
            if payload is not None:
                up = requests.post(
                    f"{base}/com.atproto.repo.uploadBlob",
                    headers={"Authorization": f"Bearer {jwt}", "Content-Type": payload.mime},
                    data=payload.data,
                    timeout=_HTTP_TIMEOUT,
                )
                if up.status_code >= 400:
                    return PublishResult(
                        success=False,
                        retryable=up.status_code >= 500 or up.status_code == 429,
                        error=LinkedInPublisher._sentence(
                            f"Bluesky rejected the image upload (HTTP {up.status_code})",
                            (up.text or "").strip()[:300],
                        ),
                    )
                blob = (up.json() or {}).get("blob")
                if not blob:
                    return PublishResult(
                        success=False,
                        error="Bluesky accepted the image upload but returned no blob reference.",
                    )
                record["embed"] = {
                    "$type": "app.bsky.embed.images",
                    "images": [
                        {
                            "image": blob,
                            "alt": alt_text or "",
                            "aspectRatio": {"width": payload.width, "height": payload.height},
                        }
                    ],
                }
            rec, unknown = send_create(
                "Bluesky",
                lambda: requests.post(
                    f"{base}/com.atproto.repo.createRecord",
                    headers={
                        "Authorization": f"Bearer {jwt}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "repo": did,
                        "collection": "app.bsky.feed.post",
                        "record": record,
                    },
                    timeout=_HTTP_TIMEOUT,
                ),
            )
            if unknown is not None:
                return unknown
            if rec.status_code >= 400:
                return PublishResult(
                    success=False,
                    retryable=rec.status_code == 429,
                    error=f"Bluesky post {rec.status_code}: {rec.text[:300]}",
                )
            try:
                uri = (rec.json() or {}).get("uri", "")  # at://did/app.bsky.feed.post/<rkey>
            except (ValueError, AttributeError) as e:
                # Accepted but unreadable: the record probably exists — never re-post it.
                return outcome_unknown_result("Bluesky", f"unreadable response ({e})")
            rkey = uri.rsplit("/", 1)[-1] if uri else ""
            url = f"https://bsky.app/profile/{handle}/post/{rkey}" if rkey else None
            return PublishResult(success=True, platform_post_id=uri, platform_url=url)
        except ImagePayloadError as e:
            return PublishResult(success=False, error=str(e))
        except Exception as e:  # network / auth / parse
            logger.warning("Bluesky publish failed: %s", e)
            return PublishResult(success=False, error=str(e))


class ThreadsPublisher(BasePublisher):
    """Publish to Meta Threads via the two-step Graph content-publishing flow.

    `account_ref` must be the Threads user id and `access_token` a Threads user token.
    Text-only posts use `media_type=TEXT`; attaching a public `media_url` posts an image
    (`media_type=IMAGE`). Publishing is: create a media container, then publish it.
    """

    platform = "threads"
    GRAPH = "https://graph.threads.net/v1.0"

    def publish(
        self,
        content: str,
        media_url: Optional[str] = None,
        *,
        ai_generated: bool = False,
        alt_text: Optional[str] = None,
    ) -> PublishResult:
        import requests

        if not self.account_ref:
            return PublishResult(
                success=False, error="Threads requires account_ref (the Threads user id)."
            )
        try:
            # 1) Create a media container — TEXT by default, IMAGE when a media_url is given.
            container = {"text": content, "access_token": self.access_token}
            if media_url:
                container["media_type"] = "IMAGE"
                container["image_url"] = media_url
            else:
                container["media_type"] = "TEXT"
            # A container is unpublished and never visible, so a failure here created no
            # post and stays an ordinary, retryable failure.
            create = requests.post(
                f"{self.GRAPH}/{self.account_ref}/threads",
                data=container,
                timeout=_HTTP_TIMEOUT,
            )
            if create.status_code >= 400:
                return refused("Threads container", create)
            creation_id = (create.json() or {}).get("id")
            if not creation_id:
                return PublishResult(success=False, error="Threads container returned no id")
            # 2) Publish the container: the step that makes the post public, so it is the
            # outcome-unknown create (BUGS #319).
            publish, unknown = send_create(
                "Threads",
                lambda: requests.post(
                    f"{self.GRAPH}/{self.account_ref}/threads_publish",
                    data={"creation_id": creation_id, "access_token": self.access_token},
                    timeout=_HTTP_TIMEOUT,
                ),
            )
            if unknown is not None:
                return unknown
            if publish.status_code >= 400:
                return refused("Threads publish", publish)
            body, unknown = created_body("Threads", publish)
            if unknown is not None:
                return unknown
            return PublishResult(
                success=True, platform_post_id=body.get("id", ""), platform_url=None
            )
        except Exception as e:  # noqa: BLE001 - surface any failure as a result
            logger.warning("Threads publish failed: %s", e)
            return PublishResult(success=False, error=str(e))


class PinterestPublisher(BasePublisher):
    """Create a Pinterest pin via the v5 API (POST /v5/pins).

    `account_ref` must be the destination board id and `access_token` an OAuth token.
    Pinterest pins are image-first, so a public `media_url` (image URL) is mandatory.
    """

    platform = "pinterest"
    BASE_URL = "https://api.pinterest.com/v5"

    def publish(
        self,
        content: str,
        media_url: Optional[str] = None,
        *,
        ai_generated: bool = False,
        alt_text: Optional[str] = None,
    ) -> PublishResult:
        import requests

        if not self.account_ref:
            return PublishResult(
                success=False, error="Pinterest requires account_ref (the board id)."
            )
        if not media_url:
            return PublishResult(
                success=False,
                error="Pinterest requires an image — attach a public media_url to the post.",
            )
        try:
            # One request creates the public pin, so it is the outcome-unknown create
            # (BUGS #319).
            resp, unknown = send_create(
                "Pinterest",
                lambda: requests.post(
                    f"{self.BASE_URL}/pins",
                    headers={
                        "Authorization": f"Bearer {self.access_token}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "board_id": self.account_ref,
                        "description": content,
                        "media_source": {"source_type": "image_url", "url": media_url},
                    },
                    timeout=_HTTP_TIMEOUT,
                ),
            )
            if unknown is not None:
                return unknown
            if resp.status_code >= 400:
                return refused("Pinterest", resp)
            body, unknown = created_body("Pinterest", resp)
            if unknown is not None:
                return unknown
            pin_id = body.get("id", "")
            url = f"https://www.pinterest.com/pin/{pin_id}/" if pin_id else None
            return PublishResult(success=True, platform_post_id=pin_id, platform_url=url)
        except Exception as e:  # noqa: BLE001
            logger.warning("Pinterest publish failed: %s", e)
            return PublishResult(success=False, error=str(e))


# Real publishers wired here as they're implemented. A platform absent from this
# map falls through to NotImplementedPublisher (fail-closed).
_REAL_PUBLISHERS = {
    "linkedin": LinkedInPublisher,
    "twitter": TwitterPublisher,
    "facebook": FacebookPublisher,
    "instagram": InstagramPublisher,
    "tiktok": TikTokPublisher,
    "youtube": YouTubePublisher,
    "bluesky": BlueskyPublisher,
    "threads": ThreadsPublisher,
    "pinterest": PinterestPublisher,
}


def get_publisher(
    platform: str, access_token: str, account_ref: Optional[str] = None
) -> BasePublisher:
    """Resolve the publisher for a platform.

    Order: explicit dry-run / 'stub' platform → StubPublisher; a platform with a
    real implementation → that publisher; otherwise a fail-closed
    NotImplementedPublisher.
    """
    if platform == "stub" or dry_run_enabled():
        return StubPublisher(access_token=access_token, account_ref=account_ref)
    impl = _REAL_PUBLISHERS.get(platform)
    if impl:
        return impl(access_token=access_token, account_ref=account_ref)
    return NotImplementedPublisher(platform, access_token=access_token, account_ref=account_ref)
