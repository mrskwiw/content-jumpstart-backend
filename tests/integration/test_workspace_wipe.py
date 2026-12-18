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
    workspace_wipe.record_full_export(db, actor_id="u-admin", now=at - timedelta(hours=1))


def _wipe(db, tmp_path, **kw):
    kw.setdefault("actor_id", "u-admin")
    kw.setdefault("confirm", PHRASE)
    kw.setdefault("dry_run", False)
    kw.setdefault("now", NOW)
    kw.setdefault("storage", RecordingStorage())
    kw.setdefault("outputs_dir", tmp_path)
    return workspace_wipe.wipe_workspace(db, **kw)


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
        hdr = {"Authorization": f"Bearer {create_access_token(data={'sub': admin.id})}"}
        assert client.get("/api/privacy/instance/export", headers=hdr).status_code == 200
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
        workspace_wipe.record_full_export(
            db_session,
            actor_id="u-admin",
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
        plan = workspace_wipe.wipe_workspace(
            db_session,
            actor_id="u-admin",
            confirm=None,
            dry_run=True,
            now=NOW,
            outputs_dir=tmp_path,
        )
        assert plan["dry_run"] is True
        assert plan["tables"]["users"] == 2
        assert plan["tables"]["clients"] == 1
        assert plan["retained"]["credit_packages"]
        assert plan["files"] == {"storage_objects": 2, "local_files": 1}
        assert plan["export"]["fresh"] is False
        assert plan["confirm_phrase"] == PHRASE
        assert db_session.query(User).count() == 2
        assert (tmp_path / "acme" / "plan.docx").exists()


class TestFullWipe:
    def test_everything_customer_owned_is_gone(self, db_session, tmp_path):
        _seed(db_session, outputs_dir=tmp_path)
        _fresh_export(db_session)
        storage = RecordingStorage()

        result = _wipe(db_session, tmp_path, storage=storage)

        assert result["dry_run"] is False
        assert result["tables"]["users"] == 2
        for name, (action, _) in workspace_wipe.TABLE_POLICY.items():
            if action == workspace_wipe.WIPE and name in Base.metadata.tables:
                count = db_session.execute(text(f"SELECT COUNT(*) FROM {name}")).scalar()
                assert count == 0, name
        # Files the rows pointed at.
        assert sorted(storage.deleted) == ["media/u-admin/j1/a1.mp4", "media/u-admin/j1/a2.png"]
        assert not (tmp_path / "acme" / "plan.docx").exists()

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
        resp = client.post("/api/privacy/instance/wipe", json={"dry_run": True}, headers=hdr)
        assert resp.status_code == 403, resp.text

    def test_the_default_is_a_dry_run(self, client, db_session):
        _seed(db_session)
        hdr = {"Authorization": f"Bearer {create_access_token(data={'sub': 'u-admin'})}"}
        resp = client.post("/api/privacy/instance/wipe", json={}, headers=hdr)
        assert resp.status_code == 200, resp.text
        assert resp.json()["dry_run"] is True
        assert db_session.query(User).count() == 2

    def test_a_refusal_is_a_409_with_the_reason(self, client, db_session):
        _seed(db_session)
        hdr = {"Authorization": f"Bearer {create_access_token(data={'sub': 'u-admin'})}"}
        resp = client.post(
            "/api/privacy/instance/wipe", json={"dry_run": False, "confirm": PHRASE}, headers=hdr
        )
        assert resp.status_code == 409
        assert "export" in resp.json()["detail"].lower()

    def test_a_real_wipe_ends_the_session(self, client, db_session, monkeypatch):
        _seed(db_session)
        monkeypatch.setattr(workspace_wipe, "get_storage", lambda: RecordingStorage())
        hdr = {"Authorization": f"Bearer {create_access_token(data={'sub': 'u-admin'})}"}
        assert client.get("/api/privacy/instance/export", headers=hdr).status_code == 200

        resp = client.post(
            "/api/privacy/instance/wipe", json={"dry_run": False, "confirm": PHRASE}, headers=hdr
        )

        assert resp.status_code == 200, resp.text
        assert resp.json()["tables"]["users"] == 2
        assert client.get("/api/privacy/account/export", headers=hdr).status_code == 401
