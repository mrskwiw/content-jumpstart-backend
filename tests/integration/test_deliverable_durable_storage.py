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

    def list_keys(self, prefix):
        if self.fail_get:
            raise StorageError("Supabase list 503")
        return [k for k in self.objects if k.startswith(prefix.rstrip("/") + "/")]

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
    for var in (
        "SUPABASE_URL",
        "SUPABASE_SERVICE_KEY",
        "SUPABASE_STORAGE_EMAIL",
        "SUPABASE_STORAGE_PASSWORD",
        "SUPABASE_ANON_KEY",
    ):
        monkeypatch.delenv(var, raising=False)
    assert deliverable_files.durable_storage() is None


def test_a_key_without_a_url_refuses_rather_than_going_local_only(monkeypatch):
    # A dropped SUPABASE_URL must fail exports, not record them ready with only an
    # ephemeral local copy (Codex round 3 on the scoped-storage change).
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "k")  # pragma: allowlist secret
    with pytest.raises(StorageError, match="SUPABASE_URL not configured"):
        deliverable_files.durable_storage()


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
    assert path.name.startswith("posts_") and path.suffix == ".csv"
    rel = path.relative_to(Path("data/outputs")).as_posix()
    assert store.objects[f"deliverables/{rel}"] == path.read_bytes()


def test_two_exports_of_the_same_name_never_share_a_file(outputs_dir, store):
    """Same-named projects exporting in the same second used to overwrite each other."""
    from backend.services.export_service import generate_export_file

    def export():
        return asyncio.run(
            generate_export_file(
                posts=[],
                client=SimpleNamespace(name="Acme"),
                project=None,
                format="csv",
                relative_path="Acme/Acme_20261229_120000_deliverable.csv",
            )
        )

    first, _ = export()
    second, _ = export()
    assert first != second and first.is_file() and second.is_file()
    assert len(store.objects) == 2


def test_an_export_with_a_session_marks_the_instance_as_storing(
    outputs_dir, store, db_session, monkeypatch
):
    from backend.services.export_service import generate_export_file

    monkeypatch.setattr(deliverable_files, "durable_storage", lambda: store)
    asyncio.run(
        generate_export_file(
            posts=[],
            client=SimpleNamespace(name="Acme"),
            project=None,
            format="csv",
            relative_path="Acme/p.csv",
            db=db_session,
        )
    )
    db_session.commit()
    monkeypatch.setattr(deliverable_files, "durable_storage", lambda: None)  # creds gone
    assert deliverable_files.storage_used(db_session) is True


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


def test_the_wipe_sweeps_every_copy_and_retries_failures(db_session, tmp_path, store):
    _workspace(db_session)
    store.objects["deliverables/acme/a.docx"] = b"a"
    store.objects["deliverables/acme/b.pdf"] = b"b"
    store.objects["deliverables/gone-client/orphan.txt"] = b"row already deleted"
    store.objects["media/u/j/v.mp4"] = b"not a deliverable"
    store.fail_delete = {"deliverables/acme/b.pdf"}

    result = _close_and_erase(db_session, tmp_path)

    assert result["deliverable_objects_deleted"] == 2
    assert result["deliverable_sweep_pending"] is True
    assert set(store.objects) == {"deliverables/acme/b.pdf", "media/u/j/v.mp4"}

    store.fail_delete = set()
    retried = workspace_wipe.retry_pending_file_purge(db_session, storage=_MediaStore())
    assert retried is not None
    assert retried["deliverable_objects_deleted"] == 3
    assert retried["deliverable_sweep_pending"] is False
    assert set(store.objects) == {"media/u/j/v.mp4"}
    assert workspace_wipe.retry_pending_file_purge(db_session, storage=_MediaStore()) is None


def test_erasure_without_credentials_keeps_the_sweep_pending(db_session, tmp_path, monkeypatch):
    """Copies made under earlier credentials are still erased once they return."""
    store = MemoryStore()
    store.objects["deliverables/acme/a.docx"] = b"a"
    _workspace(db_session)
    deliverable_files.mark_storage_used(db_session)
    db_session.commit()
    monkeypatch.setattr(deliverable_files, "durable_storage", lambda: None)

    result = _close_and_erase(db_session, tmp_path)
    assert result["deliverable_sweep_pending"] is True

    monkeypatch.setattr(deliverable_files, "durable_storage", lambda: store)
    retried = workspace_wipe.retry_pending_file_purge(db_session, storage=_MediaStore())
    assert retried["deliverable_sweep_pending"] is False and store.objects == {}


def test_a_failed_listing_keeps_the_sweep_pending(monkeypatch):
    monkeypatch.setattr(deliverable_files, "durable_storage", lambda: MemoryStore(fail_get=True))
    assert deliverable_files.sweep_all() == (0, False)


def test_the_files_export_refuses_when_copies_exist_but_cannot_be_read(
    db_session, tmp_path, monkeypatch
):
    _workspace(db_session)
    deliverable_files.mark_storage_used(db_session)
    db_session.commit()
    monkeypatch.setattr(deliverable_files, "durable_storage", lambda: None)
    with pytest.raises(StorageError):
        workspace_wipe.build_files_archive(db_session, storage=_MediaStore(), outputs_dir=tmp_path)


def test_erasure_drops_the_delete_queue(db_session, tmp_path, store):
    """Queued keys name clients; the sweep covers them, so the queue must go."""
    _workspace(db_session)
    deliverable_files.queue_deletes(db_session, ["deliverables/acme/x.docx"])
    db_session.commit()
    _close_and_erase(db_session, tmp_path)
    queued = deliverable_files._config_value(db_session, deliverable_files.DELETE_QUEUE_KEY)
    assert json.loads(queued) == []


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


# ── client hard delete, discarded exports, the storage adapter ───────────────


def test_a_client_hard_delete_deletes_its_copies_and_queues_failures(
    client, db_session, test_user_headers, test_project, test_client, outputs_dir, store
):
    _deliverable(db_session, test_project.id, test_client.id, path="Acme/a.docx")
    _deliverable(db_session, test_project.id, test_client.id, path="Acme/b.pdf", fmt="pdf")
    _deliverable(db_session, test_project.id, test_client.id, path="media/u/j/v.mp4", fmt="video")
    store.objects.update(
        {"deliverables/Acme/a.docx": b"a", "deliverables/Acme/b.pdf": b"b", "media/u/j/v.mp4": b"v"}
    )
    store.fail_delete = {"deliverables/Acme/b.pdf"}
    (outputs_dir / "Acme").mkdir()
    (outputs_dir / "Acme" / "a.docx").write_bytes(b"a")

    resp = client.delete(f"/api/clients/{test_client.id}?force=true", headers=test_user_headers)

    assert resp.status_code in (200, 204), resp.text
    assert set(store.objects) == {"deliverables/Acme/b.pdf", "media/u/j/v.mp4"}
    assert not (outputs_dir / "Acme" / "a.docx").exists()
    db_session.expire_all()
    queued = deliverable_files._config_value(db_session, deliverable_files.DELETE_QUEUE_KEY)
    assert json.loads(queued) == ["deliverables/Acme/b.pdf"]

    store.fail_delete = set()  # the hourly loop's retry
    assert deliverable_files.drain_delete_queue(db_session) == {"deleted": 1, "pending": 0}
    assert set(store.objects) == {"media/u/j/v.mp4"}
    assert deliverable_files.drain_delete_queue(db_session) is None


def test_the_hourly_loop_drains_the_queue(db_session, store, monkeypatch):
    from backend.services import account_erasure

    store.objects["deliverables/Acme/a.docx"] = b"a"
    deliverable_files.queue_deletes(db_session, ["deliverables/Acme/a.docx"])
    db_session.commit()
    monkeypatch.setattr(account_erasure, "SessionLocal", lambda: _NoClose(db_session))
    account_erasure._tick()
    assert store.objects == {}


class _NoClose:
    """The test's session, handed to code that closes what it opens."""

    def __init__(self, db):
        self._db = db

    def __getattr__(self, name):
        return getattr(self._db, name)

    def close(self):
        pass


def test_a_discarded_export_leaves_no_file_anywhere(outputs_dir, store):
    f = outputs_dir / "Acme" / "p.csv"
    f.parent.mkdir()
    f.write_bytes(b"x")
    store.objects["deliverables/Acme/p.csv"] = b"x"
    deliverable_files.discard(Path("data/outputs/Acme/p.csv"))
    assert not f.exists() and store.objects == {}
    deliverable_files.discard(None)  # nothing exported yet: no-op
    deliverable_files.discard(Path("/elsewhere/x.csv"))  # never outside data/outputs


def test_a_failed_row_insert_discards_the_export(
    client, db_session, test_user_headers, test_client, outputs_dir, store, monkeypatch
):
    """A research report whose deliverable row can't be saved leaves no copy behind."""
    from backend.routers import deliverables as router

    async def fake_export(**kwargs):
        p = outputs_dir / "Acme" / "r.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"report")
        store.objects["deliverables/Acme/r.md"] = b"report"
        return p.resolve(), 6

    monkeypatch.setattr(router, "generate_export_file", fake_export)
    monkeypatch.setattr(router, "Deliverable", MagicMock(side_effect=RuntimeError("db down")))
    resp = client.post(
        "/api/deliverables/from-research",
        params={"client_id": test_client.id, "tools": "business_report", "format": "md"},
        headers=test_user_headers,
    )
    assert resp.status_code == 500
    assert store.objects == {} and not (outputs_dir / "Acme" / "r.md").exists()


def test_supabase_keys_are_percent_encoded_in_urls(monkeypatch):
    """A '#' in a project name must not truncate the object key."""
    monkeypatch.setenv("SUPABASE_URL", "https://x.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "k")  # pragma: allowlist secret
    store = SupabaseStorage()
    ok = SimpleNamespace(status_code=200, text="", content=b"x", json=lambda: {})
    with (
        patch("requests.post", return_value=ok) as post,
        patch("requests.get", return_value=ok) as get,
    ):
        store.put_bytes(b"x", "deliverables/Launch#2/a b?.docx", "text/plain")
        store.get_bytes("deliverables/Launch#2/a b?.docx")
    assert post.call_args.args[0].endswith("/deliverables/Launch%232/a%20b%3F.docx")
    assert get.call_args.args[0].endswith("/deliverables/Launch%232/a%20b%3F.docx")


def test_supabase_listing_walks_folders_and_pages(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://x.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "k")  # pragma: allowlist secret
    store = SupabaseStorage()
    page1 = [{"name": f"f{i}.txt", "id": str(i)} for i in range(1000)]
    pages = {
        ("deliverables", 0): [{"name": "Acme", "id": None}],
        ("deliverables/Acme", 0): page1,
        ("deliverables/Acme", 1000): [{"name": "last.txt", "id": "x"}],
    }

    def fake_post(url, headers, json, timeout, allow_redirects=True):
        return SimpleNamespace(
            status_code=200, text="", json=lambda: pages[(json["prefix"], json["offset"])]
        )

    with patch("requests.post", side_effect=fake_post):
        keys = store.list_keys("deliverables")
    assert len(keys) == 1001 and "deliverables/Acme/last.txt" in keys


def test_supabase_listing_errors_raise(monkeypatch):
    import requests

    monkeypatch.setenv("SUPABASE_URL", "https://x.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "k")  # pragma: allowlist secret
    store = SupabaseStorage()
    with patch("requests.post", return_value=SimpleNamespace(status_code=500, text="boom")):
        with pytest.raises(StorageError):
            store.list_keys("deliverables")
    with patch("requests.post", side_effect=requests.ConnectionError("down")):
        with pytest.raises(StorageError):
            store.list_keys("deliverables")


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


# ── Codex review of b3babd0c (round 2) ───────────────────────────────────────


def test_a_drain_keeps_keys_queued_while_it_was_deleting(db_session, monkeypatch):
    from sqlalchemy.orm import Session

    class Racing(MemoryStore):
        def delete_objects(self, keys):
            other = Session(bind=db_session.get_bind())
            try:  # another request queues a key mid-drain
                deliverable_files.queue_deletes(other, ["deliverables/B/late.docx"])
                other.commit()
            finally:
                other.close()
            return super().delete_objects(keys)

    store = Racing()
    monkeypatch.setattr(deliverable_files, "durable_storage", lambda: store)
    deliverable_files.queue_deletes(db_session, ["deliverables/A/a.docx"])
    db_session.commit()

    assert deliverable_files.drain_delete_queue(db_session) == {"deleted": 1, "pending": 1}
    queued = deliverable_files._config_value(db_session, deliverable_files.DELETE_QUEUE_KEY)
    assert json.loads(queued) == ["deliverables/B/late.docx"]


def test_a_hard_delete_keeps_a_file_another_client_still_uses(
    client, db_session, test_user_headers, test_project, test_client, test_user, outputs_dir, store
):
    other = Client(id=f"c-{uuid.uuid4().hex[:6]}", user_id=test_user.id, name="Other")
    db_session.add(other)
    db_session.commit()
    _deliverable(db_session, test_project.id, test_client.id, path="Shared/legacy.docx")
    _deliverable(db_session, None, other.id, path="Shared/legacy.docx")
    store.objects["deliverables/Shared/legacy.docx"] = b"still used"

    resp = client.delete(f"/api/clients/{test_client.id}?force=true", headers=test_user_headers)

    assert resp.status_code in (200, 204), resp.text
    assert store.objects == {"deliverables/Shared/legacy.docx": b"still used"}


def test_a_failed_discard_is_queued_for_retry(outputs_dir, db_session, monkeypatch):
    store = MemoryStore(fail_delete={"deliverables/Acme/p.csv"})
    store.objects["deliverables/Acme/p.csv"] = b"x"
    monkeypatch.setattr(deliverable_files, "durable_storage", lambda: store)
    (outputs_dir / "Acme").mkdir()
    (outputs_dir / "Acme" / "p.csv").write_bytes(b"x")

    deliverable_files.discard(Path("data/outputs/Acme/p.csv"), db_session)

    queued = deliverable_files._config_value(db_session, deliverable_files.DELETE_QUEUE_KEY)
    assert json.loads(queued) == ["deliverables/Acme/p.csv"]


def test_a_failed_discard_without_a_session_only_logs(outputs_dir, monkeypatch, caplog):
    monkeypatch.setattr(
        deliverable_files,
        "durable_storage",
        lambda: MemoryStore(fail_delete={"deliverables/Acme/p.csv"}),
    )
    with caplog.at_level("WARNING"):
        deliverable_files.discard(Path("data/outputs/Acme/p.csv"))
    assert "queued" in caplog.text


def test_without_credentials_a_files_export_complete_on_disk_succeeds(
    db_session, tmp_path, monkeypatch
):
    _workspace(db_session)
    deliverable_files.mark_storage_used(db_session)
    db_session.commit()
    monkeypatch.setattr(deliverable_files, "durable_storage", lambda: None)
    (tmp_path / "acme").mkdir()
    (tmp_path / "acme" / "a.docx").write_bytes(b"a")
    (tmp_path / "acme" / "b.pdf").write_bytes(b"b")
    path, _, manifest = workspace_wipe.build_files_archive(
        db_session, storage=_MediaStore(), outputs_dir=tmp_path
    )
    path.unlink()
    assert sorted(manifest["local_files"]) == ["acme/a.docx", "acme/b.pdf"]


# ── Codex review of c1d130e9 (round 3) ───────────────────────────────────────


def test_the_queue_row_exists_once_and_survives_draining(db_session, store):
    from backend.models import InstanceConfig

    deliverable_files.queue_deletes(db_session, ["deliverables/A/a.docx"])
    deliverable_files.queue_deletes(db_session, ["deliverables/A/b.docx"])
    db_session.commit()
    store.objects.update({"deliverables/A/a.docx": b"a", "deliverables/A/b.docx": b"b"})
    assert deliverable_files.drain_delete_queue(db_session) == {"deleted": 2, "pending": 0}
    rows = db_session.query(InstanceConfig).filter(
        InstanceConfig.key == deliverable_files.DELETE_QUEUE_KEY
    )
    assert [r.value for r in rows] == ["[]"]
    assert deliverable_files.drain_delete_queue(db_session) is None


def test_a_concurrently_created_queue_row_is_reused(db_session, store, monkeypatch):
    """The loser of the create race takes the existing row instead of failing."""
    from backend.models import InstanceConfig

    real = deliverable_files._config_value
    calls = {"n": 0}

    def first_says_missing(db, key, *, lock=False):
        calls["n"] += 1
        if calls["n"] == 1:
            db_session.add(InstanceConfig(key=key, value="[]", is_encrypted=False))
            db_session.flush()  # "another transaction" created it meanwhile
            return None
        return real(db, key, lock=lock)

    monkeypatch.setattr(deliverable_files, "_config_value", first_says_missing)
    deliverable_files.queue_deletes(db_session, ["deliverables/A/a.docx"])
    monkeypatch.setattr(deliverable_files, "_config_value", real)
    db_session.commit()
    queued = deliverable_files._config_value(db_session, deliverable_files.DELETE_QUEUE_KEY)
    assert json.loads(queued) == ["deliverables/A/a.docx"]


def test_a_queued_key_alone_makes_the_wipe_sweep(db_session, tmp_path, monkeypatch):
    """A failed first upload's retry must survive a wipe with credentials gone."""
    _workspace(db_session)
    deliverable_files.queue_deletes(db_session, ["deliverables/acme/orphan.docx"])
    db_session.commit()
    monkeypatch.setattr(deliverable_files, "durable_storage", lambda: None)
    result = _close_and_erase(db_session, tmp_path)
    assert result["deliverable_sweep_pending"] is True


def test_the_second_owner_of_a_shared_file_deletes_it(
    client, db_session, test_user_headers, test_project, test_client, test_user, outputs_dir, store
):
    """Deleted one after the other, the last owner removes the shared legacy file."""
    other = Client(id=f"c-{uuid.uuid4().hex[:6]}", user_id=test_user.id, name="Other")
    db_session.add(other)
    db_session.commit()
    _deliverable(db_session, test_project.id, test_client.id, path="Shared/legacy.docx")
    _deliverable(db_session, None, other.id, path="Shared/legacy.docx")
    store.objects["deliverables/Shared/legacy.docx"] = b"x"

    first = client.delete(f"/api/clients/{test_client.id}?force=true", headers=test_user_headers)
    assert first.status_code in (200, 204) and store.objects
    second = client.delete(f"/api/clients/{other.id}?force=true", headers=test_user_headers)
    assert second.status_code in (200, 204), second.text
    assert store.objects == {}


# ── Codex review of 19fb8aa7 (round 4) ───────────────────────────────────────


def test_a_local_only_discard_queues_nothing_and_sets_no_flag(outputs_dir, db_session, no_store):
    (outputs_dir / "Acme").mkdir()
    (outputs_dir / "Acme" / "p.csv").write_bytes(b"x")
    deliverable_files.discard(Path("data/outputs/Acme/p.csv"), db_session)
    assert not (outputs_dir / "Acme" / "p.csv").exists()
    assert deliverable_files.queue_pending(db_session) is False
    assert deliverable_files.storage_used(db_session) is False


def test_losing_the_flag_create_race_reuses_the_winners_row(db_session):
    """Two first exports at once: the second insert conflicts and must not fail."""
    from backend.models import InstanceConfig

    class MissesOnce:
        """The session, except the first config lookup misses (the race window)."""

        def __init__(self, db):
            self._db, self._missed = db, False

        def query(self, *args):
            q = self._db.query(*args)
            if not self._missed:
                self._missed = True
                self._db.add(
                    InstanceConfig(
                        key=deliverable_files.USED_FLAG_KEY, value="true", is_encrypted=False
                    )
                )
                self._db.flush()  # the winner's row lands now
                return MagicMock(filter=lambda *a: MagicMock(first=lambda: None))
            return q

        def __getattr__(self, name):
            return getattr(self._db, name)

    deliverable_files._set_config(MissesOnce(db_session), deliverable_files.USED_FLAG_KEY, "true")
    db_session.commit()
    rows = db_session.query(InstanceConfig).filter(
        InstanceConfig.key == deliverable_files.USED_FLAG_KEY
    )
    assert [r.value for r in rows] == ["true"]


def test_a_queue_without_the_flag_still_makes_the_wipe_sweep(db_session, tmp_path, no_store):
    """A queue seeded by an older build (no flag) is not silently dropped by erase."""
    from backend.models import InstanceConfig

    _workspace(db_session)
    db_session.add(
        InstanceConfig(
            key=deliverable_files.DELETE_QUEUE_KEY,
            value='["deliverables/acme/old.docx"]',
            is_encrypted=False,
        )
    )
    db_session.commit()
    result = _close_and_erase(db_session, tmp_path)
    assert result["deliverable_sweep_pending"] is True


# ── Codex review of ebe1bfc1 (round 5) ───────────────────────────────────────


def test_losing_the_queue_create_race_keeps_the_winners_keys(db_session, store):
    from backend.models import InstanceConfig

    class MissesOnce:
        def __init__(self, db):
            self._db, self._missed = db, False

        def query(self, *args):
            if not self._missed:
                self._missed = True
                self._db.add(
                    InstanceConfig(
                        key=deliverable_files.DELETE_QUEUE_KEY,
                        value='["deliverables/W/winner.docx"]',
                        is_encrypted=False,
                    )
                )
                self._db.flush()  # the winner's queue lands in the race window
                return MagicMock(filter=lambda *a: MagicMock(first=lambda: None))
            return self._db.query(*args)

        def __getattr__(self, name):
            return getattr(self._db, name)

    deliverable_files._set_config(
        MissesOnce(db_session), deliverable_files.DELETE_QUEUE_KEY, "[]", create_only=True
    )
    deliverable_files.queue_deletes(db_session, ["deliverables/L/loser.docx"])
    db_session.commit()
    queued = deliverable_files._config_value(db_session, deliverable_files.DELETE_QUEUE_KEY)
    assert json.loads(queued) == ["deliverables/L/loser.docx", "deliverables/W/winner.docx"]


def test_concurrent_enqueues_on_file_sqlite_keep_both_keys(tmp_path):
    """Codex round 6: SQLite ignores FOR UPDATE; two connections must not lose a key."""
    import threading

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from backend.models import InstanceConfig

    engine = create_engine(
        f"sqlite:///{tmp_path / 'q.db'}", connect_args={"timeout": 30, "check_same_thread": False}
    )
    InstanceConfig.__table__.create(engine)
    make = sessionmaker(bind=engine)
    with make() as s:
        deliverable_files.queue_deletes(s, ["deliverables/seed.docx"])
        s.commit()

    read_done = threading.Event()
    real = deliverable_files._config_value

    def slow_read(db, key, *, lock=False):
        value = real(db, key, lock=lock)
        if lock and threading.current_thread().name == "first":
            read_done.set()
            threading.Event().wait(0.5)  # hold the read-modify-write open
        return value

    errors = []

    def enqueue(key):
        try:
            with make() as s:
                deliverable_files.queue_deletes(s, [key])
                s.commit()
        except Exception as exc:  # noqa: BLE001 - surfaced below
            errors.append(exc)

    with patch.object(deliverable_files, "_config_value", slow_read):
        first = threading.Thread(target=enqueue, args=("deliverables/a.docx",), name="first")
        first.start()
        read_done.wait(5)
        second = threading.Thread(target=enqueue, args=("deliverables/b.docx",), name="second")
        second.start()
        first.join(10)
        second.join(10)

    assert not errors, errors
    with make() as s:
        queued = json.loads(real(s, deliverable_files.DELETE_QUEUE_KEY))
    assert queued == ["deliverables/a.docx", "deliverables/b.docx", "deliverables/seed.docx"]
    engine.dispose()


def test_a_reused_session_re_reads_the_queue_after_locking(tmp_path):
    """Codex round 7: a session that already loaded the queue must not write back stale keys."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from backend.models import InstanceConfig

    engine = create_engine(f"sqlite:///{tmp_path / 'q.db'}")
    InstanceConfig.__table__.create(engine)
    make = sessionmaker(bind=engine)
    reused = make()
    deliverable_files.queue_deletes(reused, ["deliverables/a.docx"])
    reused.commit()
    # Loaded and held (the identity map is weak), with no commit to expire it.
    held = reused.query(InstanceConfig).all()
    assert held

    with make() as other:  # another request queues a key
        deliverable_files.queue_deletes(other, ["deliverables/b.docx"])
        other.commit()

    deliverable_files.queue_deletes(reused, ["deliverables/c.docx"])
    reused.commit()
    queued = json.loads(deliverable_files._config_value(reused, deliverable_files.DELETE_QUEUE_KEY))
    assert queued == ["deliverables/a.docx", "deliverables/b.docx", "deliverables/c.docx"]
    reused.close()
    engine.dispose()
