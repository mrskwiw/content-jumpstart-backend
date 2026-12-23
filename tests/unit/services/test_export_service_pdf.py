"""PDF deliverable generation (Bug #298).

format="pdf" used to fall through to the TXT generator, so the ".pdf" was UTF-8
text with raw Markdown. These tests assert a real PDF is produced and that the
Markdown syntax is rendered, not echoed.

reportlab cannot read PDFs and no extractor (pypdf etc.) is a dependency, so the
tests disable page compression (``rl_config.pageCompression = 0``). Text is drawn
with embedded TrueType subset fonts (DejaVu Sans + Noto Emoji, Bug #318), so the
``Tj`` strings are glyph codes; ``_pdf_text`` decodes them through each font's
``ToUnicode`` CMap to recover the real characters.
"""

import asyncio
import re
import threading
import time
from unittest.mock import MagicMock

import pytest
from reportlab import rl_config

from backend.services import export_service
from backend.services.export_service import generate_export_file


@pytest.fixture(autouse=True)
def _uncompressed_pdf(monkeypatch):
    monkeypatch.setattr(rl_config, "pageCompression", 0)


def _client():
    c = MagicMock()
    c.name = "Pdf Test Co"
    c.id = "client-pdf"
    return c


def _project():
    p = MagicMock()
    p.name = "Pdf Project"
    p.id = "proj-pdf"
    return p


def _post(content="Hello **bold** world", platform="linkedin"):
    p = MagicMock()
    p.content = content
    p.target_platform = platform
    p.template_name = "Story"
    p.word_count = 3
    p.has_cta = True
    p.readability_score = None
    p.twitter_share_copy = None
    p.ai_draft_content = None
    p.post_format = "text"
    return p


def _cmap_for(data: bytes, font_obj_body: bytes) -> dict:
    """Map glyph code -> text for one font dict via its /ToUnicode CMap."""
    ref = re.search(rb"/ToUnicode (\d+) 0 R", font_obj_body)
    if not ref:
        return {}
    cmap = re.search(rb"\n" + ref.group(1) + rb" 0 obj.*?endobj", data, re.S).group(0)
    out = {}
    for code, uni in re.findall(rb"<([0-9A-Fa-f]{2})> <([0-9A-Fa-f]{4,6})>", cmap):
        out[int(code, 16)] = chr(int(uni, 16))  # reportlab writes the raw code point
    return out


def _pdf_text(data: bytes) -> str:
    """Decode every string drawn by the (uncompressed) page content streams."""
    cmaps = {}
    for m in re.finditer(rb"<<[^>]*?/Name /(F\d+\+\d+)[^>]*?>>", data, re.S):
        cmaps[m.group(1)] = _cmap_for(data, m.group(0))
    out = []
    font = None
    for tok in re.finditer(rb"/(F\d+(?:\+\d+)?) [\d.]+ Tf|\(((?:[^()\\]|\\.)*)\)\s*Tj", data):
        if tok.group(1):
            font = tok.group(1)
            continue
        raw = re.sub(
            rb"\\(\d{1,3}|.)",
            lambda e: (bytes([int(e.group(1), 8)]) if e.group(1).isdigit() else e.group(1)),
            tok.group(2),
        )
        cmap = cmaps.get(font)
        out.append("".join(cmap.get(b, "\ufffd") for b in raw) if cmap else raw.decode("latin-1"))
    return "".join(out)


def _base_fonts(data: bytes) -> list:
    return [m.decode() for m in re.findall(rb"/BaseFont /(?:[A-Z]{6}\+)?([\w-]+)", data)]


def test_research_report_pdf_is_real_pdf_without_raw_markdown(monkeypatch):
    monkeypatch.setattr(
        export_service,
        "_generate_research_section",
        lambda *a, **k: {
            "voice": [
                "### Voice Analysis",
                "",
                "**Tone:** confident and warm",
                "- Short sentences",
                "- Concrete examples",
                "",
                "| Metric | Value |",
                "|--------|-------|",
                "| Clarity | High |",
            ]
        },
    )
    path, size = asyncio.run(
        generate_export_file(
            posts=[],
            client=_client(),
            project=_project(),
            format="pdf",
            relative_path="Pdf Test Co/report_298.pdf",
            include_research=True,
            is_research_only=True,
            db=MagicMock(),
        )
    )
    try:
        data = path.read_bytes()
        assert path.suffix == ".pdf"
        assert data.startswith(b"%PDF")
        assert size == len(data)  # reported size is the real generated file
        assert size == path.stat().st_size
        text = _pdf_text(data)
        for expected in ("Research Report", "Pdf Test Co", "Voice Analysis", "confident and warm"):
            assert expected in text
        # Markdown syntax rendered, not echoed.
        assert "**" not in text
        assert "###" not in text
        assert "|--" not in text
        assert "=====" not in text
    finally:
        path.unlink(missing_ok=True)


def test_standard_deliverable_pdf_renders_posts():
    path, size = asyncio.run(
        generate_export_file(
            posts=[_post()],
            client=_client(),
            project=_project(),
            format="pdf",
            relative_path="Pdf Test Co/deliverable_298.pdf",
        )
    )
    try:
        data = path.read_bytes()
        assert data.startswith(b"%PDF")
        assert size == len(data)
        text = _pdf_text(data)
        assert "30-Day Content Jumpstart Deliverable" in text
        assert "bold" in text and "**" not in text
        assert "&lt;" not in text  # markup escaping must not leak
    finally:
        path.unlink(missing_ok=True)


def test_pdf_survives_markup_and_emoji_in_content():
    path, _ = asyncio.run(
        generate_export_file(
            posts=[_post(content="Use <b> & <i> tags \u2705 and \u201csmart quotes\u201d")],
            client=_client(),
            project=_project(),
            format="pdf",
            relative_path="Pdf Test Co/escape_298.pdf",
        )
    )
    try:
        assert path.read_bytes().startswith(b"%PDF")
    finally:
        path.unlink(missing_ok=True)


def test_pdf_survives_misnested_emphasis():
    """`**a *b** c*` yields misnested <b>/<i>; the export must degrade, not 500."""
    path, _ = asyncio.run(
        generate_export_file(
            posts=[_post(content="Start **a *b** c* end SKU A*B https://x.test/a*b")],
            client=_client(),
            project=_project(),
            format="pdf",
            relative_path="Pdf Test Co/misnest_298.pdf",
        )
    )
    try:
        data = path.read_bytes()
        assert data.startswith(b"%PDF")
        text = _pdf_text(data)
        assert "Start" in text and "end" in text
        assert "<b>" not in text and "<i>" not in text
        assert "SKU A*B" in text and "https://x.test/a*b" in text  # literals preserved
    finally:
        path.unlink(missing_ok=True)


def _export(content: str, name: str) -> bytes:
    path, _ = asyncio.run(
        generate_export_file(
            posts=[_post(content=content)],
            client=_client(),
            project=_project(),
            format="pdf",
            relative_path=f"Pdf Test Co/{name}.pdf",
        )
    )
    try:
        return path.read_bytes()
    finally:
        path.unlink(missing_ok=True)


def test_pdf_embeds_unicode_fonts_and_keeps_characters():
    """Bug #318: emoji / Cyrillic / accents used to become '?' (Helvetica is WinAnsi)."""
    data = _export(
        "\U0001f680 Launch \u2705 \u041f\u0440\u0438\u0432\u0435\u0442 caf\u00e9", "uni_318"
    )
    fonts = _base_fonts(data)
    assert "DejaVuSans" in fonts
    assert any(f.startswith("NotoEmoji") for f in fonts)
    text = _pdf_text(data)
    for expected in (
        "\U0001f680 Launch",
        "\u2705",
        "\u041f\u0440\u0438\u0432\u0435\u0442",
        "caf\u00e9",
    ):
        assert expected in text
    assert "?" not in text and "\ufffd" not in text
    assert "Launch \u2705" in text  # the real check mark, not the old "Yes" replacement


def test_pdf_bold_markup_uses_embedded_bold_face():
    data = _export("plain **\u0436\u0438\u0440\u043d\u044b\u0439** text", "bold_318")
    assert "DejaVuSans-Bold" in _base_fonts(data)
    assert "\u0436\u0438\u0440\u043d\u044b\u0439" in _pdf_text(data)


def test_pdf_strips_zwj_and_variation_selectors_instead_of_boxes():
    data = _export("a\u2764\ufe0f b \U0001f468\u200d\U0001f4bb c", "zwj_318")
    text = _pdf_text(data)
    assert "\ufe0f" not in text and "\u200d" not in text
    assert "\u2764" in text and "\U0001f468" in text and "\U0001f4bb" in text


def test_pdf_misnested_markup_fallback_keeps_emoji_font():
    data = _export("Start **a *b** c* \U0001f680 end \u041f", "misnest_emoji_318")
    text = _pdf_text(data)
    assert "Start" in text and "end" in text
    assert "\U0001f680" in text and "\u041f" in text
    assert any(f.startswith("NotoEmoji") for f in _base_fonts(data))


def test_pdf_cjk_is_a_documented_limitation_not_a_crash():
    data = _export("\u65e5\u672c\u8a9e mixed", "cjk_318")
    assert data.startswith(b"%PDF")
    assert "mixed" in _pdf_text(data)


def test_inline_markup_wraps_only_emoji_runs():
    inline = export_service._pdf_inline("caf\u00e9 \U0001f680\u2705 \u2192 **x**")
    assert '<font name="NotoEmoji">\U0001f680\u2705</font>' in inline
    assert "caf\u00e9" in inline and "\u2192" in inline  # DejaVu has these: no wrapping
    assert "?" not in inline
    assert "<b>x</b>" in inline
    plain = export_service._pdf_plain("\U0001f680 ok")
    assert plain.startswith('<font name="NotoEmoji">\U0001f680</font>')


def test_concurrent_first_use_registers_fonts_once(monkeypatch):
    """Review finding (Bug #318): concurrent first exports must not double-register fonts."""
    from reportlab.pdfbase import pdfmetrics, ttfonts

    registered: list = []
    real_register = pdfmetrics.registerFont
    real_ttfont = ttfonts.TTFont

    def counting_register(font):
        registered.append(font.fontName)
        real_register(font)

    def slow_ttfont(*args, **kwargs):
        time.sleep(0.05)  # widen the first-use race window
        return real_ttfont(*args, **kwargs)

    monkeypatch.setattr(pdfmetrics, "registerFont", counting_register)
    monkeypatch.setattr(ttfonts, "TTFont", slow_ttfont)
    monkeypatch.setattr(export_service, "_pdf_glyph_sets", None)

    n = 8
    barrier = threading.Barrier(n)
    results: list = []
    errors: list = []

    def worker() -> None:
        try:
            barrier.wait()
            results.append(export_service._pdf_register_fonts())
        except Exception as exc:  # pragma: no cover - surfaced by the assert below
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    assert sorted(registered) == ["DejaVuSans", "DejaVuSans-Bold", "NotoEmoji"]
    assert len(results) == n
    assert all(r is results[0] for r in results)  # one cached glyph-set tuple


def test_pdf_keeps_zwnj_but_strips_zwj_and_selectors():
    """ZWNJ is meaningful in some scripts; only ZWJ, word joiner and selectors are dropped."""
    assert export_service._pdf_safe_text("a\u200cb") == "a\u200cb"
    assert export_service._pdf_safe_text("a\u200db\ufe0f\u2060") == "ab"


def _drawn_strings(data: bytes) -> list:
    """Every string drawn by a Tj operator, raw (code blocks are ASCII Courier)."""
    return [
        re.sub(rb"\\(.)", rb"\1", m.group(1)).decode("latin-1")
        for m in re.finditer(rb"\(((?:[^()\\]|\\.)*)\)\s*Tj", data)
    ]


def test_pdf_code_block_wraps_long_lines_instead_of_clipping():
    """Final review C2a: a 300-char JSON-LD line used to run off the right edge."""
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.pdfbase.pdfmetrics import stringWidth

    payload = (
        '{"@context":"https://schema.org","@type":"Article","headline":"'
        + "A" * 120
        + '","author":{"@type":"Person","name":"'
        + "B" * 60
        + '"},"datePublished":"2026-12-20"}'
    )
    assert len(payload) >= 250
    md = "# Schema\n\n```html\n<script>" + payload + "</script>\n```\n"
    data = export_service._markdown_to_pdf_bytes(md, "code_wrap")

    drawn = _drawn_strings(data)
    # All the text is present, in order, once the wrap points are joined back up.
    assert payload in "".join(drawn)
    # And no drawn code line is wider than the code block's frame.
    frame = 8.5 * inch - 2 * inch - getSampleStyleSheet()["Code"].leftIndent
    code_lines = [s for s in drawn if '"' in s or "<script>" in s]
    assert code_lines
    assert max(stringWidth(s, "Courier", 8) for s in code_lines) <= frame
