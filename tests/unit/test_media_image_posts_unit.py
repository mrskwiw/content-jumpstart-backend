"""MEDIA-WIZARD-02: edge cases of the image-posts service that need no HTTP."""

import pytest

from backend.services.media import image_posts
from backend.services.media.visuals import VisualsError


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "no json here",
        "{not json}",
        '["a list"]',
        '{"posts": "not a list"}',
    ],
)
def test_parse_refuses_unreadable_answers(raw):
    with pytest.raises(VisualsError) as e:
        image_posts._parse(raw)
    assert e.value.status_code == 502


def test_parse_skips_junk_entries_and_trims():
    raw = 'Sure!\n```json\n{"posts": ["junk", {"prompt": "  p  ", "caption": "  c  "}, {}]}\n```'
    assert image_posts._parse(raw) == [
        {"prompt": "p", "caption": "c"},
        {"prompt": "", "caption": ""},
    ]


def test_parse_caps_caption_length():
    raw = '{"posts": [{"prompt": "p", "caption": "' + "x" * 400 + '"}]}'
    assert len(image_posts._parse(raw)[0]["caption"]) == image_posts.MAX_CAPTION_CHARS


def test_clean_topics_drops_blanks():
    assert image_posts._clean_topics(["  ", "", None, " harbours "]) == ["harbours"]
    assert image_posts._clean_topics(None) == []


def test_fallback_prompt_cycles_topics():
    assert "a" in image_posts._fallback_prompt(2, ["a", "b"])
    assert "everyday work" in image_posts._fallback_prompt(0, [])


def test_estimate_and_caption_rate():
    assert image_posts.caption_credits() == 5
    assert image_posts.estimate(3, False) == {
        "image_posts": 3,
        "caption_credits": 0,
        "image_credits": 30,
    }


@pytest.mark.parametrize("count", [0, 31])
def test_service_refuses_out_of_range_counts(count, monkeypatch):
    monkeypatch.setenv("MEDIA_DRY_RUN", "true")
    with pytest.raises(VisualsError) as e:
        image_posts.create_image_posts(None, object(), "p", count, False)
    assert e.value.status_code == 400
