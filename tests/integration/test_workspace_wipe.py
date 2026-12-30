"""Full workspace wipe for a client exit (GDPR Art. 17 for the whole instance).

One database per customer, so "the workspace" is the whole instance database.
The exit flow is: full-instance export first, then the wipe. These tests pin:

* every table is classified (wiped, or retained with a reason) so a new table
  can't be silently left behind;
* the instance export covers every wiped table (export-first is only honest if
  the export is complete);
* the wipe refuses without the typed phrase or a fresh export (unless an
  override with a reason), supports a dry run, is one transaction, purges the
  files the rows point at, and leaves a tombstone with no personal data;
* a closed workspace can't be reopened by the admin seed or self-registration.
"""

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import text

from backend.database import Base
from backend.models import (
    AuditLog,
    Client,
    CreditPackage,
    Deliverable,
    InstanceConfig,
    MediaAsset,
    MediaJob,
    PlatformCredential,
    Project,
    Setting,
    Team,
    TeamMember,
    User,
)
from backend.services import data_privacy_service, workspace_wipe
from backend.utils.auth import create_access_token, get_password_hash
from tests.helpers.auth_tokens import access_token_from_login

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
PHRASE = workspace_wipe.CONFIRM_PHRASE
VENDORED_SCHEMA = Path(__file__).resolve().parents[2] / "backend" / "schema" / "schema.sql"


class RecordingStorage:
    """Stands in for media storage; can be told to fail some keys."""

    def __init__(self, fail=()):
        self.deleted = []
        self.fail = set(fail)

    def delete_objects(self, keys):
        self.deleted.extend(k for k in keys if k not in self.fail)
        return [k for k in keys if k in self.fail]

    def get_bytes(self, key):
        return f"bytes of {key}".encode()


def _raw_tables(db):
    """The provisioning schema creates these; the ORM test DB doesn't, and an
    export missing a table is partial (it doesn't count for the wipe)."""
    db.execute(
        text("CREATE TABLE IF NOT EXISTS api_calls (id INTEGER PRIMARY KEY, client_id TEXT)")
    )
    db.execute(
        text("CREATE TABLE IF NOT EXISTS budget_alerts (id INTEGER PRIMARY KEY, client_id TEXT)")
    )
    db.commit()


def _seed(db, *, outputs_dir=None):
    """A small but complete workspace: users, content, files, secrets, ledger."""
    admin = User(
        id="u-admin",
        email="owner@customer.example",
        hashed_password=get_password_hash("Zx9!qWmp7Kt#"),  # pragma: allowlist secret
        full_name="Owner Person",
        is_active=True,
        is_superuser=True,
    )
    op = User(id="u-op", email="op@customer.example", hashed_password="x", is_active=True)
    db.add_all([admin, op])
    db.flush()  # parents first: Postgres enforces the FKs (models lack relationships)
    db.add(CreditPackage(id="pkg-1", name="Starter", credits=100, price_usd=50.0))
    db.add(Client(id="c-1", user_id="u-admin", name="Acme Real Client"))
    db.add(Project(id="p-1", user_id="u-admin", client_id="c-1", name="Launch"))
    db.flush()
    db.add(
        Deliverable(
            id="d-doc", project_id="p-1", client_id="c-1", format="docx", path="acme/plan.docx"
        )
    )
    db.add(
        Deliverable(
            id="d-vid",
            project_id="p-1",
            client_id="c-1",
            format="video",
            path="media/u-admin/j1/a1.mp4",
        )
    )
    db.add(
        MediaJob(id="j1", user_id="u-admin", kind="gen_image", provider="stub", status="succeeded")
    )
    db.flush()
    db.add(
        MediaAsset(
            id="a2", user_id="u-admin", job_id="j1", url="media/u-admin/j1/a2.png", kind="image"
        )
    )
    db.add(
        PlatformCredential(id="pc-1", user_id="u-admin", platform="linkedin", access_token="tok")
    )
    db.add(
        Setting(
            user_id="u-admin", key="openai", value="enc", category="integrations", is_encrypted=True
        )
    )
    db.add(Team(id="t-1", name="T", owner_user_id="u-admin"))
    db.flush()
    db.add(TeamMember(team_id="t-1", user_id="u-admin", role="owner"))
    db.add(
        AuditLog(
            id="al-1",
            user_id="u-admin",
            user_email="owner@customer.example",
            action="Created client",
            action_type="create",
            resource_type="client",
        )
    )
    db.add(InstanceConfig(key="plan_tier", value="starter", is_encrypted=False))
    db.add(InstanceConfig(key="stripe_secret", value="gAAAA-encrypted", is_encrypted=True))
    db.commit()
    if outputs_dir is not None:
        (outputs_dir / "acme").mkdir(parents=True, exist_ok=True)
        (outputs_dir / "acme" / "plan.docx").write_bytes(b"doc")
    return admin


def _fresh_export(db, at=NOW):
    """A data export and a files export, an hour old, with known ids."""
    for kind, eid in (("data", "exp-1"), ("files", "fexp-1")):
        workspace_wipe.record_full_export(
            db, actor_id="u-admin", export_id=eid, kind=kind, now=at - timedelta(hours=1)
        )


AFTER_WINDOW = NOW + timedelta(days=workspace_wipe.RECOVERY_DAYS, hours=1)


def _close(db, tmp_path, **kw):
    """Close the workspace (locks it; erasure in 30 days)."""
    kw.setdefault("actor_id", "u-admin")
    kw.setdefault("confirm", PHRASE)
    kw.setdefault("export_id", "exp-1")
    kw.setdefault("files_export_id", "fexp-1")
    kw.setdefault("now", NOW)
    kw.setdefault("outputs_dir", tmp_path)
    return workspace_wipe.close_workspace(db, **kw)


def _erase(db, tmp_path, storage=None, now=AFTER_WINDOW):
    """The hourly loop's erase, once the recovery window is over."""
    return workspace_wipe.erase_due_workspace(
        db, now=now, storage=storage or RecordingStorage(), outputs_dir=tmp_path
    )


def _wipe(db, tmp_path, storage=None, **kw):
    """Close, then erase once the 30 days are up (the whole exit)."""
    _close(db, tmp_path, **kw)
    return _erase(db, tmp_path, storage=storage)


# ── classification ─────────────────────────────────────────────────────────────


class TestClassification:
    def test_every_orm_and_raw_table_is_classified(self):
        known = set(Base.metadata.tables) | set(workspace_wipe.RAW_SQL_TABLES)
        policy = set(workspace_wipe.TABLE_POLICY)
        assert known - policy == set(), "unclassified tables: add them to TABLE_POLICY"
        assert policy - known == set(), "TABLE_POLICY names tables that no longer exist"

    def test_every_table_in_the_provisioning_schema_is_classified(self):
        sql = VENDORED_SCHEMA.read_text(encoding="utf-8")
        tables = set(re.findall(r"CREATE TABLE (?:IF NOT EXISTS )?([a-z_]+)", sql, re.I))
        assert tables, "could not read the vendored schema"
        assert tables - set(workspace_wipe.TABLE_POLICY) == set()

    def test_every_retained_table_says_why(self):
        for name, (action, reason) in workspace_wipe.TABLE_POLICY.items():
            assert action in (workspace_wipe.WIPE, workspace_wipe.RETAIN), name
            assert reason.strip(), f"{name} needs a reason"

    def test_people_and_content_tables_are_wiped(self):
        for name in (
            "users",
            "clients",
            "posts",
            "audit_log",
            "credit_transactions",
            "platform_credentials",
            "settings",
            "api_calls",
        ):
            assert workspace_wipe.TABLE_POLICY[name][0] == workspace_wipe.WIPE, name

    def test_wipe_plan_lists_notification_tables(self):
        for name in ("notifications", "notification_email_outbox", "notification_preferences"):
            assert workspace_wipe.TABLE_POLICY[name][0] == workspace_wipe.WIPE, name


# ── export first ───────────────────────────────────────────────────────────────


class TestExportCoversEverything:
    def test_the_instance_export_includes_every_wiped_orm_table(self, db_session):
        _seed(db_session)
        bundle = data_privacy_service.export_full_instance(db_session)
        wiped_orm = {
            n
            for n, (a, _) in workspace_wipe.TABLE_POLICY.items()
            if a == workspace_wipe.WIPE and n in Base.metadata.tables
        }
        assert wiped_orm - set(bundle["data"]) == set()
        assert bundle["data"]["teams"][0]["id"] == "t-1"
        assert bundle["data"]["media_jobs"][0]["id"] == "j1"

    def test_the_export_still_redacts_secrets(self, db_session):
        _seed(db_session)
        data = data_privacy_service.export_full_instance(db_session)["data"]
        assert data["platform_credentials"][0]["access_token"] == "[REDACTED]"
        assert data["users"][0]["hashed_password"] == "[REDACTED]"
        assert data["settings"][0]["value"] == "[ENCRYPTED]"
        secret = [r for r in data["instance_config"] if r["key"] == "stripe_secret"][0]
        assert secret["value"] == "[ENCRYPTED]"

    def test_downloading_the_instance_export_records_it(self, client, db_session):
        admin = _seed(db_session)
        _raw_tables(db_session)
        hdr = {"Authorization": f"Bearer {create_access_token(data={'sub': admin.id})}"}
        resp = client.get("/api/privacy/instance/export", headers=hdr)
        assert resp.status_code == 200
        assert resp.headers["X-Export-Id"] == resp.json()["export_metadata"]["export_id"]
        status = workspace_wipe.export_status(db_session)
        assert status["last_export_at"] is not None
        assert status["fresh"] is True


# ── the wipe ───────────────────────────────────────────────────────────────────


class TestRefusals:
    def test_the_typed_phrase_is_required(self, db_session, tmp_path):
        _seed(db_session)
        _fresh_export(db_session)
        with pytest.raises(workspace_wipe.WipeRefused, match="type"):
            _wipe(db_session, tmp_path, confirm="delete all workspace data")

    def test_a_wipe_without_an_export_is_refused(self, db_session, tmp_path):
        _seed(db_session)
        with pytest.raises(workspace_wipe.WipeRefused, match="export"):
            _wipe(db_session, tmp_path)
        assert db_session.query(User).count() == 2

    def test_a_stale_export_is_refused(self, db_session, tmp_path):
        _seed(db_session)
        for kind, eid in (("data", "exp-1"), ("files", "fexp-1")):
            workspace_wipe.record_full_export(
                db_session,
                actor_id="u-admin",
                export_id=eid,
                kind=kind,
                now=NOW - timedelta(hours=workspace_wipe.export_max_age_hours() + 1),
            )
        with pytest.raises(workspace_wipe.WipeRefused, match="export"):
            _wipe(db_session, tmp_path)

    def test_the_override_needs_a_reason(self, db_session, tmp_path):
        _seed(db_session)
        with pytest.raises(workspace_wipe.WipeRefused, match="reason"):
            _wipe(db_session, tmp_path, skip_export_check=True, override_reason="  ")

    def test_the_override_with_a_reason_is_recorded(self, db_session, tmp_path):
        _seed(db_session)
        _wipe(
            db_session, tmp_path, skip_export_check=True, override_reason="customer declined export"
        )
        tomb = workspace_wipe.tombstone(db_session)
        assert tomb["export_check"] == "skipped"
        assert tomb["override_reason"] == "customer declined export"

    def test_a_closed_workspace_cannot_be_wiped_again(self, db_session, tmp_path):
        _seed(db_session)
        _fresh_export(db_session)
        _wipe(db_session, tmp_path)
        with pytest.raises(workspace_wipe.WipeRefused, match="already closed"):
            _wipe(db_session, tmp_path, skip_export_check=True, override_reason="again")


class TestDryRun:
    def test_a_dry_run_counts_and_deletes_nothing(self, db_session, tmp_path):
        _seed(db_session, outputs_dir=tmp_path)
        plan = workspace_wipe.wipe_plan(db_session, now=NOW, outputs_dir=tmp_path)
        assert plan["dry_run"] is True
        assert plan["tables"]["users"] == 2
        assert plan["tables"]["clients"] == 1
        assert plan["retained"]["credit_packages"]
        assert plan["files"] == {"storage_objects": 2, "local_files": 1, "deliverable_objects": 0}
        assert plan["export"]["data"]["fresh"] is False
        assert plan["export"]["files_required"] is True
        assert "export_id" not in json.dumps(plan)  # the id is the proof; never echoed
        assert plan["confirm_phrase"] == PHRASE
        assert plan["recovery_days"] == 30 and plan["closing"] is False
        assert db_session.query(User).count() == 2
        assert (tmp_path / "acme" / "plan.docx").exists()


class TestFullWipe:
    def test_everything_customer_owned_is_gone(self, db_session, tmp_path):
        _seed(db_session, outputs_dir=tmp_path)
        _fresh_export(db_session)
        storage = RecordingStorage()

        result = _wipe(db_session, tmp_path, storage=storage)

        assert result["erased"] is True
        assert result["tables"]["users"] == 2
        for name, (action, _) in workspace_wipe.TABLE_POLICY.items():
            if action == workspace_wipe.WIPE and name in Base.metadata.tables:
                count = db_session.execute(text(f"SELECT COUNT(*) FROM {name}")).scalar()
                assert count == 0, name
        # Files the rows pointed at.
        assert sorted(storage.deleted) == ["media/u-admin/j1/a1.mp4", "media/u-admin/j1/a2.png"]
        assert not (tmp_path / "acme" / "plan.docx").exists()

    def test_request_records_go_before_their_users(self, db_session, tmp_path):
        """MEDIA-FOLLOWUPS C: request claims reference users, so they must be wiped too."""
        from backend.services import request_records

        _seed(db_session)
        request_records.claim(
            db_session, user_id="u-admin", scope="image_posts", key="wipe-key-1", req_hash="h"
        )
        _fresh_export(db_session)

        result = _wipe(db_session, tmp_path)

        assert result["tables"]["request_records"] == 1
        assert db_session.execute(text("SELECT COUNT(*) FROM request_records")).scalar() == 0
        assert db_session.query(User).count() == 0

    def test_only_non_personal_instance_rows_remain(self, db_session, tmp_path):
        _seed(db_session)
        _fresh_export(db_session)
        _wipe(db_session, tmp_path)

        assert db_session.query(CreditPackage).count() == 1
        keys = {r.key for r in db_session.query(InstanceConfig).all()}
        assert "plan_tier" in keys
        assert "stripe_secret" not in keys  # encrypted secrets go
        assert workspace_wipe.TOMBSTONE_KEY in keys

    def test_the_tombstone_holds_no_personal_data(self, db_session, tmp_path):
        _seed(db_session)
        _fresh_export(db_session)
        _wipe(db_session, tmp_path)

        tomb = workspace_wipe.tombstone(db_session)
        blob = json.dumps(tomb)
        for personal in ("owner@customer.example", "op@customer.example", "Owner Person", "Acme"):
            assert personal not in blob
        assert tomb["closed_at"] == NOW.isoformat()
        assert tomb["closed_by"] == "u-admin"
        assert tomb["rows_deleted"]["users"] == 2
        assert tomb["export_check"] == "passed"
        assert workspace_wipe.is_workspace_closed(db_session)

    def test_raw_sql_tables_are_wiped_when_present(self, db_session, tmp_path):
        db_session.execute(text("CREATE TABLE api_calls (id INTEGER PRIMARY KEY, client_id TEXT)"))
        db_session.execute(text("INSERT INTO api_calls (client_id) VALUES ('c-1')"))
        db_session.commit()
        _seed(db_session)
        _fresh_export(db_session)

        result = _wipe(db_session, tmp_path)

        assert result["tables"]["api_calls"] == 1
        assert db_session.execute(text("SELECT COUNT(*) FROM api_calls")).scalar() == 0
        assert "budget_alerts" in result["missing_tables"]

    def test_a_failure_mid_wipe_rolls_everything_back(self, db_session, tmp_path, monkeypatch):
        _seed(db_session, outputs_dir=tmp_path)
        _fresh_export(db_session)
        real = workspace_wipe._delete_rows

        def explode(db, name):
            if name == "users":
                raise RuntimeError("disk full")
            return real(db, name)

        monkeypatch.setattr(workspace_wipe, "_delete_rows", explode)
        storage = RecordingStorage()
        with pytest.raises(RuntimeError):
            _wipe(db_session, tmp_path, storage=storage)

        assert db_session.query(Client).count() == 1
        assert db_session.query(User).count() == 2
        assert not workspace_wipe.is_workspace_closed(db_session)
        assert storage.deleted == []  # no file is touched unless the rows went
        assert (tmp_path / "acme" / "plan.docx").exists()

    def test_a_deliverable_path_cannot_escape_the_outputs_dir(self, db_session, tmp_path):
        _seed(db_session)
        outside = tmp_path.parent / "outside.txt"
        outside.write_text("keep me")
        db_session.add(
            Deliverable(
                id="d-evil", project_id="p-1", client_id="c-1", format="txt", path="../outside.txt"
            )
        )
        db_session.commit()
        _fresh_export(db_session)

        _wipe(db_session, tmp_path)

        assert outside.exists()


class TestFilePurgeIsResumable:
    def test_failed_storage_deletes_are_kept_and_retried(self, db_session, tmp_path):
        _seed(db_session)
        _fresh_export(db_session)
        _wipe(db_session, tmp_path, storage=RecordingStorage(fail={"media/u-admin/j1/a2.png"}))

        tomb = workspace_wipe.tombstone(db_session)
        assert tomb["pending_storage_keys"] == ["media/u-admin/j1/a2.png"]

        retry = RecordingStorage()
        out = workspace_wipe.retry_file_purge(db_session, storage=retry)

        assert retry.deleted == ["media/u-admin/j1/a2.png"]
        assert out["pending_storage_keys"] == []
        assert workspace_wipe.tombstone(db_session)["pending_storage_keys"] == []

    def test_unconfigured_storage_leaves_the_keys_pending(self, db_session, tmp_path):
        _seed(db_session)
        _fresh_export(db_session)

        class Broken:
            def delete_objects(self, keys):
                raise workspace_wipe.StorageError("SUPABASE_URL not configured")

        _wipe(db_session, tmp_path, storage=Broken())
        assert len(workspace_wipe.tombstone(db_session)["pending_storage_keys"]) == 2


# ── a closed workspace stays closed ────────────────────────────────────────────


class TestStaysClosed:
    def test_the_admin_seed_is_blocked(self, db_session, tmp_path):
        _seed(db_session)
        assert workspace_wipe.admin_seed_blocked(db_session) is False
        _fresh_export(db_session)
        _wipe(db_session, tmp_path)
        assert workspace_wipe.admin_seed_blocked(db_session) is True

    def test_self_registration_is_refused(self, client, db_session, tmp_path):
        _seed(db_session)
        _fresh_export(db_session)
        _wipe(db_session, tmp_path)
        resp = client.post(
            "/api/auth/register",
            json={
                "email": "new@example.com",
                "password": "Qp2@vNbz8Lr$",  # pragma: allowlist secret
                "full_name": "New Person",
            },
        )
        assert resp.status_code == 403, resp.text
        assert "closed" in resp.json()["detail"].lower()
        assert db_session.query(User).count() == 0


# ── endpoint ───────────────────────────────────────────────────────────────────


class TestEndpoint:
    def test_non_superusers_are_forbidden(self, client, db_session):
        _seed(db_session)
        hdr = {"Authorization": f"Bearer {create_access_token(data={'sub': 'u-op'})}"}
        assert client.get("/api/privacy/instance/close", headers=hdr).status_code == 403
        resp = client.post("/api/privacy/instance/close", json={"confirm": PHRASE}, headers=hdr)
        assert resp.status_code == 403, resp.text

    def test_get_is_the_plan_and_changes_nothing(self, client, db_session):
        _seed(db_session)
        hdr = {"Authorization": f"Bearer {create_access_token(data={'sub': 'u-admin'})}"}
        resp = client.get("/api/privacy/instance/close", headers=hdr)
        assert resp.status_code == 200, resp.text
        assert resp.json()["dry_run"] is True
        assert resp.json()["recovery_days"] == 30
        assert db_session.query(User).filter(User.is_active.is_(True)).count() == 2

    def test_a_refusal_is_a_409_with_the_reason(self, client, db_session):
        _seed(db_session)
        hdr = {"Authorization": f"Bearer {create_access_token(data={'sub': 'u-admin'})}"}
        resp = client.post("/api/privacy/instance/close", json={"confirm": PHRASE}, headers=hdr)
        assert resp.status_code == 409
        assert "export" in resp.json()["detail"].lower()

    def test_closing_ends_the_session_and_deletes_nothing_yet(
        self, client, db_session, monkeypatch
    ):
        _seed(db_session)
        _raw_tables(db_session)
        monkeypatch.setattr(workspace_wipe, "get_storage", lambda: RecordingStorage())
        hdr = {"Authorization": f"Bearer {create_access_token(data={'sub': 'u-admin'})}"}
        data = client.get("/api/privacy/instance/export", headers=hdr)
        files = client.get("/api/privacy/instance/files", headers=hdr)
        assert data.status_code == 200 and files.status_code == 200, files.text

        resp = client.post(
            "/api/privacy/instance/close",
            json={
                "confirm": PHRASE,
                "export_id": data.headers["X-Export-Id"],
                "files_export_id": files.headers["X-Export-Id"],
            },
            headers=hdr,
        )

        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["closing"] is True and body["recovery_days"] == 30
        assert body["accounts_deactivated"] == 2
        assert client.get("/api/privacy/account/export", headers=hdr).status_code == 401
        assert db_session.query(User).count() == 2  # nothing deleted yet
        assert db_session.query(Client).count() == 1


# ── Codex review of 079ef4a ────────────────────────────────────────────────────


class TestCodexReview079ef4a:
    def test_a_partial_export_does_not_count(self, client, db_session):
        admin = _seed(db_session)  # no raw tables here, so the export is partial
        hdr = {"Authorization": f"Bearer {create_access_token(data={'sub': admin.id})}"}
        resp = client.get("/api/privacy/instance/export", headers=hdr)

        assert resp.status_code == 200
        assert resp.json()["export_metadata"]["partial"] is True
        assert "X-Export-Id" not in resp.headers
        assert workspace_wipe.export_status(db_session)["fresh"] is False

    def test_the_wipe_needs_the_id_of_the_export_it_relies_on(self, db_session, tmp_path):
        _seed(db_session)
        _fresh_export(db_session)
        with pytest.raises(workspace_wipe.WipeRefused, match="export id"):
            _wipe(db_session, tmp_path, export_id="guessed")
        with pytest.raises(workspace_wipe.WipeRefused, match="export id"):
            _wipe(db_session, tmp_path, export_id=None)
        assert db_session.query(User).count() == 2

    def test_files_need_their_own_export(self, db_session, tmp_path):
        _seed(db_session)
        workspace_wipe.record_full_export(
            db_session, actor_id="u-admin", export_id="exp-1", kind="data", now=NOW
        )
        with pytest.raises(workspace_wipe.WipeRefused, match="files export"):
            _wipe(db_session, tmp_path, files_export_id=None)
        assert db_session.query(User).count() == 2

    def test_no_files_means_no_files_export_is_needed(self, db_session, tmp_path):
        db_session.add(User(id="solo", email="solo@x.example", hashed_password="x"))
        db_session.commit()
        workspace_wipe.record_full_export(
            db_session, actor_id="solo", export_id="exp-1", kind="data", now=NOW
        )
        out = _wipe(db_session, tmp_path, actor_id="solo", files_export_id=None)
        assert out["tables"]["users"] == 1

    def test_the_files_archive_holds_every_file_and_a_manifest(self, db_session, tmp_path):
        import zipfile

        _seed(db_session, outputs_dir=tmp_path)
        path, export_id, manifest = workspace_wipe.build_files_archive(
            db_session, storage=RecordingStorage(), outputs_dir=tmp_path
        )
        try:
            with zipfile.ZipFile(path) as z:
                names = set(z.namelist())
                assert (
                    z.read("storage/media/u-admin/j1/a2.png") == b"bytes of media/u-admin/j1/a2.png"
                )
                assert json.loads(z.read("manifest.json"))["export_id"] == export_id
            assert names == {
                "manifest.json",
                "storage/media/u-admin/j1/a1.mp4",
                "storage/media/u-admin/j1/a2.png",
                "deliverables/acme/plan.docx",
            }
            assert manifest["missing"] == []
        finally:
            path.unlink()

    def test_an_object_already_gone_is_listed_not_fatal(self, db_session, tmp_path):
        _seed(db_session)

        class Gone(RecordingStorage):
            def get_bytes(self, key):
                return None

        path, _, manifest = workspace_wipe.build_files_archive(
            db_session, storage=Gone(), outputs_dir=tmp_path
        )
        path.unlink()
        assert len(manifest["missing"]) == 2

    def test_a_storage_error_fails_the_files_export_and_records_nothing(
        self, client, db_session, monkeypatch
    ):
        _seed(db_session)

        class Down(RecordingStorage):
            def get_bytes(self, key):
                raise workspace_wipe.StorageError("503 from storage")

        monkeypatch.setattr(workspace_wipe, "get_storage", lambda: Down())
        hdr = {"Authorization": f"Bearer {create_access_token(data={'sub': 'u-admin'})}"}
        resp = client.get("/api/privacy/instance/files", headers=hdr)

        assert resp.status_code == 502
        assert workspace_wipe.export_status(db_session, kind="files")["fresh"] is False

    def test_file_targets_are_read_after_the_lock(self, db_session, tmp_path, monkeypatch):
        _seed(db_session)
        _fresh_export(db_session)
        order: list = []
        real_lock, real_targets = workspace_wipe._lock_tables, workspace_wipe._file_targets
        monkeypatch.setattr(
            workspace_wipe, "_lock_tables", lambda *a: (order.append("lock"), real_lock(*a))[1]
        )
        monkeypatch.setattr(
            workspace_wipe,
            "_file_targets",
            lambda *a: (order.append("targets"), real_targets(*a))[1],
        )
        _close(db_session, tmp_path)
        order.clear()
        _erase(db_session, tmp_path)
        assert order == ["lock", "targets"]

    def test_retrying_files_is_not_an_api_call_any_more(self, client, db_session):
        _seed(db_session)
        hdr = {"Authorization": f"Bearer {create_access_token(data={'sub': 'u-admin'})}"}
        resp = client.post(
            "/api/privacy/instance/close",
            json={"confirm": PHRASE, "retry_files": True},
            headers=hdr,
        )
        assert resp.status_code == 422  # every account is gone after a wipe anyway

    def test_the_background_loop_retries_pending_files(self, db_session, tmp_path, monkeypatch):
        from backend.services import account_erasure

        _seed(db_session)
        _fresh_export(db_session)
        _wipe(db_session, tmp_path, storage=RecordingStorage(fail={"media/u-admin/j1/a2.png"}))
        retry = RecordingStorage()
        monkeypatch.setattr(workspace_wipe, "get_storage", lambda: retry)
        monkeypatch.setattr(account_erasure, "SessionLocal", lambda: db_session)

        account_erasure._tick()

        assert retry.deleted == ["media/u-admin/j1/a2.png"]
        assert workspace_wipe.tombstone(db_session)["pending_storage_keys"] == []

    def test_nothing_pending_means_no_retry(self, db_session):
        assert workspace_wipe.retry_pending_file_purge(db_session) is None

    def test_the_operator_cli_retries_without_a_login(
        self, db_session, tmp_path, monkeypatch, capsys
    ):
        from backend import database

        _seed(db_session)
        _fresh_export(db_session)
        _wipe(db_session, tmp_path, storage=RecordingStorage(fail={"media/u-admin/j1/a2.png"}))
        monkeypatch.setattr(database, "SessionLocal", lambda: db_session)
        monkeypatch.setattr(workspace_wipe, "get_storage", lambda: RecordingStorage())

        assert workspace_wipe._main(["retry-files"]) == 0
        assert '"pending_storage_keys": []' in capsys.readouterr().out


# ── the 30-day rule (same as a deleted account) ────────────────────────────────


def _active(db):
    db.expire_all()
    return sorted(u.id for u in db.query(User).filter(User.is_active.is_(True)).all())


class TestThirtyDayRule:
    def test_closing_locks_but_deletes_nothing(self, db_session, tmp_path):
        _seed(db_session, outputs_dir=tmp_path)
        _fresh_export(db_session)

        out = _close(db_session, tmp_path)

        assert out["erase_after"] == (NOW + timedelta(days=30)).isoformat()
        assert _active(db_session) == []
        assert db_session.query(User).count() == 2
        assert db_session.query(Client).count() == 1
        assert (tmp_path / "acme" / "plan.docx").exists()
        assert workspace_wipe.is_workspace_locked(db_session) is True
        assert workspace_wipe.is_workspace_closed(db_session) is False  # not erased
        assert workspace_wipe.admin_seed_blocked(db_session) is True

    def test_closing_revokes_every_session(self, db_session, tmp_path):
        from backend.models import RevokedToken

        _seed(db_session)
        _fresh_export(db_session)
        _close(db_session, tmp_path)
        rows = db_session.query(RevokedToken).filter(RevokedToken.kind == "user").all()
        assert sorted(r.subject for r in rows) == ["u-admin", "u-op"]

    def test_a_signed_in_admin_is_locked_out_at_once(self, client, db_session, tmp_path):
        _seed(db_session)
        _fresh_export(db_session)
        hdr = {"Authorization": f"Bearer {create_access_token(data={'sub': 'u-admin'})}"}
        _close(db_session, tmp_path)
        assert client.get("/api/privacy/account/export", headers=hdr).status_code == 401
        resp = client.post(
            "/api/auth/login",
            json={
                "email": "owner@customer.example",
                "password": "Zx9!qWmp7Kt#",  # pragma: allowlist secret
            },
        )
        assert resp.status_code in (401, 403), resp.text

    def test_nothing_is_erased_inside_the_window(self, db_session, tmp_path):
        _seed(db_session)
        _fresh_export(db_session)
        _close(db_session, tmp_path)
        just_before = NOW + timedelta(days=30) - timedelta(minutes=1)
        assert _erase(db_session, tmp_path, now=just_before) is None
        assert db_session.query(User).count() == 2

    def test_everything_is_erased_after_the_window(self, db_session, tmp_path):
        _seed(db_session)
        _fresh_export(db_session)
        _close(db_session, tmp_path)
        out = _erase(db_session, tmp_path, now=NOW + timedelta(days=30))
        assert out is not None and out["erased"] is True
        assert db_session.query(User).count() == 0
        tomb = workspace_wipe.tombstone(db_session)
        assert tomb["closed_at"] == NOW.isoformat()
        assert workspace_wipe.closing_record(db_session) is None
        assert workspace_wipe.is_workspace_locked(db_session) is True

    def test_the_hourly_loop_erases_a_due_workspace(self, db_session, tmp_path, monkeypatch):
        from backend.services import account_erasure

        _seed(db_session)
        _fresh_export(db_session, at=datetime.now(timezone.utc) - timedelta(days=31))
        _close(db_session, tmp_path, now=datetime.now(timezone.utc) - timedelta(days=31))
        monkeypatch.setattr(workspace_wipe, "get_storage", lambda: RecordingStorage())
        monkeypatch.setattr(account_erasure, "SessionLocal", lambda: db_session)

        account_erasure._tick()

        assert db_session.query(User).count() == 0
        assert workspace_wipe.is_workspace_closed(db_session) is True

    def test_an_erase_failure_does_not_stop_the_loop(self, db_session, tmp_path, monkeypatch):
        from backend.services import account_erasure

        def boom(*a, **k):
            raise RuntimeError("db down")

        monkeypatch.setattr(workspace_wipe, "erase_due_workspace", boom)
        monkeypatch.setattr(account_erasure, "SessionLocal", lambda: db_session)
        account_erasure._tick()  # logged, not raised

    def test_restore_reactivates_exactly_the_accounts_it_deactivated(self, db_session, tmp_path):
        _seed(db_session)
        db_session.add(
            User(id="u-off", email="off@x.example", hashed_password="x", is_active=False)
        )
        db_session.commit()
        _fresh_export(db_session)
        _close(db_session, tmp_path)

        out = workspace_wipe.restore_workspace(db_session, now=NOW + timedelta(days=29))

        assert out["accounts_reactivated"] == 2
        assert _active(db_session) == ["u-admin", "u-op"]  # u-off stays off
        assert workspace_wipe.is_workspace_locked(db_session) is False
        assert workspace_wipe.admin_seed_blocked(db_session) is False

    def test_a_restored_workspace_is_not_erased_later(self, db_session, tmp_path):
        _seed(db_session)
        _fresh_export(db_session)
        _close(db_session, tmp_path)
        workspace_wipe.restore_workspace(db_session, now=NOW + timedelta(days=1))
        assert _erase(db_session, tmp_path) is None
        assert db_session.query(User).count() == 2

    def test_restore_is_refused_after_the_window(self, db_session, tmp_path):
        _seed(db_session)
        _fresh_export(db_session)
        _close(db_session, tmp_path)
        with pytest.raises(workspace_wipe.WipeRefused, match="30-day"):
            workspace_wipe.restore_workspace(db_session, now=NOW + timedelta(days=30))

    def test_restore_is_refused_once_erased_or_when_open(self, db_session, tmp_path):
        _seed(db_session)
        with pytest.raises(workspace_wipe.WipeRefused, match="not closed"):
            workspace_wipe.restore_workspace(db_session, now=NOW)
        _fresh_export(db_session)
        _wipe(db_session, tmp_path)
        with pytest.raises(workspace_wipe.WipeRefused, match="already been erased"):
            workspace_wipe.restore_workspace(db_session, now=NOW)

    def test_closing_twice_is_refused(self, db_session, tmp_path):
        _seed(db_session)
        _fresh_export(db_session)
        _close(db_session, tmp_path)
        with pytest.raises(workspace_wipe.WipeRefused, match="already closed"):
            _close(db_session, tmp_path, skip_export_check=True, override_reason="again")

    def test_the_plan_reports_a_pending_close(self, db_session, tmp_path):
        _seed(db_session)
        _fresh_export(db_session)
        _close(db_session, tmp_path)
        plan = workspace_wipe.wipe_plan(db_session, now=NOW, outputs_dir=tmp_path)
        assert plan["closing"] is True and plan["closed"] is False

    def test_self_registration_is_refused_while_closing(self, client, db_session, tmp_path):
        _seed(db_session)
        _fresh_export(db_session)
        _close(db_session, tmp_path)
        resp = client.post(
            "/api/auth/register",
            json={
                "email": "new@example.com",
                "password": "Qp2@vNbz8Lr$",  # pragma: allowlist secret
                "full_name": "New Person",
            },
        )
        assert resp.status_code == 403, resp.text

    @pytest.mark.parametrize(
        "module", ["backend.services.distribution.scheduler", "backend.services.media.scheduler"]
    )
    def test_the_schedulers_stand_still_while_closing(
        self, db_session, tmp_path, monkeypatch, module
    ):
        import importlib

        sched = importlib.import_module(module)
        _seed(db_session)
        _fresh_export(db_session)
        _close(db_session, tmp_path)
        calls = []
        monkeypatch.setattr(sched, "SessionLocal", lambda: db_session)
        monkeypatch.setattr(sched.orchestrator, "process_due", lambda db: calls.append(1))

        sched._tick()

        assert calls == []

    def test_operator_cli_restore_and_erase_now(self, db_session, tmp_path, monkeypatch, capsys):
        from backend import database

        _seed(db_session)
        _fresh_export(db_session, at=datetime.now(timezone.utc))
        _close(db_session, tmp_path, now=datetime.now(timezone.utc))
        monkeypatch.setattr(database, "SessionLocal", lambda: db_session)
        monkeypatch.setattr(workspace_wipe, "get_storage", lambda: RecordingStorage())

        assert workspace_wipe._main(["restore"]) == 0
        assert _active(db_session) == ["u-admin", "u-op"]
        assert workspace_wipe._main(["erase-now"]) == 1  # nothing closed any more

        _fresh_export(db_session, at=datetime.now(timezone.utc))
        _close(db_session, tmp_path, now=datetime.now(timezone.utc))
        assert workspace_wipe._main(["erase-now"]) == 0
        assert db_session.query(User).count() == 0
        capsys.readouterr()


class TestRestoreKeepsOldSessionsDead:
    def test_a_token_from_before_the_close_stays_revoked_after_a_restore(
        self, client, db_session, tmp_path
    ):
        _seed(db_session)
        login = client.post(
            "/api/auth/login",
            json={
                "email": "owner@customer.example",
                "password": "Zx9!qWmp7Kt#",  # pragma: allowlist secret
            },
        )
        assert login.status_code == 200, login.text
        hdr = {"Authorization": f"Bearer {access_token_from_login(login)}"}
        assert client.get("/api/privacy/account/export", headers=hdr).status_code == 200

        now = datetime.now(timezone.utc) + timedelta(seconds=1)
        _fresh_export(db_session, at=now)
        _close(db_session, tmp_path, now=now)
        workspace_wipe.restore_workspace(db_session, now=now + timedelta(minutes=1))

        # Restored accounts sign in again; the pre-close token (a real one, with
        # the password-fingerprint claim) must not come back to life.
        assert client.get("/api/privacy/account/export", headers=hdr).status_code == 401
        again = client.post(
            "/api/auth/login",
            json={
                "email": "owner@customer.example",
                "password": "Zx9!qWmp7Kt#",  # pragma: allowlist secret
            },
        )
        assert again.status_code == 200, again.text


# ── Codex review of 8d05b27 / 768bfa0 ──────────────────────────────────────────


def _as_if_concurrent(monkeypatch, effect):
    """Run ``effect`` the moment the workspace lock is taken: what a concurrent
    request would have committed while this one waited for the lock."""
    real = workspace_wipe._serialize

    def serialize(db):
        effect(db)
        real(db)

    monkeypatch.setattr(workspace_wipe, "_serialize", serialize)


class TestCodexReview8d05b27:
    def test_a_second_close_rechecks_after_the_lock(self, db_session, tmp_path, monkeypatch):
        _seed(db_session)
        _fresh_export(db_session)
        first = {
            "version": 1,
            "erase_after": AFTER_WINDOW.isoformat(),
            "deactivated_user_ids": ["u-admin", "u-op"],
        }

        def other_close(db):  # the first close commits while we wait
            workspace_wipe._put_config(db, workspace_wipe.CLOSING_KEY, json.dumps(first))
            db.commit()

        _as_if_concurrent(monkeypatch, other_close)
        with pytest.raises(workspace_wipe.WipeRefused, match="already closed"):
            _close(db_session, tmp_path)
        # The first close's recovery list survives.
        assert workspace_wipe.closing_record(db_session)["deactivated_user_ids"] == [
            "u-admin",
            "u-op",
        ]

    def test_a_second_erase_pass_rechecks_after_the_lock(self, db_session, tmp_path, monkeypatch):
        _seed(db_session)
        _fresh_export(db_session)
        _close(db_session, tmp_path)
        tomb = {
            "closed_at": NOW.isoformat(),
            "pending_storage_keys": ["media/x"],
            "pending_local_files": [],
            "storage_objects_deleted": 0,
            "local_files_deleted": 0,
        }

        def other_pass(db):  # another worker's pass erased while we waited
            workspace_wipe._put_config(db, workspace_wipe.TOMBSTONE_KEY, json.dumps(tomb))
            db.query(InstanceConfig).filter(
                InstanceConfig.key == workspace_wipe.CLOSING_KEY
            ).delete()
            db.commit()

        _as_if_concurrent(monkeypatch, other_pass)
        assert _erase(db_session, tmp_path) is None
        # Its pending file list is not overwritten.
        assert workspace_wipe.tombstone(db_session)["pending_storage_keys"] == ["media/x"]

    def test_restore_rechecks_after_the_lock(self, db_session, tmp_path, monkeypatch):
        _seed(db_session)
        _fresh_export(db_session)
        _close(db_session, tmp_path)

        def erased_meanwhile(db):
            workspace_wipe._put_config(
                db, workspace_wipe.TOMBSTONE_KEY, json.dumps({"closed_at": NOW.isoformat()})
            )
            db.commit()

        _as_if_concurrent(monkeypatch, erased_meanwhile)
        with pytest.raises(workspace_wipe.WipeRefused, match="already been erased"):
            workspace_wipe.restore_workspace(db_session, now=NOW + timedelta(days=1))
        assert _active(db_session) == []

    def test_a_token_minted_by_a_login_racing_the_close_dies_on_restore(
        self, client, db_session, tmp_path
    ):
        from backend.utils.auth import create_refresh_token, password_fingerprint

        _seed(db_session)
        closed_at = datetime.now(timezone.utc) - timedelta(seconds=30)
        _fresh_export(db_session, at=closed_at)
        _close(db_session, tmp_path, now=closed_at)
        # A login that read the account as active just before the close mints its
        # tokens just after the close's cutoff.
        admin = db_session.get(User, "u-admin")
        data = {"sub": "u-admin", "pv": password_fingerprint(admin.hashed_password)}
        access = create_access_token(data=dict(data))
        refresh = create_refresh_token(data=dict(data))

        workspace_wipe.restore_workspace(db_session)

        hdr = {"Authorization": f"Bearer {access}"}
        assert client.get("/api/privacy/account/export", headers=hdr).status_code == 401
        resp = client.post("/api/auth/refresh", json={"refresh_token": refresh})
        assert resp.status_code == 401, resp.text
