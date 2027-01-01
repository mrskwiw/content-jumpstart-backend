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
import threading
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple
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


_SCOPED_VARS = ("SUPABASE_STORAGE_EMAIL", "SUPABASE_STORAGE_PASSWORD", "SUPABASE_ANON_KEY")
# Only the login selects scoped mode: an anon key alone (harmless, and set on some
# service-key instances) must not switch a working deployment off its key.
_SCOPED_SELECTORS = ("SUPABASE_STORAGE_EMAIL", "SUPABASE_STORAGE_PASSWORD")
# Renew an access token this long before it expires (they last an hour).
_TOKEN_MARGIN_S = 300


def _env(name: str) -> str:
    return os.getenv(name, "").strip()


def storage_configured() -> bool:
    """True when Supabase Storage credentials of either kind are set.

    Either the project's service key (an instance whose own Supabase project holds
    its database), or the scoped trio the control plane gives an instance in the
    shared storage project: an Auth user that can reach only its own bucket.

    A URL with no credential is not storage (local-only, as before). A credential
    with no URL is: it reaches SupabaseStorage(), which raises for the missing URL.
    """
    # Any storage credential counts, the anon key included: a half-set configuration
    # must reach SupabaseStorage() and fail loudly, never be treated as "no storage"
    # (exports would then be recorded ready with only an ephemeral local copy). Which
    # mode it selects is decided there, by _SCOPED_SELECTORS alone.
    return bool(_env("SUPABASE_SERVICE_KEY")) or any(_env(v) for v in _SCOPED_VARS)


def _no_redirect(resp: Any, what: str) -> None:
    """Credential-bearing calls never follow redirects: requests keeps the apikey
    header (and a 307/308 keeps the password body) on a cross-host hop."""
    if 300 <= resp.status_code < 400:
        raise StorageError(f"Supabase {what} redirected ({resp.status_code}); refused")


class _ScopedSession:
    """An access token for one instance's storage Auth user, renewed as it expires.

    Shared by every ``SupabaseStorage`` in the process (they are built per call),
    so the instance signs in once and then refreshes, instead of per request: the
    Auth sign-in endpoint is rate-limited. The password never leaves this object.
    """

    def __init__(self, base: str, anon_key: str, email: str, password: str) -> None:
        self.base = base
        self.anon_key = anon_key
        self.email = email
        self._password = password
        self._lock = threading.Lock()
        self._access: Optional[str] = None
        self._refresh: Optional[str] = None
        self._expires_at = 0.0

    def _grant(self, grant_type: str, body: Dict[str, str]) -> Optional[Dict[str, Any]]:
        import requests

        try:
            resp = requests.post(
                f"{self.base}/auth/v1/token?grant_type={grant_type}",
                headers={"apikey": self.anon_key, "Content-Type": "application/json"},
                json=body,
                timeout=(5, 30),
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise StorageError(f"Supabase storage sign-in failed: {exc}") from exc
        _no_redirect(resp, "sign-in")
        if resp.status_code >= 400:
            if grant_type == "refresh_token":
                return None  # fall back to a fresh sign-in
            raise StorageError(f"Supabase storage sign-in {resp.status_code}: {resp.text[:200]}")
        return resp.json() or {}

    def token(self) -> str:
        """A valid access token, signing in or refreshing when needed."""
        with self._lock:
            if self._access and time.time() < self._expires_at - _TOKEN_MARGIN_S:
                return self._access
            data = None
            if self._refresh:
                data = self._grant("refresh_token", {"refresh_token": self._refresh})
            if data is None:
                data = self._grant("password", {"email": self.email, "password": self._password})
            access = data.get("access_token")
            if not access:
                raise StorageError("Supabase storage sign-in returned no access token")
            self._access = access
            self._refresh = data.get("refresh_token") or None
            self._expires_at = time.time() + float(data.get("expires_in") or 3600)
            return access

    def invalidate(self, rejected: str) -> None:
        """Drop the access token the server rejected; the next call renews.

        Only if it is still the current one: a late rejection of a token another
        request already replaced must not force a second, rate-limited sign-in.
        """
        with self._lock:
            if self._access == rejected:
                self._access = None
                self._expires_at = 0.0


_sessions: Dict[Tuple[str, str, str, str], _ScopedSession] = {}
_sessions_lock = threading.Lock()


def _scoped_session(base: str, anon_key: str, email: str, password: str) -> _ScopedSession:
    key = (base, anon_key, email, password)
    with _sessions_lock:
        session = _sessions.get(key)
        if session is None:
            session = _sessions[key] = _ScopedSession(base, anon_key, email, password)
        return session


def _rejected_token(resp: Any) -> bool:
    """Storage's answer to an expired or revoked user token."""
    if resp.status_code not in (400, 401, 403):
        return False
    text = (getattr(resp, "text", "") or "").lower()
    return "jwt" in text or ("exp" in text and "claim" in text)


class SupabaseStorage(MediaStorage):
    """Supabase Storage backend via the Storage REST API (no extra SDK dependency).

    Needs `SUPABASE_URL`, a bucket (`MEDIA_STORAGE_BUCKET`, default `media`) and one
    of two credentials:

    - **Scoped** (instances in the shared storage project, set by the control
      plane): `SUPABASE_STORAGE_EMAIL` + `SUPABASE_STORAGE_PASSWORD` +
      `SUPABASE_ANON_KEY`. The instance signs in as its own Auth user, which the
      project's storage policies confine to its one bucket. It cannot create
      buckets, so the control plane makes the bucket first. Preferred when set.
    - **Service key** (an instance whose own Supabase project holds its database):
      `SUPABASE_SERVICE_KEY`, with full access to that project's storage.

    Reads go through time-limited signed URLs so the bucket stays private.
    """

    def __init__(self):
        self.base = _env("SUPABASE_URL").rstrip("/")
        self.bucket = os.getenv("MEDIA_STORAGE_BUCKET", "media").strip()
        self.key = _env("SUPABASE_SERVICE_KEY")
        scoped = [_env(v) for v in _SCOPED_VARS]
        self.scoped = any(_env(v) for v in _SCOPED_SELECTORS)
        self._session: Optional[_ScopedSession] = None
        if not self.base:
            raise StorageError("SUPABASE_URL not configured")
        if self.scoped:
            if not all(scoped):
                # Half a credential must not fall back to the service key: that
                # would silently widen an instance's access to the whole project.
                raise StorageError(f"{', '.join(_SCOPED_VARS)} must be set together")
            email, password, anon_key = scoped
            self._session = _scoped_session(self.base, anon_key, email, password)
        elif not self.key:
            raise StorageError("SUPABASE_URL / SUPABASE_SERVICE_KEY not configured")

    def _auth(self) -> dict:
        if self._session is not None:
            return {
                "apikey": self._session.anon_key,
                "Authorization": f"Bearer {self._session.token()}",
            }
        return {"apikey": self.key, "Authorization": f"Bearer {self.key}"}

    @staticmethod
    def _bearer(headers: dict) -> str:
        return str(headers.get("Authorization", ""))[len("Bearer ") :]

    def _send(self, method: str, url: str, *, headers: Optional[dict] = None, **kwargs: Any):
        """One Storage API call with auth; a rejected scoped token is renewed once."""
        import requests

        call = getattr(requests, method)
        sent = {**self._auth(), **(headers or {})}
        resp = call(url, headers=sent, allow_redirects=False, **kwargs)
        if self._session is not None and _rejected_token(resp):
            self._session.invalidate(self._bearer(sent))
            resp = call(
                url, headers={**self._auth(), **(headers or {})}, allow_redirects=False, **kwargs
            )
        _no_redirect(resp, "storage call")
        return resp

    def put_bytes(self, data: bytes, key: str, mime: str) -> StoredObject:

        resp = self._send(
            "post",
            f"{self.base}/storage/v1/object/{self.bucket}/{_url_key(key)}",
            headers={"Content-Type": mime, "x-upsert": "true"},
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

        resp = self._send(
            "post",
            f"{self.base}/storage/v1/object/sign/{self.bucket}/{_url_key(key)}",
            headers={"Content-Type": "application/json"},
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
                resp = self._send(
                    "delete",
                    f"{self.base}/storage/v1/object/{self.bucket}",
                    headers={"Content-Type": "application/json"},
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
        """Download an object; None on 404 (already gone)."""
        import requests

        try:
            resp = self._send(
                "get",
                f"{self.base}/storage/v1/object/{self.bucket}/{_url_key(key)}",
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
                    resp = self._send(
                        "post",
                        f"{self.base}/storage/v1/object/list/{self.bucket}",
                        headers={"Content-Type": "application/json"},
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
