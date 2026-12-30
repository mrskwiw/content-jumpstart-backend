"""BUGS #344: document deliverables survive a redeploy.

Export files were written only to the app's local disk (``data/outputs``), which
Render wipes on every redeploy, while their rows still said "ready". Each export
now also gets a durable copy (Supabase Storage, keyed ``deliverables/<path>``),
and every read restores a missing local file from it. A "redeploy" here is
deleting the local file.

Storage is an in-memory stand-in, patched in as the module's ``durable_storage``;
the Supabase REST calls themselves are covered with ``requests`` mocked.
"""

from __future__ import annotations

import asyncio
import json
import uuid
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend.models import Client, Deliverable, Project, User
from backend.services import deliverable_files, workspace_wipe
from backend.services.media.storage import MediaStorage, StorageError, StoredObject, SupabaseStorage

MISSING_FILE_DETAIL = "This file is no longer available"
NOW = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)


class MemoryStore(MediaStorage):
    """In-memory durable store; can be told to fail reads, writes or deletes."""

    def __init__(self, *, fail_put=False, fail_get=False, fail_delete=()):
        self.objects: dict[str, bytes] = {}
        self.mimes: dict[str, str] = {}
        self.fail_put = fail_put
        self.fail_get = fail_get
        self.fail_delete = set(fail_delete)

    def put_bytes(self, data, key, mime):
        if self.fail_put:
            raise StorageError("Supabase upload 503")
        self.objects[key] = bytes(data)
        self.mimes[key] = mime
        return StoredObject(key=key, size_bytes=len(data), mime=mime)

    def get_bytes(self, key):
        if self.fail_get:
            raise StorageError("Supabase read 503")
        return self.objects.get(key)

    def delete_objects(self, keys):
        for key in keys:
            if key not in self.fail_delete:
                self.objects.pop(key, None)
        return [k for k in keys if k in self.fail_delete]


@pytest.fixture
def outputs_dir(tmp_path, monkeypatch) -> Path:
    """Point the CWD-relative ``data/outputs`` at ``tmp_path``."""
    monkeypatch.chdir(tmp_path)
    base = tmp_path / "data" / "outputs"
    base.mkdir(parents=True)
    return base


@pytest.fixture
def store(monkeypatch) -> MemoryStore:
    s = MemoryStore()
    monkeypatch.setattr(deliverable_files, "durable_storage", lambda: s)
    return s


@pytest.fixture
def no_store(monkeypatch):
    monkeypatch.setattr(deliverable_files, "durable_storage", lambda: None)


def _deliverable(db, project_id, client_id, *, path, fmt="docx", created_at=None):
    d = Deliverable(
        id=f"del-{uuid.uuid4().hex[:12]}",
        project_id=project_id,
        client_id=client_id,
        path=path,
        format=fmt,
        status="ready",
        file_size_bytes=10,
    )
    if created_at is not None:
        d.created_at = created_at
    db.add(d)
    db.commit()
    db.refresh(d)
    return d


# ── keys, paths and the store choice ─────────────────────────────────────────


def test_the_storage_key_is_the_deliverable_path_under_a_prefix():
    assert deliverable_files.storage_key("Acme/plan.docx") == "deliverables/Acme/plan.docx"
    assert deliverable_files.storage_key("Acme\\plan.docx") == "deliverables/Acme/plan.docx"


@pytest.mark.parametrize("bad", ["", "/etc/passwd", "../x.docx", "a/../../x"])
def test_a_path_that_could_escape_is_refused(bad):
    with pytest.raises(ValueError):
        deliverable_files.storage_key(bad)


def test_media_types_follow_the_extension():
    assert deliverable_files.media_type_for("a/b.pdf") == "application/pdf"
    assert deliverable_files.media_type_for("a/b.unknown") == "application/octet-stream"


def test_no_durable_store_without_supabase_settings(monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "k")  # pragma: allowlist secret
    assert deliverable_files.durable_storage() is None


def test_the_store_ignores_media_dry_run_and_picks_the_bucket(monkeypatch):
    """MEDIA_DRY_RUN must never swap in the stub, which stores nothing."""
    monkeypatch.setenv("MEDIA_DRY_RUN", "true")
    monkeypatch.setenv("SUPABASE_URL", "https://x.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "k")  # pragma: allowlist secret
    monkeypatch.delenv("DELIVERABLE_STORAGE_BUCKET", raising=False)
    monkeypatch.delenv("MEDIA_STORAGE_BUCKET", raising=False)
    store = deliverable_files.durable_storage()
    assert isinstance(store, SupabaseStorage) and store.bucket == "media"
    monkeypatch.setenv("MEDIA_STORAGE_BUCKET", "assets")
    assert deliverable_files.durable_storage().bucket == "assets"
    monkeypatch.setenv("DELIVERABLE_STORAGE_BUCKET", "docs")
    assert deliverable_files.durable_storage().bucket == "docs"


class TestBucket:
    def _store(self, monkeypatch, bucket):
        monkeypatch.setenv("SUPABASE_URL", "https://x.supabase.co")
        monkeypatch.setenv("SUPABASE_SERVICE_KEY", "k")  # pragma: allowlist secret
        monkeypatch.setenv("DELIVERABLE_STORAGE_BUCKET", bucket)
        return deliverable_files.durable_storage()

    @pytest.mark.parametrize(
        "status,body", [(200, '{"name":"b"}'), (400, '{"message":"The resource already exists"}')]
    )
    def test_created_or_existing_is_ready_and_checked_once(self, monkeypatch, status, body):
        store = self._store(monkeypatch, f"b-{uuid.uuid4().hex[:6]}")
        resp = SimpleNamespace(status_code=status, text=body)
        with patch("requests.post", return_value=resp) as post:
            deliverable_files._ensure_bucket(store)
            deliverable_files._ensure_bucket(store)
        assert post.call_count == 1
        assert post.call_args.kwargs["json"]["public"] is False

    def test_another_error_raises(self, monkeypatch):
        store = self._store(monkeypatch, f"b-{uuid.uuid4().hex[:6]}")
        with patch("requests.post", return_value=SimpleNamespace(status_code=403, text="denied")):
            with pytest.raises(StorageError):
                deliverable_files._ensure_bucket(store)

    def test_a_network_error_raises(self, monkeypatch):
        import requests

        store = self._store(monkeypatch, f"b-{uuid.uuid4().hex[:6]}")
        with patch("requests.post", side_effect=requests.ConnectionError("down")):
            with pytest.raises(StorageError):
                deliverable_files._ensure_bucket(store)

    def test_a_non_supabase_store_needs_no_bucket(self):
        deliverable_files._ensure_bucket(MemoryStore())  # no network, no error


# ── writing: every export gets a durable copy ────────────────────────────────


def test_persist_uploads_with_key_and_type(tmp_path, store):
    f = tmp_path / "plan.pdf"
    f.write_bytes(b"%PDF delivered")
    assert deliverable_files.persist(f, "Acme/plan.pdf") is True
    assert store.objects["deliverables/Acme/plan.pdf"] == b"%PDF delivered"
    assert store.mimes["deliverables/Acme/plan.pdf"] == "application/pdf"


def test_persist_without_a_store_warns_and_keeps_local(tmp_path, no_store, caplog):
    f = tmp_path / "plan.txt"
    f.write_bytes(b"x")
    with caplog.at_level("WARNING"):
        assert deliverable_files.persist(f, "Acme/plan.txt") is False
    assert "lost at the next redeploy" in caplog.text


def test_an_export_is_stored_durably(outputs_dir, store):
    from backend.services.export_service import generate_export_file

    client = SimpleNamespace(name="Acme")
    path, size = asyncio.run(
        generate_export_file(
            posts=[], client=client, project=None, format="csv", relative_path="Acme/posts.csv"
        )
    )
    assert path.is_file() and size == path.stat().st_size
    assert store.objects["deliverables/Acme/posts.csv"] == path.read_bytes()


def test_a_failed_upload_fails_the_export_and_keeps_no_file(outputs_dir, monkeypatch):
    """A deliverable that would vanish at the next redeploy is never recorded."""
    from backend.services.export_service import generate_export_file

    monkeypatch.setattr(deliverable_files, "durable_storage", lambda: MemoryStore(fail_put=True))
    with pytest.raises(StorageError):
        asyncio.run(
            generate_export_file(
                posts=[],
                client=SimpleNamespace(name="Acme"),
                project=None,
                format="csv",
                relative_path="Acme/posts.csv",
            )
        )
    assert not (outputs_dir / "Acme" / "posts.csv").exists()


def test_the_durable_key_follows_the_actual_file_name(outputs_dir, store, monkeypatch):
    """The writer may change the extension (docx -> txt fallback): store what was written."""
    from backend.services import export_service

    async def writer(*args, **kwargs):
        p = outputs_dir / "Acme" / "plan.txt"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"fallback text")
        return p, 13

    monkeypatch.setattr(export_service, "_write_export_file", writer)
    asyncio.run(
        export_service.generate_export_file(
            posts=[], client=None, project=None, format="docx", relative_path="Acme/plan.docx"
        )
    )
    assert list(store.objects) == ["deliverables/Acme/plan.txt"]


# ── reading: a missing local file is restored ────────────────────────────────


def test_ensure_local_prefers_the_local_file(outputs_dir, store):
    f = outputs_dir / "Acme" / "plan.docx"
    f.parent.mkdir(parents=True)
    f.write_bytes(b"local")
    store.fail_get = True  # never consulted
    assert deliverable_files.ensure_local("Acme/plan.docx") == Path("data/outputs/Acme/plan.docx")


def test_ensure_local_restores_with_the_creation_time(outputs_dir, store):
    store.objects["deliverables/Acme/plan.docx"] = b"delivered bytes"
    made = datetime(2026, 10, 30, 9, 0, tzinfo=timezone.utc)
    path = deliverable_files.ensure_local("Acme/plan.docx", written_at=made)
    assert path is not None and path.read_bytes() == b"delivered bytes"
    assert int(path.stat().st_mtime) == int(made.timestamp())
    assert not list(path.parent.glob("*.restoring"))


def test_ensure_local_is_none_when_the_file_exists_nowhere(outputs_dir, store):
    assert deliverable_files.ensure_local("Acme/gone.docx") is None


def test_ensure_local_is_none_without_a_store(outputs_dir, no_store):
    assert deliverable_files.ensure_local("Acme/gone.docx") is None


def test_ensure_local_raises_on_a_storage_failure(outputs_dir, store):
    store.fail_get = True
    with pytest.raises(StorageError):
        deliverable_files.ensure_local("Acme/plan.docx")


class TestDownloadAfterRedeploy:
    def test_a_wiped_file_downloads_from_the_durable_copy(
        self, client, db_session, test_user_headers, test_project, test_client, outputs_dir, store
    ):
        store.objects["deliverables/Acme/plan.docx"] = b"PK delivered on Oct 30"
        d = _deliverable(db_session, test_project.id, test_client.id, path="Acme/plan.docx")

        resp = client.get(f"/api/deliverables/{d.id}/download", headers=test_user_headers)

        assert resp.status_code == 200, resp.text
        assert resp.content == b"PK delivered on Oct 30"
        assert resp.headers["content-type"].startswith(
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        )
        assert (outputs_dir / "Acme" / "plan.docx").read_bytes() == b"PK delivered on Oct 30"

    def test_lost_everywhere_is_still_a_404(
        self, client, db_session, test_user_headers, test_project, test_client, outputs_dir, store
    ):
        d = _deliverable(db_session, test_project.id, test_client.id, path="Acme/gone.docx")
        resp = client.get(f"/api/deliverables/{d.id}/download", headers=test_user_headers)
        assert resp.status_code == 404
        assert resp.json()["detail"] == MISSING_FILE_DETAIL

    def test_storage_down_is_a_502_not_a_lost_file(
        self, client, db_session, test_user_headers, test_project, test_client, outputs_dir, store
    ):
        store.fail_get = True
        d = _deliverable(db_session, test_project.id, test_client.id, path="Acme/plan.docx")
        resp = client.get(f"/api/deliverables/{d.id}/download", headers=test_user_headers)
        assert resp.status_code == 502
        assert "temporarily unavailable" in resp.json()["detail"]

    def test_an_escaping_path_is_forbidden(
        self, client, db_session, test_user_headers, test_project, test_client, outputs_dir, store
    ):
        d = _deliverable(db_session, test_project.id, test_client.id, path="../../etc/passwd")
        resp = client.get(f"/api/deliverables/{d.id}/download", headers=test_user_headers)
        assert resp.status_code == 403

    def test_the_preview_is_restored_too(
        self, client, db_session, test_user_headers, test_project, test_client, outputs_dir, store
    ):
        store.objects["deliverables/Acme/plan.txt"] = b"Thirty posts for Acme"
        made = datetime(2026, 10, 30, 9, 0, tzinfo=timezone.utc)
        d = _deliverable(
            db_session,
            test_project.id,
            test_client.id,
            path="Acme/plan.txt",
            fmt="txt",
            created_at=made,
        )
        resp = client.get(f"/api/deliverables/{d.id}/details", headers=test_user_headers)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        preview = body.get("filePreview") or body.get("file_preview")
        assert preview == "Thirty posts for Acme"
        modified = body.get("fileModifiedAt") or body.get("file_modified_at")
        assert modified and modified.startswith("2026-10-30")

    def test_a_preview_with_storage_down_is_empty_not_an_error(
        self, client, db_session, test_user_headers, test_project, test_client, outputs_dir, store
    ):
        store.fail_get = True
        d = _deliverable(
            db_session, test_project.id, test_client.id, path="Acme/plan.txt", fmt="txt"
        )
        resp = client.get(f"/api/deliverables/{d.id}/details", headers=test_user_headers)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert (body.get("filePreview") or body.get("file_preview")) is None


def test_delete_and_read_durable(store):
    store.objects["deliverables/a.txt"] = b"a"
    assert deliverable_files.read_durable("deliverables/a.txt") == b"a"
    store.fail_delete = {"deliverables/b.txt"}
    assert deliverable_files.delete_durable(["deliverables/a.txt", "deliverables/b.txt"]) == [
        "deliverables/b.txt"
    ]
    assert deliverable_files.delete_durable([]) == []


def test_delete_durable_keeps_keys_pending_when_unavailable(monkeypatch):
    monkeypatch.setattr(deliverable_files, "durable_storage", lambda: None)
    assert deliverable_files.delete_durable(["deliverables/a"]) == ["deliverables/a"]
    assert deliverable_files.read_durable("deliverables/a") is None

    class Down(MemoryStore):
        def delete_objects(self, keys):
            raise StorageError("503")

    monkeypatch.setattr(deliverable_files, "durable_storage", lambda: Down())
    assert deliverable_files.delete_durable(["deliverables/a"]) == ["deliverables/a"]


# ── workspace wipe: durable copies are exported and erased too ───────────────


class _MediaStore:
    def delete_objects(self, keys):
        return []

    def get_bytes(self, key):
        return b"media"


def _workspace(db):
    db.add(User(id="u-admin", email="o@x.example", hashed_password="x", is_superuser=True))
    db.flush()
    db.add(Client(id="c-1", user_id="u-admin", name="Acme"))
    db.add(Project(id="p-1", user_id="u-admin", client_id="c-1", name="Launch"))
    db.flush()
    db.add_all(
        [
            Deliverable(
                id="d-1", project_id="p-1", client_id="c-1", format="docx", path="acme/a.docx"
            ),
            Deliverable(
                id="d-2", project_id="p-1", client_id="c-1", format="pdf", path="acme/b.pdf"
            ),
            Deliverable(
                id="d-v", project_id="p-1", client_id="c-1", format="video", path="media/u/j/v.mp4"
            ),
        ]
    )
    db.commit()


def test_the_plan_counts_durable_copies_and_requires_the_files_export(db_session, tmp_path, store):
    _workspace(db_session)
    plan = workspace_wipe.wipe_plan(db_session, now=NOW, outputs_dir=tmp_path)
    assert plan["files"]["deliverable_objects"] == 2
    assert plan["export"]["files_required"] is True


def test_no_store_means_no_durable_copies_to_count(db_session, tmp_path, no_store):
    _workspace(db_session)
    plan = workspace_wipe.wipe_plan(db_session, now=NOW, outputs_dir=tmp_path)
    assert plan["files"]["deliverable_objects"] == 0


def test_the_files_export_includes_wiped_deliverables_once(db_session, tmp_path, store):
    _workspace(db_session)
    (tmp_path / "acme").mkdir()
    (tmp_path / "acme" / "a.docx").write_bytes(b"local a")  # still on disk
    store.objects["deliverables/acme/a.docx"] = b"durable a"
    store.objects["deliverables/acme/b.pdf"] = b"durable b"  # disk copy wiped

    path, _, manifest = workspace_wipe.build_files_archive(
        db_session, storage=_MediaStore(), outputs_dir=tmp_path
    )
    try:
        with zipfile.ZipFile(path) as z:
            assert z.read("deliverables/acme/a.docx") == b"local a"
            assert z.read("deliverables/acme/b.pdf") == b"durable b"
            assert [n for n in z.namelist() if n.startswith("deliverables/")].count(
                "deliverables/acme/a.docx"
            ) == 1
            assert json.loads(z.read("manifest.json"))["missing"] == []
        assert sorted(manifest["local_files"]) == ["acme/a.docx", "acme/b.pdf"]
    finally:
        path.unlink()


def test_a_deliverable_lost_everywhere_is_listed_missing(db_session, tmp_path, store):
    _workspace(db_session)
    path, _, manifest = workspace_wipe.build_files_archive(
        db_session, storage=_MediaStore(), outputs_dir=tmp_path
    )
    path.unlink()
    assert sorted(manifest["missing"]) == ["deliverables/acme/a.docx", "deliverables/acme/b.pdf"]


def _close_and_erase(db, tmp_path):
    for kind, eid in (("data", "exp-1"), ("files", "fexp-1")):
        workspace_wipe.record_full_export(
            db, actor_id="u-admin", export_id=eid, kind=kind, now=NOW - timedelta(hours=1)
        )
    workspace_wipe.close_workspace(
        db,
        actor_id="u-admin",
        confirm=workspace_wipe.CONFIRM_PHRASE,
        export_id="exp-1",
        files_export_id="fexp-1",
        now=NOW,
        outputs_dir=tmp_path,
    )
    return workspace_wipe.erase_due_workspace(
        db,
        now=NOW + timedelta(days=workspace_wipe.RECOVERY_DAYS, hours=1),
        storage=_MediaStore(),
        outputs_dir=tmp_path,
    )


def test_the_wipe_erases_durable_copies_and_retries_failures(db_session, tmp_path, store):
    _workspace(db_session)
    store.objects["deliverables/acme/a.docx"] = b"a"
    store.objects["deliverables/acme/b.pdf"] = b"b"
    store.fail_delete = {"deliverables/acme/b.pdf"}

    result = _close_and_erase(db_session, tmp_path)

    assert result["deliverable_objects_deleted"] == 1
    assert result["pending_deliverable_keys"] == ["deliverables/acme/b.pdf"]
    assert "deliverables/acme/a.docx" not in store.objects

    store.fail_delete = set()
    retried = workspace_wipe.retry_pending_file_purge(db_session, storage=_MediaStore())
    assert retried is not None
    assert retried["deliverable_objects_deleted"] == 2
    assert retried["pending_deliverable_keys"] == []
    assert store.objects == {}
    assert workspace_wipe.retry_pending_file_purge(db_session, storage=_MediaStore()) is None


def test_the_close_needs_the_files_export_when_only_durable_copies_exist(
    db_session, tmp_path, store
):
    _workspace(db_session)
    workspace_wipe.record_full_export(
        db_session, actor_id="u-admin", export_id="exp-1", kind="data", now=NOW - timedelta(hours=1)
    )
    with pytest.raises(workspace_wipe.WipeRefused):
        workspace_wipe.close_workspace(
            db_session,
            actor_id="u-admin",
            confirm=workspace_wipe.CONFIRM_PHRASE,
            export_id="exp-1",
            now=NOW,
            outputs_dir=tmp_path,
        )


def test_an_unusable_deliverable_path_is_skipped_by_the_wipe(db_session, tmp_path, store):
    _workspace(db_session)
    db_session.add(
        Deliverable(id="d-x", project_id="p-1", client_id="c-1", format="txt", path="../x.txt")
    )
    db_session.commit()
    assert workspace_wipe._deliverable_keys(db_session) == [
        "deliverables/acme/a.docx",
        "deliverables/acme/b.pdf",
    ]


def test_the_agent_tool_restores_a_wiped_file(
    outputs_dir, store, db_session, test_project, test_client
):
    from agent.tools import AgentTools

    store.objects["deliverables/Acme/plan.docx"] = b"x"
    d = _deliverable(db_session, test_project.id, test_client.id, path="Acme/plan.docx")
    tools = AgentTools.__new__(AgentTools)
    other = MagicMock(wraps=db_session)
    other.close = MagicMock()  # the test's session stays open
    with patch.object(AgentTools, "_get_backend_session", return_value=other, create=True):
        found = tools.get_deliverable_download_path(d.id)
    assert found["success"] is True, found
    assert Path(found["file_path"]).read_bytes() == b"x"

    gone = _deliverable(db_session, test_project.id, test_client.id, path="Acme/gone.docx")
    with patch.object(AgentTools, "_get_backend_session", return_value=other, create=True):
        assert tools.get_deliverable_download_path(gone.id)["success"] is False
