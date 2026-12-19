"""Tests for backend.services.distribution.image_payload (fetch + shrink-to-cap)."""

from __future__ import annotations

import io
import os
from unittest.mock import patch

import pytest
from PIL import Image

from backend.services.distribution import image_payload
from backend.services.distribution.image_payload import (
    ImagePayloadError,
    fetch_image,
    fit_to_cap,
)


def _png(size=(100, 100), mode="RGB", color=(10, 20, 30)) -> bytes:
    buf = io.BytesIO()
    Image.new(mode, size, color).save(buf, format="PNG")
    return buf.getvalue()


def _noisy_png(side: int) -> bytes:
    img = Image.frombytes("RGB", (side, side), os.urandom(side * side * 3))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _blotchy(side: int, mode: str = "RGB", cells: int = 16) -> Image.Image:
    """Compressible-but-not-trivial image: low-res noise scaled up."""
    bands = len(mode)
    small = Image.frombytes(mode, (cells, cells), os.urandom(cells * cells * bands))
    return small.resize((side, side), Image.Resampling.BICUBIC)


class _FakeResp:
    def __init__(self, data: bytes, chunk: int = 65536):
        self._data = data
        self._chunk = chunk
        self.yielded = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def raise_for_status(self):
        return None

    def iter_content(self, chunk_size=65536):
        for i in range(0, len(self._data), self._chunk):
            self.yielded += 1
            yield self._data[i : i + self._chunk]


def _fetch(data: bytes, platform: str = "linkedin"):
    with patch.object(image_payload, "safe_stream_get", return_value=_FakeResp(data)):
        return fetch_image("https://example.com/a.png", platform=platform)


def test_under_cap_passes_bytes_through_unchanged():
    original = _png()
    payload = fit_to_cap(original, cap=950_000, platform_label="Bluesky")
    assert payload.data == original
    assert payload.mime == "image/png"
    assert (payload.width, payload.height) == (100, 100)


def test_over_cap_reencodes_to_jpeg_under_cap():
    data = _noisy_png(3000)
    payload = fit_to_cap(data, cap=950_000, platform_label="Bluesky")
    assert payload.mime == "image/jpeg"
    assert len(payload.data) <= 950_000


def test_downscales_when_quality_ladder_not_enough():
    buf = io.BytesIO()
    _blotchy(3000).save(buf, format="PNG")
    payload = fit_to_cap(buf.getvalue(), cap=60_000, platform_label="Bluesky")
    assert max(payload.width, payload.height) < 3000
    assert max(payload.width, payload.height) >= 1024
    assert len(payload.data) <= 60_000


def test_fails_when_cannot_fit():
    data = _noisy_png(2000)
    with pytest.raises(ImagePayloadError) as exc:
        fit_to_cap(data, cap=1_000, platform_label="Bluesky")
    assert "Couldn't shrink the image under Bluesky's limit" in str(exc.value)


def test_transparent_png_flattens_to_white():
    # Large noisy opaque body forces a re-encode; a corner block is fully transparent.
    img = _blotchy(1500, "RGBA")
    img.putalpha(255)
    img.paste((0, 0, 0, 0), (0, 0, 300, 300))  # fully transparent block
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    payload = fit_to_cap(buf.getvalue(), cap=len(buf.getvalue()) // 2, platform_label="X")
    assert payload.mime == "image/jpeg"
    out = Image.open(io.BytesIO(payload.data)).convert("RGB")
    r, g, b = out.getpixel((150, 150))
    assert min(r, g, b) >= 250


def test_cmyk_jpeg_converts():
    side = 1500
    img = Image.frombytes("CMYK", (side, side), os.urandom(side * side * 4))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=95)
    data = buf.getvalue()
    cap = len(data) // 2
    payload = fit_to_cap(data, cap=cap, platform_label="X")
    assert payload.mime == "image/jpeg"
    assert Image.open(io.BytesIO(payload.data)).mode == "RGB"


def test_gif_named_png_refused():
    buf = io.BytesIO()
    Image.new("P", (10, 10)).save(buf, format="GIF")
    with pytest.raises(ImagePayloadError, match="Unsupported image type"):
        _fetch(buf.getvalue())


def test_svg_refused():
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"></svg>'
    with pytest.raises(ImagePayloadError, match="Unsupported image type"):
        _fetch(svg)


def test_pixel_bomb_refused():
    # 7000x7000 = 49 MP > 40 MP; a flat PNG compresses to a tiny file.
    data = _png(size=(7000, 7000))
    with pytest.raises(ImagePayloadError, match="too many pixels"):
        fit_to_cap(data, cap=8_000_000, platform_label="LinkedIn")


def test_pixel_bomb_hard_limit_refused():
    # 9000x9000 = 81 MP > 80 MP (2x limit): Pillow raises DecompressionBombError.
    data = _png(size=(9000, 9000), mode="L", color=0)
    with pytest.raises(ImagePayloadError, match="too many pixels"):
        fit_to_cap(data, cap=8_000_000, platform_label="LinkedIn")


def test_unusual_mode_never_escapes_as_raw_exception():
    # 16-bit grayscale PNG, forced over the cap so the re-encode path runs.
    buf = io.BytesIO()
    Image.new("I;16", (64, 64), 1000).save(buf, format="PNG")
    try:
        result = fit_to_cap(buf.getvalue(), cap=10, platform_label="LinkedIn")
    except ImagePayloadError:
        return
    assert result.mime == "image/jpeg"


@pytest.mark.parametrize("exc", [ValueError("bad"), OSError("disk"), MemoryError()])
def test_reencode_failure_wrapped(exc):
    data = _png(size=(200, 200))
    with patch.object(image_payload, "_encode_jpeg", side_effect=exc):
        with pytest.raises(ImagePayloadError, match="Couldn't prepare the image") as ei:
            fit_to_cap(data, cap=10, platform_label="LinkedIn")
    assert ei.value.__cause__ is exc


def test_malformed_exif_transpose_wrapped():
    data = _png(size=(200, 200))
    with patch.object(image_payload.ImageOps, "exif_transpose", side_effect=ValueError("exif")):
        with pytest.raises(ImagePayloadError, match="Couldn't prepare the image"):
            fit_to_cap(data, cap=10, platform_label="LinkedIn")


def test_download_cap_enforced():
    resp = _FakeResp(b"\0" * 25_000_000, chunk=1_000_000)
    with patch.object(image_payload, "safe_stream_get", return_value=resp):
        with pytest.raises(ImagePayloadError, match="Image too large to fetch"):
            fetch_image("https://example.com/a.png", platform="linkedin")
    assert resp.yielded < 25  # stopped reading early


def test_uses_ssrf_guard():
    data = _png()
    with patch.object(image_payload, "safe_stream_get", return_value=_FakeResp(data)) as m:
        payload = fetch_image("https://example.com/a.png", platform="bluesky")
    # safe_stream_get already streams (stream=True is set internally).
    m.assert_called_once_with("https://example.com/a.png", timeout=30)
    assert payload.data == data


def test_unknown_platform_rejected():
    with pytest.raises(ValueError):
        fetch_image("https://example.com/a.png", platform="myspace")


def test_exif_orientation_applied_on_reencode():
    img = _blotchy(1200)
    img = img.crop((0, 0, 1200, 600))  # 1200x600 landscape
    exif = Image.Exif()
    exif[0x0112] = 6  # rotate 90 CW to display
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=95, exif=exif)
    data = buf.getvalue()
    payload = fit_to_cap(data, cap=len(data) - 1, platform_label="X")
    assert (payload.width, payload.height) == (600, 1200)


def test_slow_download_hits_deadline():
    resp = _FakeResp(b"\0" * 5_000_000, chunk=1_000)
    ticks = iter(range(0, 10_000, 30))
    with (
        patch.object(image_payload, "safe_stream_get", return_value=resp),
        patch.object(image_payload.time, "monotonic", side_effect=lambda: next(ticks)),
    ):
        with pytest.raises(ImagePayloadError, match="too long to download"):
            fetch_image("https://example.com/a.png", platform="linkedin")
