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

Configuration (per instance): ``SUPABASE_URL`` plus a credential, and optionally
``DELIVERABLE_STORAGE_BUCKET`` (default: ``MEDIA_STORAGE_BUCKET``, else ``media``).
The credential is either ``SUPABASE_SERVICE_KEY`` (the instance's own Supabase
project; the bucket is created, private, on first use) or the scoped trio the
control plane sets for an instance in the shared storage project
(``SUPABASE_STORAGE_EMAIL`` / ``_PASSWORD`` + ``SUPABASE_ANON_KEY``; the control
plane creates the bucket, and the instance can reach no other). See
``media/storage.py``. Without credentials, files stay local-only, as before, and
every export logs a warning that they will not survive a redeploy.

Erasure never depends on the current credentials: the first durable upload sets
the ``deliverable_storage_used`` instance flag, and from then on the workspace
wipe sweeps every object under ``deliverables/`` (also catching copies whose row
is gone), keeping the sweep pending until it succeeds. A client hard delete
queues its copies' keys in the same transaction as the row deletes
(``deliverable_delete_pending``), retried hourly until deleted.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from pathlib import Path, PurePosixPath
from datetime import datetime
from typing import List, Optional

from sqlalchemy.orm import Session

from backend.services.media.storage import (
    MediaStorage,
    StorageError,
    SupabaseStorage,
    storage_configured,
)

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

USED_FLAG_KEY = "deliverable_storage_used"
DELETE_QUEUE_KEY = "deliverable_delete_pending"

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
    if not storage_configured():
        return None
    store = SupabaseStorage()
    store.bucket = (
        os.getenv("DELIVERABLE_STORAGE_BUCKET", "").strip()
        or os.getenv("MEDIA_STORAGE_BUCKET", "").strip()
        or "media"
    )
    return store


def _ensure_bucket(store: MediaStorage) -> None:
    """Create the private bucket once per process if it does not exist yet.

    A scoped instance skips this: the control plane created its bucket, and its
    credential may not create buckets (the attempt is refused by storage RLS).
    """
    if not isinstance(store, SupabaseStorage) or store.scoped:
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
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise StorageError(f"Supabase bucket check failed: {exc}") from exc
        if 300 <= resp.status_code < 400:
            raise StorageError(f"Supabase bucket check redirected ({resp.status_code}); refused")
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
            "redeploy: set SUPABASE_URL and storage credentials (BUGS #344).",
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
    try:
        # Built inside the handler: a half-set credential keeps the keys pending.
        store = durable_storage()
        if store is None:
            return list(keys)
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


# ── bookkeeping that survives missing credentials ─────────────────────────────


def _config_value(db: Session, key: str, *, lock: bool = False) -> Optional[str]:
    """A plain instance-config value. ``lock`` takes a row lock (Postgres) so a
    read-modify-write of the queue can't overwrite a concurrent one."""
    from backend.models import InstanceConfig

    query = db.query(InstanceConfig).filter(InstanceConfig.key == key)
    if lock:
        # populate_existing: a row this session already loaded is re-read, not
        # served from the identity map with values from before the lock.
        query = query.with_for_update().populate_existing()
    row = query.first()
    return None if row is None else str(row.value)


def _set_config(db: Session, key: str, value: Optional[str], *, create_only: bool = False) -> None:
    """Upsert (or, for None, delete) a plain instance-config row; no commit.

    ``create_only`` inserts only if the row is missing and never overwrites one,
    including one a concurrent transaction created first.
    """
    from backend.models import InstanceConfig

    row = db.query(InstanceConfig).filter(InstanceConfig.key == key).first()
    if create_only and row is not None:
        return
    if value is None:
        if row is not None:
            db.delete(row)
    elif row is None:
        from sqlalchemy.exc import IntegrityError

        try:
            # A savepoint, so losing a create race to another transaction (two
            # first exports at once) doesn't fail this one; flushed because these
            # sessions may not autoflush and the next read must see it.
            with db.begin_nested():
                db.add(InstanceConfig(key=key, value=value, is_encrypted=False))
        except IntegrityError:
            if create_only:
                return  # the winner's row (and whatever it holds) stays as is
            winner = db.query(InstanceConfig).filter(InstanceConfig.key == key).first()
            if winner is not None:
                setattr(winner, "value", value)
    else:
        setattr(row, "value", value)


def mark_storage_used(db: Session) -> None:
    """Record that this instance holds durable deliverable copies (no commit)."""
    if _config_value(db, USED_FLAG_KEY) != "true":
        _set_config(db, USED_FLAG_KEY, "true")


def storage_used(db: Session) -> bool:
    """True when durable copies may exist, whether or not credentials are set now."""
    return _store_configured() or _config_value(db, USED_FLAG_KEY) == "true"


def _store_configured() -> bool:
    """Is a durable store set up? A half-set credential counts as yes (files may
    exist) and never raises: it must not roll back a workspace erasure or lose a
    queued delete (Codex review, scoped storage)."""
    try:
        return durable_storage() is not None
    except StorageError as exc:
        logger.error("Deliverable storage is misconfigured: %s", exc)
        return True


def _locked_queue(db: Session) -> List[str]:
    """The delete queue, row-locked. The row is created once (empty) and never
    deleted, so the lock always has a row to hold: two first writers can't both
    see "no queue" and overwrite each other (Codex review of c1d130e9)."""
    if db.get_bind().dialect.name == "sqlite":
        # SQLite ignores FOR UPDATE: take the database write lock first (a no-op
        # write), as workspace_wipe._serialize does, so read-modify-writes queue up.
        from sqlalchemy import text

        db.execute(text("UPDATE instance_config SET key = key WHERE 1 = 0"))
    if _config_value(db, DELETE_QUEUE_KEY) is None:
        # Race-safe create that never overwrites a queue another request made first.
        _set_config(db, DELETE_QUEUE_KEY, "[]", create_only=True)
    return list(json.loads(_config_value(db, DELETE_QUEUE_KEY, lock=True) or "[]"))


def queue_deletes(db: Session, keys: List[str]) -> None:
    """Add keys to the durable delete queue in the caller's transaction (no commit).

    A queued key means durable copies exist, so this also sets the instance flag:
    a workspace wipe then sweeps them even if credentials are gone by then.
    """
    if not keys:
        return
    queued = _locked_queue(db)
    _set_config(db, DELETE_QUEUE_KEY, json.dumps(sorted(set(queued) | set(keys))))
    mark_storage_used(db)


def drain_delete_queue(db: Session) -> Optional[dict]:
    """Delete queued durable copies; keep the ones that fail. Commits.

    Returns None when the queue is empty, else ``{"deleted": n, "pending": m}``.
    """
    queued = json.loads(_config_value(db, DELETE_QUEUE_KEY) or "[]")
    if not queued:
        return None
    db.rollback()  # no lock held across the (slow) deletes
    pending = delete_durable(queued)
    deleted = set(queued) - set(pending)
    # Re-read under a lock and remove only what was deleted: keys another request
    # queued meanwhile stay (Codex review of b3babd0c).
    remaining = sorted(set(_locked_queue(db)) - deleted)
    _set_config(db, DELETE_QUEUE_KEY, json.dumps(remaining))
    db.commit()
    return {"deleted": len(deleted), "pending": len(remaining)}


def queue_pending(db: Session) -> bool:
    """True when durable deletes are queued."""
    return bool(json.loads(_config_value(db, DELETE_QUEUE_KEY) or "[]"))


def clear_delete_queue(db: Session) -> None:
    """Drop the queue (no commit): a workspace sweep covers every queued key, and
    the keys name clients, so they must not outlive an erased workspace."""
    if _config_value(db, DELETE_QUEUE_KEY) is not None:
        _set_config(db, DELETE_QUEUE_KEY, "[]")


def sweep_all() -> tuple:
    """Delete every durable deliverable copy (workspace erasure).

    Returns ``(deleted, complete)``; ``complete`` is False when there is no store
    or listing/deleting failed, so the caller keeps the sweep pending.
    """
    try:
        store = durable_storage()
        if store is None:
            return 0, False
        keys = store.list_keys(KEY_PREFIX.rstrip("/"))
        failed = store.delete_objects(keys) if keys else []
    except StorageError as exc:
        logger.warning("Deliverable storage sweep failed (%s); kept pending", exc)
        return 0, False
    return len(keys) - len(failed), not failed


def discard(file_path: Optional[Path], db: Optional[Session] = None) -> None:
    """Remove a just-written export (local file and durable copy) whose deliverable
    row could not be recorded, so no untracked client file is left behind.

    If the durable delete fails, its key is queued (committed on ``db``, which the
    caller has rolled back) for the hourly retry.
    """
    if file_path is None:
        return
    try:
        rel = file_path.resolve().relative_to(OUTPUTS_DIR.resolve()).as_posix()
    except ValueError:
        return
    file_path.unlink(missing_ok=True)
    if not _store_configured():
        return  # local-only instance: the upload never happened, nothing to queue
    failed = delete_durable([storage_key(rel)])
    if not failed:
        return
    logger.warning("Could not delete the durable copy of discarded export %s; queued", rel)
    if db is None:
        return
    try:
        queue_deletes(db, failed)
        db.commit()
    except Exception:  # noqa: BLE001 - the erase sweep is the last resort
        db.rollback()
        logger.exception("Could not queue the durable copy of %s for deletion", rel)
