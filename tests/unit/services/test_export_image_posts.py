"""MEDIA-WIZARD-02: exports know image posts.

TXT/MD say "Format: Image post" and whether an image is chosen; CSV gains trailing
``format`` and ``image_asset_id`` columns; DOCX embeds the chosen image when storage
returns its bytes and notes it otherwise.
"""

import asyncio
import csv
import io
import struct
import zlib
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from backend.services import export_service
from backend.services.export_service import generate_export_file


def _png() -> bytes:
    """A valid 1x1 PNG, so python-docx can read its size."""

    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    raw = b"\x00\xff\x00\x00"
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def _client():
    c = MagicMock()
    c.name = "Acme Co"
    c.id = "client-1"
    return c


def _project():
    p = MagicMock()
    p.name = "Spring"
    p.id = "proj-1"
    p.client_id = "client-1"
    return p


def _post(content, fmt=None, asset=None):
    return SimpleNamespace(
        id=f"p-{content[:5]}",
        content=content,
        target_platform="instagram",
        template_name="Image post" if fmt == "image" else "Story",
        word_count=len(content.split()),
        has_cta=False,
        readability_score=None,
        twitter_share_copy=None,
        ai_draft_content=None,
        post_format=fmt,
        media_asset_id=asset,
    )


def _export(posts, fmt, name, db=None):
    path, _ = asyncio.run(
        generate_export_file(
            posts=posts,
            client=_client(),
            project=_project(),
            format=fmt,
            relative_path=f"Acme Co/{name}",
            db=db,
        )
    )
    return path


POSTS = [
    _post("A text post."),
    _post("Harbour at dawn #sea", fmt="image", asset="asset-1"),
    _post("", fmt="image"),
]


@pytest.mark.parametrize("fmt,ext", [("txt", "txt"), ("md", "md")])
def test_text_exports_mark_image_posts(fmt, ext):
    path = _export(POSTS, fmt, f"img.{ext}")
    try:
        text = path.read_text(encoding="utf-8")
        assert text.count("Image post") >= 2
        assert "Image: chosen" in text
        assert "Image: not chosen yet" in text
        assert "No caption" in text
    finally:
        path.unlink(missing_ok=True)


def test_csv_gains_format_and_asset_columns():
    path = _export(POSTS, "csv", "img.csv")
    try:
        rows = list(csv.DictReader(io.StringIO(path.read_text(encoding="utf-8"))))
        assert [r["format"] for r in rows] == ["text", "image", "image"]
        assert [r["image_asset_id"] for r in rows] == ["", "asset-1", ""]
    finally:
        path.unlink(missing_ok=True)


def _docx_text(path):
    from docx import Document

    doc = Document(str(path))
    return "\n".join(p.text for p in doc.paragraphs), doc


def test_docx_embeds_the_chosen_image(monkeypatch):
    monkeypatch.setattr(export_service, "_image_bytes", lambda db, post: _png())
    path = _export(POSTS[1:2], "docx", "img.docx", db=MagicMock())
    try:
        text, doc = _docx_text(path)
        assert "Image post" in text
        assert len(doc.inline_shapes) == 1
    finally:
        path.unlink(missing_ok=True)


def test_docx_notes_an_image_it_cannot_embed(monkeypatch):
    monkeypatch.setattr(export_service, "_image_bytes", lambda db, post: None)
    path = _export(POSTS[1:], "docx", "img2.docx", db=MagicMock())
    try:
        text, doc = _docx_text(path)
        assert len(doc.inline_shapes) == 0
        assert "Image: chosen" in text
        assert "Image: not chosen yet" in text
    finally:
        path.unlink(missing_ok=True)


def test_image_bytes_reads_the_assets_storage_key(monkeypatch):
    asset = SimpleNamespace(url="media/u1/a.png")
    db = MagicMock()
    db.get.return_value = asset
    storage = MagicMock()
    storage.get_bytes.return_value = b"img"
    monkeypatch.setattr("backend.services.media.storage.get_storage", lambda: storage)
    assert export_service._image_bytes(db, POSTS[1]) == b"img"
    storage.get_bytes.assert_called_once_with("media/u1/a.png")


def test_image_bytes_is_none_without_db_asset_or_storage(monkeypatch):
    assert export_service._image_bytes(None, POSTS[1]) is None
    assert export_service._image_bytes(MagicMock(), POSTS[2]) is None
    db = MagicMock()
    db.get.return_value = None
    assert export_service._image_bytes(db, POSTS[1]) is None

    from backend.services.media.storage import StorageError

    db.get.return_value = SimpleNamespace(url="k")
    storage = MagicMock()
    storage.get_bytes.side_effect = StorageError("down")
    monkeypatch.setattr("backend.services.media.storage.get_storage", lambda: storage)
    assert export_service._image_bytes(db, POSTS[1]) is None
