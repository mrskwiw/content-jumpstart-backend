"""Distribution pre-publish compliance gate (_gate_compliance).

The gate rejects content the platform API would hard-reject (api_only mode: char
ceiling + hashtag over-cap; word counts are advisory) at schedule time, so it fails
fast with a ValueError (-> 400) instead of a silent worker failure at publish time.
"""

import pytest

from backend.services.distribution.orchestrator import _gate_compliance


def test_oversized_tweet_is_rejected():
    with pytest.raises(ValueError, match="over the|API limit|limits"):
        _gate_compliance("twitter", "x " * 200)  # 400 chars > 280


def test_short_tweet_is_allowed():
    # Deliberately short — must NOT be blocked (word floor is advisory in api_only).
    _gate_compliance("twitter", "Ship boring copy. It converts.")


def test_long_linkedin_post_is_allowed():
    # ~1900 chars: over LinkedIn's quality ceiling but under the real API limit, so
    # the gate must not block it (only Twitter has a listed API char limit).
    _gate_compliance("linkedin", "word " * 380)


def test_linkedin_length_is_measured_after_escaping():
    """BUGS #294: LinkedIn receives the escaped commentary (every reserved char gains a
    backslash), so 1,600 parentheses (1,600 chars raw) are 3,200 chars on the wire."""
    plain = "word " * 580  # 2,900 chars, no escapes: fine
    _gate_compliance("linkedin", plain)
    with pytest.raises(ValueError, match="3000"):
        _gate_compliance("linkedin", "(" * 1600)


def test_excess_hashtags_rejected():
    with pytest.raises(ValueError):
        _gate_compliance("linkedin", "word " * 240 + " #a #b #c #d #e")


def test_unknown_platform_is_skipped():
    # instagram/tiktok/youtube/stub have no compliance spec -> nothing to gate.
    _gate_compliance("instagram", "x " * 5000)
    _gate_compliance("stub", "x " * 5000)


def test_valid_tweet_is_allowed():
    _gate_compliance("twitter", "A specific, punchy take on shipping boring copy that converts.")


def test_empty_content_is_rejected():
    # Every publisher sends a text-only request, so empty content is always rejected
    # (no media-only path exists yet — Decision #205).
    for text in ("", "   ", "\n\t"):
        with pytest.raises(ValueError, match="empty"):
            _gate_compliance("twitter", text)


# ── MEDIA-FOLLOWUPS Task 7: image guard ──────────────────────────────────────


def _image_post():
    from types import SimpleNamespace

    return SimpleNamespace(post_format="image")


@pytest.mark.parametrize("platform", ["linkedin", "twitter", "bluesky"])
def test_image_post_allowed_on_linkedin_twitter_bluesky(platform):
    from backend.services.distribution.orchestrator import IMAGE_PLATFORMS, _check_image_post

    assert platform in IMAGE_PLATFORMS
    _check_image_post(_image_post(), platform, "https://example.com/a.png")  # no raise


@pytest.mark.parametrize("platform", ["tiktok", "youtube"])
def test_image_post_still_refused_on_tiktok_youtube(platform):
    from backend.services.distribution.orchestrator import _check_image_post

    with pytest.raises(ValueError) as e:
        _check_image_post(_image_post(), platform, "https://example.com/a.png")
    assert str(e.value) == (
        f"{platform.capitalize()} can't publish an image post here yet; "
        "use Facebook, Instagram, Threads, Pinterest, LinkedIn, X or Bluesky"
    )


def test_text_post_with_visual_carries_media_to_linkedin(db_session):
    from datetime import datetime, timedelta, timezone

    from backend.models import Client, Project, User
    from backend.models.media import MediaAsset
    from backend.models.post import Post
    from backend.services.distribution import orchestrator as dist

    db_session.add(User(id="u7", email="u7@example.com", hashed_password="x", is_active=True))
    db_session.add(Client(id="cl7", user_id="u7", name="Acme"))
    db_session.add(
        Project(id="pr7", user_id="u7", client_id="cl7", name="P", templates=[], status="draft")
    )
    db_session.add(MediaAsset(id="ma7", user_id="u7", job_id="j7", kind="image", url="k/a.png"))
    db_session.add(
        Post(id="p7", project_id="pr7", run_id="r7", content="hello", media_asset_id="ma7")
    )
    db_session.commit()
    sp = dist.schedule_post(
        db_session,
        "u7",
        "linkedin",
        "hello",
        datetime.now(timezone.utc) + timedelta(days=1),
        post_id="p7",
    )
    assert sp.media_url == "media-asset://ma7"
