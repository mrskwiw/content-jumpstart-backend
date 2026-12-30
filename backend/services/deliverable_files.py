"""Durable storage for document deliverables (BUGS #344).

Export files are written under ``data/outputs`` on the app's local disk. Render's
disk is ephemeral, so every redeploy deleted them while their database rows still
said "ready". Each file now also gets a durable copy in Supabase Storage (the
owner's 2026-12-24 decision), keyed ``deliverables/<deliverable.path>``. The
local file is only a cache: a read that finds it missing restores it from the
durable copy.

The durable store is chosen separately from media storage on purpose: media's
``MEDIA_DRY_RUN`` swaps in a stub that stores nothing, and a stub must never
stand in for a client's delivered file.

Configuration (per instance): ``SUPABASE_URL`` + ``SUPABASE_SERVICE_KEY``, and
optionally ``DELIVERABLE_STORAGE_BUCKET`` (default: ``MEDIA_STORAGE_BUCKET``,
else ``media``). The bucket is created (private) on first use if it is missing.
Without the two Supabase variables, files stay local-only, as before, and every
export logs a warning that they will not survive a redeploy.
"""

from __future__ import annotations

import logging
import os
import threading
import uuid
from pathlib import Path, PurePosixPath
from datetime import datetime
from typing import List, Optional

from backend.services.media.storage import MediaStorage, StorageError, SupabaseStorage

logger = logging.getLogger(__name__)

OUTPUTS_DIR = Path("data/outputs")
KEY_PREFIX = "deliverables/"

# Media deliverables (audio/video/image) are media-asset storage keys, not export
# files (Decision #223); same set as routers/deliverables.py and workspace_wipe.py.
MEDIA_DELIVERABLE_FORMATS = {"audio", "video", "image"}

MEDIA_TYPES = {
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pdf": "application/pdf",
    ".json": "application/json",
    ".csv": "text/csv",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".ics": "text/calendar",
}

_bucket_ready: set = set()
_bucket_lock = threading.Lock()


def media_type_for(path: str | Path) -> str:
    """The Content-Type a deliverable file is served and stored with."""
    return MEDIA_TYPES.get(Path(str(path)).suffix.lower(), "application/octet-stream")


def _safe_rel(rel_path: str) -> PurePosixPath:
    """Validate a deliverable path: relative, no ``..`` or empty parts.

    Raises:
        ValueError: The path could point outside the deliverables area.
    """
    rel = PurePosixPath(str(rel_path).replace("\\", "/"))
    if not str(rel_path) or rel.is_absolute() or any(p in ("..", "", ".") for p in rel.parts):
        raise ValueError(f"Invalid deliverable path: {rel_path!r}")
    return rel


def storage_key(rel_path: str) -> str:
    """The durable-storage key for a deliverable path (relative to data/outputs)."""
    return KEY_PREFIX + _safe_rel(rel_path).as_posix()


def durable_storage() -> Optional[MediaStorage]:
    """The durable store for deliverables, or None when this instance has none."""
    if not (
        os.getenv("SUPABASE_URL", "").strip() and os.getenv("SUPABASE_SERVICE_KEY", "").strip()
    ):
        return None
    store = SupabaseStorage()
    store.bucket = (
        os.getenv("DELIVERABLE_STORAGE_BUCKET", "").strip()
        or os.getenv("MEDIA_STORAGE_BUCKET", "").strip()
        or "media"
    )
    return store


def _ensure_bucket(store: MediaStorage) -> None:
    """Create the private bucket once per process if it does not exist yet."""
    if not isinstance(store, SupabaseStorage):
        return
    with _bucket_lock:
        if store.bucket in _bucket_ready:
            return
        import requests

        try:
            resp = requests.post(
                f"{store.base}/storage/v1/bucket",
                headers={**store._auth(), "Content-Type": "application/json"},
                json={"id": store.bucket, "name": store.bucket, "public": False},
                timeout=(5, 30),
            )
        except requests.RequestException as exc:
            raise StorageError(f"Supabase bucket check failed: {exc}") from exc
        # 200: created. 400/409 "already exists": fine.
        if resp.status_code >= 400 and "already exists" not in resp.text.lower():
            raise StorageError(f"Supabase bucket {resp.status_code}: {resp.text[:300]}")
        _bucket_ready.add(store.bucket)


def persist(full_path: Path, rel_path: str) -> bool:
    """Upload a freshly written export file to durable storage.

    Returns True when a durable copy now exists, False when this instance has no
    durable store (local-only, logged as a warning).

    Raises:
        StorageError: The upload failed. The caller must not report the
            deliverable as ready: it would vanish at the next redeploy.
    """
    key = storage_key(rel_path)
    store = durable_storage()
    if store is None:
        logger.warning(
            "Deliverable %s is stored on local disk only and will be lost at the next "
            "redeploy: set SUPABASE_URL and SUPABASE_SERVICE_KEY (BUGS #344).",
            rel_path,
        )
        return False
    _ensure_bucket(store)
    store.put_bytes(full_path.read_bytes(), key, media_type_for(rel_path))
    return True


def local_path(rel_path: str, outputs_dir: Path = OUTPUTS_DIR) -> Path:
    """The local cache path of a deliverable, confined to the outputs directory.

    Raises:
        ValueError: The path escapes the outputs directory.
    """
    path = outputs_dir / _safe_rel(rel_path)
    path.resolve().relative_to(outputs_dir.resolve())  # raises ValueError if outside
    return path


def ensure_local(
    rel_path: str,
    outputs_dir: Path = OUTPUTS_DIR,
    *,
    written_at: Optional[datetime] = None,
) -> Optional[Path]:
    """The deliverable's local file, restored from durable storage if it is missing.

    A restored file gets ``written_at`` (the deliverable's creation time) as its
    modified time, so "last modified" stays when the file was made, not when a
    redeploy forced it back onto the disk (see BUGS #336).

    Returns None when the file exists nowhere (lost before durable storage, or
    never stored durably).

    Raises:
        ValueError: The path escapes the outputs directory.
        StorageError: Durable storage could not be read (not a plain "missing").
    """
    path = local_path(rel_path, outputs_dir)
    if path.is_file():
        return path
    store = durable_storage()
    if store is None:
        return None
    data = store.get_bytes(storage_key(rel_path))
    if data is None:
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    # A unique temp name per restore: two concurrent restores never share a file.
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.restoring")
    tmp.write_bytes(data)
    if written_at is not None:
        stamp = written_at.timestamp()
        os.utime(tmp, (stamp, stamp))
    os.replace(tmp, path)  # atomic: a concurrent reader never sees a partial file
    logger.info("Restored deliverable %s from durable storage", rel_path)
    return path


def delete_durable(keys: List[str]) -> List[str]:
    """Delete durable copies; returns the keys that could NOT be deleted.

    With no durable store configured, every key is returned (still pending).
    """
    if not keys:
        return []
    store = durable_storage()
    if store is None:
        return list(keys)
    try:
        return list(store.delete_objects(list(keys)))
    except StorageError as exc:
        logger.warning("Deliverable storage delete failed (%s); keys kept pending", exc)
        return list(keys)


def read_durable(key: str) -> Optional[bytes]:
    """Read a durable copy by key; None if missing or no durable store.

    Raises:
        StorageError: Durable storage could not be read.
    """
    store = durable_storage()
    return store.get_bytes(key) if store is not None else None
