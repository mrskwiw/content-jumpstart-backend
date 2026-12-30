"""
Durable media asset storage (Phase 12 — P12.2).

Provider CDN URLs expire, so a finished asset must be re-hosted somewhere durable.
This is a thin `MediaStorage` interface with one concrete backend today —
**Supabase Storage** (S3-backed object store, chosen 2026-07-22) — plus a
no-network `StubStorage` for dry-run/tests. The interface exists so Cloudflare R2
(zero-egress; the at-scale cost win — see BUGS analysis) can drop in later as a
config swap with no orchestrator changes.

Objects are keyed `media/<user_id>/<job_id>/<asset_id>.<ext>`. `MediaAsset.url`
stores the **key** (durable); callers mint a short-lived signed URL on demand via
`signed_url()` (never a permanent public link).
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import List, Optional
from urllib.parse import quote

from backend.services.distribution.net_guard import safe_stream_get
from backend.services.media.providers import dry_run_enabled

logger = logging.getLogger(__name__)

_HTTP_TIMEOUT = (5, 300)  # (connect, read) — reads stream large media


@dataclass
class StoredObject:
    key: str
    size_bytes: Optional[int] = None
    mime: Optional[str] = None


class StorageError(Exception):
    """A storage backend operation failed."""


class MediaStorage:
    """Persist finished media and mint short-lived read URLs."""

    def put_bytes(self, data: bytes, key: str, mime: str) -> StoredObject:  # pragma: no cover
        raise NotImplementedError

    def put_from_url(
        self, source_url: str, key: str, *, mime: Optional[str] = None
    ) -> StoredObject:  # pragma: no cover
        raise NotImplementedError

    def signed_url(self, key: str, *, expires_s: int = 3600) -> str:  # pragma: no cover
        raise NotImplementedError

    def delete_objects(self, keys: List[str]) -> List[str]:  # pragma: no cover
        """Delete objects by key; returns the keys that could NOT be deleted."""
        raise NotImplementedError

    def get_bytes(self, key: str) -> Optional[bytes]:  # pragma: no cover
        """Read an object; None if it doesn't exist. Raises StorageError otherwise."""
        raise NotImplementedError

    def list_keys(self, prefix: str) -> List[str]:  # pragma: no cover
        """Every object key under ``prefix`` (recursive). Raises StorageError."""
        raise NotImplementedError


def _url_key(key: str) -> str:
    """A key as a URL path: each part percent-encoded, so '#', '?' or '%' in a
    client or project name can't truncate it or change its meaning (BUGS #344)."""
    return quote(key, safe="/")


class StubStorage(MediaStorage):
    """No-network backend for dry-run/tests. Echoes deterministic stub URLs."""

    def put_bytes(self, data: bytes, key: str, mime: str) -> StoredObject:
        return StoredObject(key=key, size_bytes=len(data or b""), mime=mime)

    def put_from_url(
        self, source_url: str, key: str, *, mime: Optional[str] = None
    ) -> StoredObject:
        # Dry-run never re-hosts a real asset; the stub URL is already "ours".
        return StoredObject(key=key, size_bytes=None, mime=mime)

    def signed_url(self, key: str, *, expires_s: int = 3600) -> str:
        return f"https://stub.local/media/{key}"

    def delete_objects(self, keys: List[str]) -> List[str]:
        return []  # nothing was ever stored

    def get_bytes(self, key: str) -> Optional[bytes]:
        return None  # dry-run never stores bytes

    def list_keys(self, prefix: str) -> List[str]:
        return []  # nothing was ever stored


class SupabaseStorage(MediaStorage):
    """Supabase Storage backend via the Storage REST API (no extra SDK dependency).

    Requires `SUPABASE_URL` + `SUPABASE_SERVICE_KEY` (service-role) and a bucket
    (`MEDIA_STORAGE_BUCKET`, default `media`). Uploads with the service role; reads
    go through time-limited signed URLs so the bucket stays private.
    """

    def __init__(self):
        self.base = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
        self.key = os.getenv("SUPABASE_SERVICE_KEY", "").strip()
        self.bucket = os.getenv("MEDIA_STORAGE_BUCKET", "media").strip()
        if not self.base or not self.key:
            raise StorageError("SUPABASE_URL / SUPABASE_SERVICE_KEY not configured")

    def _auth(self) -> dict:
        return {"Authorization": f"Bearer {self.key}"}

    def put_bytes(self, data: bytes, key: str, mime: str) -> StoredObject:
        import requests

        resp = requests.post(
            f"{self.base}/storage/v1/object/{self.bucket}/{_url_key(key)}",
            headers={**self._auth(), "Content-Type": mime, "x-upsert": "true"},
            data=data,
            timeout=_HTTP_TIMEOUT,
        )
        if resp.status_code >= 400:
            raise StorageError(f"Supabase upload {resp.status_code}: {resp.text[:300]}")
        return StoredObject(key=key, size_bytes=len(data or b""), mime=mime)

    def put_from_url(
        self, source_url: str, key: str, *, mime: Optional[str] = None
    ) -> StoredObject:
        # `source_url` is provider-issued but still fetched server-side, so it goes
        # through the SSRF guard (rejects internal/loopback targets, re-validates
        # every redirect hop) exactly like the Phase-10 media fetch.
        with safe_stream_get(source_url, timeout=_HTTP_TIMEOUT) as src:
            src.raise_for_status()
            content_type = mime or src.headers.get("Content-Type", "application/octet-stream")
            data = src.content
        return self.put_bytes(data, key, content_type)

    def signed_url(self, key: str, *, expires_s: int = 3600) -> str:
        import requests

        resp = requests.post(
            f"{self.base}/storage/v1/object/sign/{self.bucket}/{_url_key(key)}",
            headers={**self._auth(), "Content-Type": "application/json"},
            json={"expiresIn": expires_s},
            timeout=(5, 30),
        )
        if resp.status_code >= 400:
            raise StorageError(f"Supabase sign {resp.status_code}: {resp.text[:300]}")
        signed = (resp.json() or {}).get("signedURL") or (resp.json() or {}).get("signedUrl") or ""
        return f"{self.base}/storage/v1{signed}" if signed.startswith("/") else signed

    def delete_objects(self, keys: List[str]) -> List[str]:
        """Batch-delete objects (Storage API ``DELETE /object/{bucket}``, 100 per call).

        Supabase reports success for keys that are already gone, which is what a
        retry wants. A failed batch is returned whole, to be retried later.
        """
        import requests

        failed: List[str] = []
        for start in range(0, len(keys), 100):
            batch = keys[start : start + 100]
            try:
                resp = requests.delete(
                    f"{self.base}/storage/v1/object/{self.bucket}",
                    headers={**self._auth(), "Content-Type": "application/json"},
                    json={"prefixes": batch},
                    timeout=(5, 60),
                )
                if resp.status_code >= 400:
                    logger.warning("Supabase delete %s: %s", resp.status_code, resp.text[:300])
                    failed.extend(batch)
            except requests.RequestException as exc:
                logger.warning("Supabase delete failed: %s", exc)
                failed.extend(batch)
        return failed

    def get_bytes(self, key: str) -> Optional[bytes]:
        """Download an object with the service role; None on 404 (already gone)."""
        import requests

        try:
            resp = requests.get(
                f"{self.base}/storage/v1/object/{self.bucket}/{_url_key(key)}",
                headers=self._auth(),
                timeout=_HTTP_TIMEOUT,
            )
        except requests.RequestException as exc:
            raise StorageError(f"Supabase read failed: {exc}") from exc
        if resp.status_code == 404 or (
            resp.status_code == 400 and "not found" in resp.text.lower()
        ):
            return None
        if resp.status_code >= 400:
            raise StorageError(f"Supabase read {resp.status_code}: {resp.text[:300]}")
        return bytes(resp.content)

    def list_keys(self, prefix: str) -> List[str]:
        """Every object key under ``prefix``, walking folders (Storage ``object/list``).

        The list API returns one level at a time: entries with an ``id`` are objects,
        entries without one are folders to descend into. Pages of 1,000.
        """
        import requests

        keys: List[str] = []
        folders = [prefix.rstrip("/")]
        while folders:
            folder = folders.pop()
            offset = 0
            while True:
                try:
                    resp = requests.post(
                        f"{self.base}/storage/v1/object/list/{self.bucket}",
                        headers={**self._auth(), "Content-Type": "application/json"},
                        json={"prefix": folder, "limit": 1000, "offset": offset},
                        timeout=(5, 60),
                    )
                except requests.RequestException as exc:
                    raise StorageError(f"Supabase list failed: {exc}") from exc
                if resp.status_code >= 400:
                    raise StorageError(f"Supabase list {resp.status_code}: {resp.text[:300]}")
                entries = resp.json() or []
                for entry in entries:
                    path = f"{folder}/{entry['name']}" if folder else entry["name"]
                    if entry.get("id"):
                        keys.append(path)
                    else:
                        folders.append(path)
                if len(entries) < 1000:
                    break
                offset += len(entries)
        return keys


def signed_url_for(key: str, *, expires_s: int = 3600) -> str:
    """Mint a short-lived signed URL for a durable storage **key**.

    Rejects an already-absolute `http(s)://` value rather than returning it verbatim:
    every asset in the pipeline persists a storage key, so an absolute value is a
    data-integrity problem (mis-migrated/legacy row), and trusting it would let an
    arbitrary host flow into the owner download endpoints and the publisher fetch
    path (open redirect / SSRF). Fail loudly instead."""
    if key.startswith(("http://", "https://")):
        raise StorageError(f"refusing to serve a non-storage asset URL: {key[:80]}")
    return get_storage().signed_url(key, expires_s=expires_s)


def get_storage() -> MediaStorage:
    """Resolve the storage backend: StubStorage in dry-run (or when unconfigured),
    else the configured durable backend (Supabase today; R2 is a future swap)."""
    if dry_run_enabled():
        return StubStorage()
    backend = os.getenv("MEDIA_STORAGE_BACKEND", "supabase").strip().lower()
    if backend == "supabase":
        return SupabaseStorage()
    if backend in ("stub", "none"):
        return StubStorage()
    raise StorageError(f"Unknown MEDIA_STORAGE_BACKEND '{backend}'")
