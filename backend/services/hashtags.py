"""The one hashtag tokenizer (final review M1).

Shared by the pre-publish compliance gate (``platform_compliance.count_hashtags``) and
the LinkedIn publisher (``publishers.escape_little_text``), so the gate never refuses
a post over tags the publisher would send as plain text, and vice versa.

A hashtag is a ``#`` not preceded by a word character, followed by a body of letters,
digits, underscore and combining marks that contains at least one letter (``#1`` /
``#2026`` / ``&#39;`` are not tags, BUGS #294). A ``#`` inside a URL token is a
fragment, never a tag.
"""

from __future__ import annotations

import re
import unicodedata
from typing import List, Tuple

#: A candidate hashtag start: ``#`` not preceded by a word character.
_HASHTAG_START = re.compile(r"(?<!\w)#")

#: A URL token; a ``#`` inside one is a fragment, never a hashtag. Covers ``https://``,
#: ``www.`` and scheme-less ``host.tld/path`` forms.
URL_RE = re.compile(
    r"(?:https?://|www\.)\S+|(?<![\w@.-])(?:[a-z0-9-]+\.)+[a-z]{2,}/\S*", re.IGNORECASE
)


def tag_end(text: str, start: int) -> int:
    """Index just past the hashtag body beginning at ``start``.

    The body is letters, digits, underscore and combining marks (Devanagari vowel signs,
    a decomposed accent), which ``\\w`` alone would cut short.
    """
    end = start
    while end < len(text):
        ch = text[end]
        if ch == "_" or ch.isalnum() or unicodedata.category(ch).startswith("M"):
            end += 1
        else:
            break
    return end


def hashtag_spans(text: str) -> List[Tuple[int, int]]:
    """``(start, end)`` of every hashtag in ``text``; ``start`` is the ``#``'s index."""
    urls = [(m.start(), m.end()) for m in URL_RE.finditer(text)]
    spans: List[Tuple[int, int]] = []
    pos = 0
    for m in _HASHTAG_START.finditer(text):
        if m.start() < pos or any(a <= m.start() < b for a, b in urls):
            continue
        end = tag_end(text, m.end())
        if not any(c.isalpha() for c in text[m.end() : end]):
            continue
        spans.append((m.start(), end))
        pos = end
    return spans
