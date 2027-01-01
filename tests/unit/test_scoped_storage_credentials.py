"""Scoped storage credentials (instance BUGS #344, shared storage project).

An instance in the shared storage project signs in as its own Supabase Auth user,
which the project's storage policies confine to its one bucket. It never holds the
project's service key. These tests pin the client side of that: which credential
is chosen, how the token is obtained and renewed, the headers each call carries,
and that the instance never tries to create its bucket. HTTP is faked throughout;
the isolation itself was proven against a live project (see the control plane's
``scripts/verify_shared_storage.py``).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, List
from unittest.mock import patch

import pytest

from backend.services import deliverable_files
from backend.services.media import storage
from backend.services.media.storage import StorageError, SupabaseStorage, storage_configured

_URL = "https://shared.supabase.co"
_ANON = "anon-public-key"
_EMAIL = "slot-a@storage.invalid"
_PASSWORD = "instance-password-SECRET"  # pragma: allowlist secret
_SERVICE = "service-role-SECRET"  # pragma: allowlist secret


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch):
    for var in (
        "SUPABASE_URL",
        "SUPABASE_SERVICE_KEY",
        "SUPABASE_STORAGE_EMAIL",
        "SUPABASE_STORAGE_PASSWORD",
        "SUPABASE_ANON_KEY",
    ):
        monkeypatch.delenv(var, raising=False)
    storage._sessions.clear()
    deliverable_files._bucket_ready.clear()
    yield
    storage._sessions.clear()
    deliverable_files._bucket_ready.clear()


def _scoped(monkeypatch: pytest.MonkeyPatch, password: str = _PASSWORD) -> None:
    monkeypatch.setenv("SUPABASE_URL", _URL)
    monkeypatch.setenv("SUPABASE_STORAGE_EMAIL", _EMAIL)
    monkeypatch.setenv("SUPABASE_STORAGE_PASSWORD", password)
    monkeypatch.setenv("SUPABASE_ANON_KEY", _ANON)


def _resp(status: int = 200, body: Any = None, text: str = "") -> SimpleNamespace:
    return SimpleNamespace(
        status_code=status, json=lambda: body, text=text or ("" if body is None else str(body))
    )


def _token(n: int, expires_in: int = 3600) -> SimpleNamespace:
    return _resp(
        200, {"access_token": f"tok{n}", "refresh_token": f"ref{n}", "expires_in": expires_in}
    )


class Recorder:
    """Stands in for requests.post/get/delete; replays queued responses in order."""

    def __init__(self, responses: List[SimpleNamespace]) -> None:
        self.responses = list(responses)
        self.calls: List[tuple] = []

    def __call__(self, url: str, **kwargs: Any) -> SimpleNamespace:
        self.calls.append((url, kwargs))
        return self.responses.pop(0)


# ── which credential ──────────────────────────────────────────────────────────


def test_nothing_configured() -> None:
    assert storage_configured() is False


def test_url_alone_is_not_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SUPABASE_URL", _URL)
    assert storage_configured() is False


def test_service_key_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SUPABASE_URL", _URL)
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", _SERVICE)
    assert storage_configured() is True
    store = SupabaseStorage()
    assert store.scoped is False
    assert store._auth() == {"apikey": _SERVICE, "Authorization": f"Bearer {_SERVICE}"}


def test_scoped_mode_is_preferred_over_a_service_key(monkeypatch: pytest.MonkeyPatch) -> None:
    _scoped(monkeypatch)
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", _SERVICE)
    store = SupabaseStorage()
    assert store.scoped is True
    with patch("requests.post", Recorder([_token(1)])):
        assert store._auth()["Authorization"] == "Bearer tok1"


@pytest.mark.parametrize(
    "missing", ["SUPABASE_STORAGE_EMAIL", "SUPABASE_STORAGE_PASSWORD", "SUPABASE_ANON_KEY"]
)
def test_half_a_scoped_credential_refuses(monkeypatch: pytest.MonkeyPatch, missing: str) -> None:
    # Falling back to a service key here would silently widen the instance's access.
    _scoped(monkeypatch)
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", _SERVICE)
    monkeypatch.delenv(missing)
    assert storage_configured() is True  # configured, so a read must not treat it as absent
    with pytest.raises(StorageError, match="must be set together"):
        SupabaseStorage()


def test_missing_url_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SUPABASE_STORAGE_EMAIL", _EMAIL)
    with pytest.raises(StorageError, match="SUPABASE_URL"):
        SupabaseStorage()


# ── the token ─────────────────────────────────────────────────────────────────


def test_sign_in_uses_the_anon_key_and_the_password(monkeypatch: pytest.MonkeyPatch) -> None:
    _scoped(monkeypatch)
    rec = Recorder([_token(1)])
    with patch("requests.post", rec):
        headers = SupabaseStorage()._auth()
    url, kwargs = rec.calls[0]
    assert url == f"{_URL}/auth/v1/token?grant_type=password"
    assert kwargs["headers"]["apikey"] == _ANON
    assert kwargs["json"] == {"email": _EMAIL, "password": _PASSWORD}
    assert headers == {"apikey": _ANON, "Authorization": "Bearer tok1"}


def test_one_sign_in_per_process(monkeypatch: pytest.MonkeyPatch) -> None:
    # SupabaseStorage is built per call; the sign-in endpoint is rate-limited.
    _scoped(monkeypatch)
    rec = Recorder([_token(1)])
    with patch("requests.post", rec):
        for _ in range(5):
            SupabaseStorage()._auth()
    assert len(rec.calls) == 1


def test_a_token_near_expiry_is_refreshed(monkeypatch: pytest.MonkeyPatch) -> None:
    _scoped(monkeypatch)
    rec = Recorder([_token(1, expires_in=60), _token(2)])  # 60s < the renewal margin
    with patch("requests.post", rec):
        store = SupabaseStorage()
        store._auth()
        assert store._auth()["Authorization"] == "Bearer tok2"
    url, kwargs = rec.calls[1]
    assert url.endswith("grant_type=refresh_token")
    assert kwargs["json"] == {"refresh_token": "ref1"}


def test_a_failed_refresh_signs_in_again(monkeypatch: pytest.MonkeyPatch) -> None:
    _scoped(monkeypatch)
    rec = Recorder([_token(1, expires_in=60), _resp(400, text="invalid refresh"), _token(3)])
    with patch("requests.post", rec):
        store = SupabaseStorage()
        store._auth()
        assert store._auth()["Authorization"] == "Bearer tok3"
    assert rec.calls[2][0].endswith("grant_type=password")


def test_a_failed_sign_in_raises_without_the_password(monkeypatch: pytest.MonkeyPatch) -> None:
    _scoped(monkeypatch)
    with patch("requests.post", Recorder([_resp(400, text="Invalid login credentials")])):
        with pytest.raises(StorageError) as exc:
            SupabaseStorage()._auth()
    assert "400" in str(exc.value)
    assert _PASSWORD not in str(exc.value)


def test_a_sign_in_without_a_token_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    _scoped(monkeypatch)
    with patch("requests.post", Recorder([_resp(200, {})])):
        with pytest.raises(StorageError, match="no access token"):
            SupabaseStorage()._auth()


def test_a_sign_in_transport_error_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    import requests

    _scoped(monkeypatch)
    with patch("requests.post", side_effect=requests.ConnectionError("down")):
        with pytest.raises(StorageError, match="sign-in failed"):
            SupabaseStorage()._auth()


def test_a_changed_password_gets_its_own_session(monkeypatch: pytest.MonkeyPatch) -> None:
    _scoped(monkeypatch)
    rec = Recorder([_token(1), _token(2)])
    with patch("requests.post", rec):
        SupabaseStorage()._auth()
        _scoped(monkeypatch, password="rotated-password")  # pragma: allowlist secret
        assert SupabaseStorage()._auth()["Authorization"] == "Bearer tok2"
    assert rec.calls[1][1]["json"]["password"] == "rotated-password"  # pragma: allowlist secret


# ── calls ─────────────────────────────────────────────────────────────────────


def test_an_upload_carries_the_user_token(monkeypatch: pytest.MonkeyPatch) -> None:
    _scoped(monkeypatch)
    rec = Recorder([_token(1), _resp(200, {"Key": "k"})])
    with patch("requests.post", rec):
        store = SupabaseStorage()
        store.bucket = "slot-a"
        store.put_bytes(b"x", "deliverables/a.md", "text/markdown")
    url, kwargs = rec.calls[1]
    assert url == f"{_URL}/storage/v1/object/slot-a/deliverables/a.md"
    assert kwargs["headers"]["Authorization"] == "Bearer tok1"
    assert kwargs["headers"]["apikey"] == _ANON
    assert kwargs["headers"]["x-upsert"] == "true"


def test_a_rejected_token_is_renewed_once(monkeypatch: pytest.MonkeyPatch) -> None:
    _scoped(monkeypatch)
    expired = _resp(400, text='{"statusCode":"403","error":"Unauthorized","message":"jwt expired"}')
    post = Recorder([_token(1), _token(2)])
    get = Recorder([expired, _resp(200, text="data")])
    get.responses[1].content = b"data"
    with patch("requests.post", post), patch("requests.get", get):
        assert SupabaseStorage().get_bytes("deliverables/a.md") == b"data"
    assert [c[1]["headers"]["Authorization"] for c in get.calls] == ["Bearer tok1", "Bearer tok2"]


def test_a_policy_refusal_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    # Another bucket's object answers "not found" / RLS, not a token error.
    _scoped(monkeypatch)
    rls = _resp(400, text='{"statusCode":"403","message":"new row violates row-level security"}')
    post = Recorder([_token(1), rls])
    with patch("requests.post", post):
        with pytest.raises(StorageError):
            SupabaseStorage().put_bytes(b"x", "deliverables/a.md", "text/plain")
    assert len(post.calls) == 2


def test_service_key_calls_are_never_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SUPABASE_URL", _URL)
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", _SERVICE)
    get = Recorder([_resp(400, text="jwt malformed")])
    with patch("requests.get", get):
        with pytest.raises(StorageError):
            SupabaseStorage().get_bytes("deliverables/a.md")
    assert len(get.calls) == 1


# ── deliverables ──────────────────────────────────────────────────────────────


def test_deliverables_use_the_scoped_credential(monkeypatch: pytest.MonkeyPatch) -> None:
    _scoped(monkeypatch)
    monkeypatch.setenv("DELIVERABLE_STORAGE_BUCKET", "slot-a")
    store = deliverable_files.durable_storage()
    assert isinstance(store, SupabaseStorage)
    assert store.scoped is True and store.bucket == "slot-a"


def test_a_scoped_instance_never_creates_its_bucket(monkeypatch: pytest.MonkeyPatch) -> None:
    # The control plane made it; this credential's create would be refused by RLS.
    _scoped(monkeypatch)
    store = deliverable_files.durable_storage()
    post = Recorder([])
    with patch("requests.post", post):
        deliverable_files._ensure_bucket(store)
    assert post.calls == []


def test_a_service_key_instance_still_creates_its_bucket(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SUPABASE_URL", _URL)
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", _SERVICE)
    store = deliverable_files.durable_storage()
    post = Recorder([_resp(200, {"name": "media"})])
    with patch("requests.post", post):
        deliverable_files._ensure_bucket(store)
    assert post.calls[0][0] == f"{_URL}/storage/v1/bucket"


def test_url_without_any_credential_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SUPABASE_URL", _URL)
    with pytest.raises(StorageError, match="SUPABASE_SERVICE_KEY not configured"):
        SupabaseStorage()


# ── Codex review of 7eff5329 ──────────────────────────────────────────────────


def test_an_anon_key_beside_a_service_key_keeps_service_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A working service-key deployment that also has SUPABASE_ANON_KEY set must
    # not be switched into a scoped mode it has no login for.
    monkeypatch.setenv("SUPABASE_URL", _URL)
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", _SERVICE)
    monkeypatch.setenv("SUPABASE_ANON_KEY", _ANON)
    store = SupabaseStorage()
    assert store.scoped is False
    assert store._auth()["Authorization"] == f"Bearer {_SERVICE}"


@pytest.mark.parametrize("url", [None, "   "])
@pytest.mark.parametrize("mode", ["scoped", "service"])
def test_credentials_without_a_url_fail_the_export(
    monkeypatch: pytest.MonkeyPatch, tmp_path, url, mode
) -> None:
    # A dropped SUPABASE_URL must not turn a storage instance local-only (Codex round 3).
    if mode == "scoped":
        _scoped(monkeypatch)
    else:
        monkeypatch.setenv("SUPABASE_SERVICE_KEY", _SERVICE)
    if url is None:
        monkeypatch.delenv("SUPABASE_URL", raising=False)
    else:
        monkeypatch.setenv("SUPABASE_URL", url)
    assert storage_configured() is True
    export = tmp_path / "r.md"
    export.write_text("x", encoding="utf-8")
    with pytest.raises(StorageError, match="SUPABASE_URL not configured"):
        deliverable_files.persist(export, "Acme/r.md")


def test_an_anon_key_alone_fails_the_export_not_silently_local(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    # A login (or service key) lost in rotation while the URL and anon key remain:
    # exports must fail, not be recorded ready with only an ephemeral local copy
    # (Codex round 2). The anon key alone never selects scoped mode.
    monkeypatch.setenv("SUPABASE_URL", _URL)
    monkeypatch.setenv("SUPABASE_ANON_KEY", _ANON)
    assert storage_configured() is True
    with pytest.raises(StorageError, match="not configured"):
        SupabaseStorage()
    export = tmp_path / "r.md"
    export.write_text("x", encoding="utf-8")
    with pytest.raises(StorageError):
        deliverable_files.persist(export, "Acme/r.md")


@pytest.mark.parametrize("mode", ["scoped", "service"])
def test_credential_calls_never_follow_redirects(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    if mode == "scoped":
        _scoped(monkeypatch)
        rec = Recorder([_token(1), _resp(307, text="moved")])
    else:
        monkeypatch.setenv("SUPABASE_URL", _URL)
        monkeypatch.setenv("SUPABASE_SERVICE_KEY", _SERVICE)
        rec = Recorder([_resp(302, text="moved")])
    with patch("requests.post", rec), pytest.raises(StorageError, match="redirected"):
        SupabaseStorage().put_bytes(b"x", "k.txt", "text/plain")
    assert all(kw.get("allow_redirects") is False for _, kw in rec.calls)


def test_a_redirected_sign_in_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    _scoped(monkeypatch)
    rec = Recorder([_resp(308, text="moved")])
    with patch("requests.post", rec), pytest.raises(StorageError, match="redirected"):
        SupabaseStorage().put_bytes(b"x", "k.txt", "text/plain")
    assert rec.calls[0][1]["allow_redirects"] is False


def test_a_late_rejection_does_not_drop_a_renewed_token(monkeypatch: pytest.MonkeyPatch) -> None:
    _scoped(monkeypatch)
    with patch("requests.post", Recorder([_token(1)])):
        session = SupabaseStorage()._session
        assert session is not None and session.token() == "tok1"
    session._access = "tok2"  # another request already renewed it
    session.invalidate("tok1")  # the late rejection of the old token
    assert session._access == "tok2"
    session.invalidate("tok2")
    assert session._access is None


def test_a_half_rotated_credential_does_not_block_erasure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The password vanished: erasure must still see storage as in use, queue the
    # deletes and report the sweep incomplete, never raise.
    _scoped(monkeypatch)
    monkeypatch.delenv("SUPABASE_ANON_KEY")
    db = SimpleNamespace()
    with patch.object(deliverable_files, "_config_value", return_value=None):
        assert deliverable_files.storage_used(db) is True  # type: ignore[arg-type]
    assert deliverable_files.sweep_all() == (0, False)
    assert deliverable_files.delete_durable(["deliverables/a.md"]) == ["deliverables/a.md"]
