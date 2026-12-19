"""
Fetch an image through the SSRF guard and shrink it under a platform's byte cap.

Used by the social publishers (LinkedIn, X, Bluesky) that upload image bytes
themselves rather than handing the platform a URL. The image format is decided
from the decoded bytes (never the URL or Content-Type header), a hostile image
(pixel bomb, wrong/unsupported type) is refused with a user-facing
:class:`ImagePayloadError`, and an over-cap image is re-encoded as an RGB JPEG
down a fixed quality / size ladder.
"""

from __future__ import annotations

import io
import time
import warnings
from dataclasses import dataclass

from PIL import Image, ImageOps

from backend.services.distribution.net_guard import safe_stream_get

# Refuse anything over 40 megapixels (Pillow warns above this, errors at 2x).
Image.MAX_IMAGE_PIXELS = 40_000_000

DOWNLOAD_CAP = 20_000_000
FETCH_TIMEOUT = 30
FETCH_DEADLINE = 60  # total seconds allowed for the streamed body
MIN_LONG_SIDE = 1024
JPEG_QUALITIES = (85, 75, 65)

PLATFORM_CAPS: dict[str, int] = {
    "bluesky": 950_000,
    "twitter": 5_000_000,
    "linkedin": 8_000_000,
}
PLATFORM_LABELS: dict[str, str] = {
    "bluesky": "Bluesky",
    "twitter": "X",
    "linkedin": "LinkedIn",
}
_MIME_BY_FORMAT = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}


class ImagePayloadError(Exception):
    """An image could not be fetched or prepared; the message is user-facing."""


@dataclass(frozen=True)
class ImagePayload:
    """Upload-ready image bytes plus their MIME type and pixel dimensions."""

    data: bytes
    mime: str
    width: int
    height: int


def _open_checked(data: bytes) -> tuple[Image.Image, str]:
    """Verify and decode ``data``; return the loaded image and its format.

    Raises ``ImagePayloadError`` for unsupported formats, corrupt data and
    decompression bombs.
    """
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            probe = Image.open(io.BytesIO(data))
            fmt = probe.format or ""
            if fmt not in _MIME_BY_FORMAT:
                raise ImagePayloadError("Unsupported image type")
            probe.verify()  # verify() invalidates the object; re-open to decode
            img = Image.open(io.BytesIO(data))
            img.load()
    except ImagePayloadError:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise ImagePayloadError("The image is too large (too many pixels) to publish") from exc
    except Exception as exc:  # PIL raises many types for corrupt/unknown data
        raise ImagePayloadError("Unsupported image type") from exc
    return img, fmt


def _flatten_to_rgb(img: Image.Image) -> Image.Image:
    """Convert to RGB, compositing any transparency onto a white background."""
    has_alpha = img.mode in ("RGBA", "LA", "PA") or (img.mode == "P" and "transparency" in img.info)
    if has_alpha:
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.getchannel("A"))
        return bg
    return img.convert("RGB")


def _encode_jpeg(img: Image.Image, quality: int) -> bytes:
    """Encode an RGB image as optimized JPEG at ``quality`` and return the bytes."""
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue()


def fit_to_cap(data: bytes, *, cap: int, platform_label: str) -> ImagePayload:
    """Return an upload-ready payload no larger than ``cap`` bytes.

    Bytes already under the cap pass through unchanged. Otherwise the image is
    flattened to RGB and re-encoded as JPEG at quality 85/75/65; if still too
    big, the longest side is halved (never below 1024 px) and the quality
    ladder retried at each size.

    Raises:
        ImagePayloadError: unsupported/corrupt/oversized-pixel image, or it
            cannot be shrunk under ``cap``.
    """
    img, fmt = _open_checked(data)
    if len(data) <= cap:
        return ImagePayload(data, _MIME_BY_FORMAT[fmt], img.width, img.height)

    try:
        # Bake EXIF orientation into the pixels: re-encoding drops the tag.
        rgb = _flatten_to_rgb(ImageOps.exif_transpose(img))
        while True:
            for quality in JPEG_QUALITIES:
                out = _encode_jpeg(rgb, quality)
                if len(out) <= cap:
                    return ImagePayload(out, "image/jpeg", rgb.width, rgb.height)
            longest = max(rgb.size)
            if longest <= MIN_LONG_SIDE:
                break
            new_longest = max(MIN_LONG_SIDE, longest // 2)
            scale = new_longest / longest
            new_size = (max(1, round(rgb.width * scale)), max(1, round(rgb.height * scale)))
            rgb = rgb.resize(new_size, Image.Resampling.LANCZOS)
    except ImagePayloadError:
        raise
    except Exception as exc:  # odd modes, malformed EXIF, Pillow limits, OOM
        raise ImagePayloadError("Couldn't prepare the image for upload.") from exc
    raise ImagePayloadError(
        f"Couldn't shrink the image under {platform_label}'s limit. "
        "Try a smaller or simpler image."
    )


def fetch_image(media_url: str, *, platform: str) -> ImagePayload:
    """Download ``media_url`` (SSRF-guarded) and fit it to ``platform``'s cap.

    Raises:
        ValueError: ``platform`` is not one of :data:`PLATFORM_CAPS`.
        ImagePayloadError: fetch failed, too large, unsupported, or unshrinkable.
    """
    if platform not in PLATFORM_CAPS:
        raise ValueError(f"Unknown platform for image upload: {platform!r}")
    chunks: list[bytes] = []
    total = 0
    deadline = time.monotonic() + FETCH_DEADLINE
    try:
        with safe_stream_get(media_url, timeout=FETCH_TIMEOUT) as resp:
            resp.raise_for_status()
            for chunk in resp.iter_content(chunk_size=65536):
                if time.monotonic() > deadline:
                    raise ImagePayloadError("The image took too long to download")
                total += len(chunk)
                if total > DOWNLOAD_CAP:
                    raise ImagePayloadError("Image too large to fetch")
                chunks.append(chunk)
    except ImagePayloadError:
        raise
    except Exception as exc:
        raise ImagePayloadError(
            "Couldn't download the image to publish. Check that its link is reachable."
        ) from exc
    return fit_to_cap(
        b"".join(chunks), cap=PLATFORM_CAPS[platform], platform_label=PLATFORM_LABELS[platform]
    )
