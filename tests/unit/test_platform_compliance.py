"""Pre-publish platform compliance gate."""

from backend.services.platform_compliance import check_compliance, count_hashtags
from src.models.client_brief import Platform


def test_count_hashtags_word_boundary():
    assert count_hashtags("hello #ai and #growth-hacking") == 2
    assert count_hashtags("no tags here") == 0
    assert count_hashtags("email a#b is not a tag") == 0


def test_twitter_over_280_is_hard_fail():
    text = "x " * 200  # 400 chars
    r = check_compliance(text, Platform.TWITTER)
    assert r.publishable is False
    assert any("hard limit of 280" in v for v in r.hard)


def test_twitter_below_word_floor_is_hard_fail():
    # 5 words — under Twitter's min_words floor (8); the repo validator fails this.
    r = check_compliance("Ship boring copy. It converts.", Platform.TWITTER)
    assert r.publishable is False
    assert any("below twitter minimum" in v for v in r.hard)


def test_below_optimal_but_valid_is_warning_not_block():
    # 10 words: within [min 8, max 50] but below optimal 12 -> warning, publishable.
    r = check_compliance("one two three four five six seven eight nine ten", Platform.TWITTER)
    assert r.publishable is True
    assert r.hard == []
    assert any("outside optimal" in w for w in r.warnings)


def test_count_hashtags_requires_a_letter():
    # Same rule as the publisher (_with_hashtags): "#1" / "#2026" are not hashtags.
    assert count_hashtags("rank #1 in 2026, issue #2026") == 0
    assert count_hashtags("#1 #ai #2026x #_") == 2


def test_too_many_hashtags_hard_fail_on_linkedin():
    # LinkedIn policy max is 3
    body = "word " * 240 + "#a #b #c #d #e"
    r = check_compliance(body, Platform.LINKEDIN)
    assert r.hashtag_count == 5
    assert r.publishable is False
    assert any("exceeds linkedin max of 3" in v for v in r.hard)


def test_hashtags_on_disabled_platform_warns_not_blocks():
    body = "word " * 60 + "#promo"
    r = check_compliance(body, Platform.FACEBOOK)
    assert r.publishable is True
    assert any("should not use hashtags" in w for w in r.warnings)


def test_clean_linkedin_post_publishable_no_hard():
    body = "word " * 240 + "#industry #niche #brand"
    r = check_compliance(body, Platform.LINKEDIN)
    assert r.publishable is True
    assert r.hard == []
    assert r.hashtag_count == 3


def test_api_only_demotes_word_floor_to_warning():
    # 5-word tweet: hard-fails normally, but api_only lets it publish (word count
    # is not an API rejection) — surfaced as a warning instead.
    strict = check_compliance("Ship boring copy. It converts.", Platform.TWITTER)
    api = check_compliance("Ship boring copy. It converts.", Platform.TWITTER, api_only=True)
    assert strict.publishable is False
    assert api.publishable is True
    assert any("below twitter minimum" in w for w in api.warnings)
    assert api.hard == []


def test_api_only_still_hard_fails_char_ceiling():
    # The char ceiling is a real API limit — api_only must NOT relax it.
    text = "x " * 200  # 400 chars, > 280
    api = check_compliance(text, Platform.TWITTER, api_only=True)
    assert api.publishable is False
    assert any("API limit of 280" in v for v in api.hard)


def test_empty_content_is_never_publishable():
    for text in ("", "   ", "\n\t "):
        for api_only in (False, True):
            r = check_compliance(text, Platform.TWITTER, api_only=api_only)
            assert r.publishable is False
            assert any("empty content" in v for v in r.hard)


def test_api_only_does_not_char_gate_linkedin():
    # LinkedIn's spec max_chars (1800) is a QUALITY ceiling, not the API limit
    # (~3000). api_only must not block a long LinkedIn post on chars — only Twitter
    # has a listed API char limit. Strict mode still blocks it.
    long_li = "word " * 380  # ~1900 chars, 380 words
    strict = check_compliance(long_li, Platform.LINKEDIN)
    api = check_compliance(long_li, Platform.LINKEDIN, api_only=True)
    assert strict.publishable is False  # char > 1800 hard in QA context
    assert api.publishable is True  # not char-gated in api_only
    assert api.hard == []


def test_api_only_still_hard_fails_hashtag_over_cap():
    body = "word " * 240 + "#a #b #c #d #e"  # 5 tags > LinkedIn max 3
    api = check_compliance(body, Platform.LINKEDIN, api_only=True)
    assert api.publishable is False
    assert any("exceeds linkedin max of 3" in v for v in api.hard)


def test_report_reports_counts():
    r = check_compliance("hello world #x", Platform.TWITTER)
    assert r.char_count == len("hello world #x")
    assert r.word_count == 3
    assert r.hashtag_count == 1
    assert r.platform == "twitter"


def test_count_hashtags_matches_what_the_publisher_sends():
    """Final review M1: the counter and the LinkedIn publisher share one tokenizer, so a
    URL fragment is never counted as a tag the publisher would send as text."""
    from backend.services.distribution.publishers import escape_little_text

    samples = [
        "docs at example.com/#setup and #ai",
        "see https://x.com/a/#frag #growth",
        "www.site.io/#top #one #two",
        "rank #1, &#39; and #नमस्ते",
        "#a#b C# issue#4 #_x",
    ]
    for text in samples:
        sent = escape_little_text(text).count("{hashtag|")
        assert count_hashtags(text) == sent, text
    assert count_hashtags("docs at example.com/#setup and #ai") == 1
