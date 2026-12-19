"""Alt text for post visuals (MEDIA-FOLLOWUPS A).

The default alt text is the first sentence of the image prompt with generator
style words removed, so a screen-reader user hears what the picture shows rather
than how it was rendered.
"""

import re
from typing import Optional

MAX_ALT_TEXT_CHARS = 1000  # the X limit; LinkedIn allows more

STYLE_WORDS = (
    "photorealistic",
    "hyperrealistic",
    "4k",
    "8k",
    "35mm",
    "50mm",
    "85mm",
    "cinematic lighting",
    "studio lighting",
    "bokeh",
    "high detail",
    "highly detailed",
    "ultra detailed",
    "octane render",
    "unreal engine",
    "trending on artstation",
    "sharp focus",
    "depth of field",
)

_SENTENCE_END = re.compile(r"\.\s|\.$|[!?]")
_STYLE_RE = re.compile(
    r"(?<!\w)(?:" + "|".join(re.escape(w) for w in STYLE_WORDS) + r")(?!\w)",
    re.IGNORECASE,
)


def alt_text_from_prompt(prompt: Optional[str]) -> str:
    """Derive alt text from an image prompt.

    Takes the first sentence (split on ". ", ".\\n", "!" or "?"), removes the
    words in ``STYLE_WORDS`` case-insensitively plus stray commas and double
    spaces, and caps the result at 1,000 characters. Returns "" for empty input.
    """
    if not prompt or not prompt.strip():
        return ""
    text = prompt.strip()
    match = _SENTENCE_END.search(text)
    if match:
        text = text[: match.start()]
    text = _STYLE_RE.sub(" ", text)
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"(?:\s*,)+", ",", text)  # collapse runs of commas
    text = re.sub(r"\s+,", ",", text)
    text = text.strip(" ,")
    return text[:MAX_ALT_TEXT_CHARS]
