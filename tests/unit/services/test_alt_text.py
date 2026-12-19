"""MEDIA-FOLLOWUPS A: alt text derived from an image prompt."""

from backend.services.media.alt_text import STYLE_WORDS, alt_text_from_prompt


def test_alt_text_first_sentence_and_style_words_stripped():
    out = alt_text_from_prompt("A barista pouring latte art, photorealistic, 35mm. Warm tones.")
    assert out == "A barista pouring latte art"


def test_alt_text_caps_at_1000():
    assert len(alt_text_from_prompt("word " * 600)) == 1000


def test_alt_text_empty():
    assert alt_text_from_prompt(None) == ""
    assert alt_text_from_prompt("") == ""
    assert alt_text_from_prompt("   ") == ""


def test_style_words_removed_case_insensitively_and_split_on_bang_question():
    assert alt_text_from_prompt("A dog, Cinematic Lighting, BOKEH! More.") == "A dog"
    assert alt_text_from_prompt("Who is there? Nobody") == "Who is there"
    assert "4k" in STYLE_WORDS
