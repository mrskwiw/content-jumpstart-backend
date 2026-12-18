"""Full workspace wipe for a client exit (GDPR Art. 17, whole instance).

Each customer runs as its own instance with its own database, so when a customer
leaves, "their workspace" is the entire instance database plus the files its rows
point at. The exit flow is:

1. **Export** — ``GET /api/privacy/instance/export`` (superuser) hands the
   customer everything; a *complete* export records ``last_full_export_at``.
2. **Wipe** — ``POST /api/privacy/instance/wipe`` (superuser). Dry run by default
   (per-table counts, files, export status). A real wipe needs the typed phrase
   ``CONFIRM_PHRASE`` and an export no older than ``export_max_age_hours()``, or
   an explicit override with a written reason.
3. **Teardown** — the operator deletes the Render service and the Supabase
   project (runbook: ``docs/RUNBOOK_WORKSPACE_EXIT.md``). That destroys the
   database, its backups, the storage bucket and the encryption key for good.

The wipe itself:

* deletes every row of every table classified ``WIPE`` in ``TABLE_POLICY``
  (every ORM table and the raw-SQL cost tables), children before parents, in
  **one transaction** (on Postgres all of them are locked first, so a concurrent
  request can't slip a row in) — a failure rolls the whole thing back and no
  file is touched;
* then deletes the files those rows pointed at: media objects in storage and
  deliverable exports under ``data/outputs``. Files are deleted only after the
  rows are gone, so a rollback never leaves rows pointing at missing files.
  Failures are kept in the tombstone and retried by ``retry_file_purge``
  (calling the endpoint again does that);
* keeps only non-personal instance rows: the credit-package catalog, the schema
  version, and unencrypted instance config (plan tier, domain) — encrypted
  instance secrets are deleted — plus a **tombstone** (when, by which opaque
  user id, counts, export check), with no names or emails;
* leaves the instance closed: no users can log in (there are none), and the
  startup admin seed and self-registration refuse to reopen it.

``TABLE_POLICY`` must classify every table: a test fails when a new table is
added to the models or the provisioning schema without a decision here.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, cast

from sqlalchemy import inspect as sqla_inspect
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.database import Base
from backend.models import Deliverable, InstanceConfig, MediaAsset
from backend.services.media.storage import MediaStorage, StorageError, get_storage

logger = logging.getLogger(__name__)

WIPE = "wipe"
RETAIN = "retain"

CONFIRM_PHRASE = "DELETE ALL WORKSPACE DATA"
TOMBSTONE_KEY = "workspace_closed"
EXPORT_AT_KEY = "last_full_export_at"
EXPORT_BY_KEY = "last_full_export_by"
DEFAULT_EXPORT_MAX_AGE_HOURS = 24
_MEDIA_DELIVERABLE_FORMATS = {"audio", "video", "image"}  # same set as routers/deliverables.py
_REASON_MAX = 500

# Tables with no ORM model, created by ``scripts/schema.sql`` / raw SQL.
RAW_SQL_TABLES: Tuple[str, ...] = ("api_calls", "budget_alerts", "schema_versions")

_CUSTOMER = "customer data"
TABLE_POLICY: Dict[str, Tuple[str, str]] = {
    # People and access.
    "users": (WIPE, "accounts: names, emails, password hashes, MFA secrets"),
    "teams": (WIPE, _CUSTOMER),
    "team_members": (WIPE, _CUSTOMER),
    "revoked_tokens": (WIPE, "session revocations of wiped users"),
    "settings": (WIPE, "per-user settings incl. encrypted integration keys"),
    "platform_credentials": (WIPE, "encrypted social-platform OAuth tokens"),
    # Content.
    "clients": (WIPE, _CUSTOMER),
    "client_keywords": (WIPE, _CUSTOMER),
    "projects": (WIPE, _CUSTOMER),
    "briefs": (WIPE, _CUSTOMER),
    "runs": (WIPE, _CUSTOMER),
    "posts": (WIPE, _CUSTOMER),
    "post_approvals": (WIPE, _CUSTOMER),
    "comments": (WIPE, _CUSTOMER),
    "deliverables": (WIPE, "customer data; their files are deleted too"),
    "research_results": (WIPE, _CUSTOMER),
    "mined_stories": (WIPE, _CUSTOMER),
    "story_usage": (WIPE, _CUSTOMER),
    "communications": (WIPE, _CUSTOMER),
    "conversations": (WIPE, "AI-assistant chats"),
    "messages": (WIPE, "AI-assistant chats"),
    "trends_searches": (WIPE, _CUSTOMER),
    "trends_interest_data": (WIPE, _CUSTOMER),
    "trends_related_queries": (WIPE, _CUSTOMER),
    "trends_keyword_insights": (WIPE, _CUSTOMER),
    "media_jobs": (WIPE, _CUSTOMER),
    "media_assets": (WIPE, "customer data; their storage objects are deleted too"),
    "scheduled_posts": (WIPE, _CUSTOMER),
    "posted_content": (WIPE, _CUSTOMER),
    "post_metrics": (WIPE, _CUSTOMER),
    # Money. Wiped here: the system of record for payments and invoices (what tax
    # law requires us to keep) is Stripe, under the platform's account, not this
    # instance. The customer gets the local ledger in the export before the wipe.
    "credit_transactions": (WIPE, "credit ledger; invoices of record live in Stripe"),
    "credit_lots": (WIPE, "credit grants; invoices of record live in Stripe"),
    "stripe_customers": (WIPE, "local Stripe mapping; Stripe keeps the record"),
    "stripe_payments": (WIPE, "local payment copies; Stripe keeps the record"),
    # Logs that name people.
    "audit_log": (WIPE, "actor emails, names, IP addresses"),
    "deletion_audit_log": (WIPE, "per-client deletion log of wiped users"),
    "api_calls": (WIPE, "per-client cost tracking"),
    "budget_alerts": (WIPE, "per-client cost tracking"),
    # Kept: nothing here identifies a person.
    "credit_packages": (RETAIN, "product catalog (names, prices); no personal data"),
    "schema_versions": (RETAIN, "schema bookkeeping; no personal data"),
    "instance_config": (
        RETAIN,
        "instance metadata (plan, domain) + the tombstone; encrypted rows are deleted",
    ),
}


class WipeRefused(Exception):
    """A precondition for the wipe was not met (surfaced as 409)."""


# ── export bookkeeping ─────────────────────────────────────────────────────────


def export_max_age_hours() -> int:
    """How old the last full export may be (``WIPE_EXPORT_MAX_AGE_HOURS``, default 24)."""
    try:
        return max(1, int(os.getenv("WIPE_EXPORT_MAX_AGE_HOURS", DEFAULT_EXPORT_MAX_AGE_HOURS)))
    except ValueError:
        return DEFAULT_EXPORT_MAX_AGE_HOURS


def _config_row(db: Session, key: str) -> Optional[InstanceConfig]:
    return db.query(InstanceConfig).filter(InstanceConfig.key == key).first()


def _put_config(db: Session, key: str, value: str) -> None:
    """Upsert a plain (unencrypted) instance-config row without committing."""
    row = _config_row(db, key)
    if row is None:
        db.add(InstanceConfig(key=key, value=value, is_encrypted=False))
    else:
        setattr(row, "value", value)
        setattr(row, "is_encrypted", False)


def _invalidate_config_cache() -> None:
    from backend.services.settings_service import invalidate_instance_config_cache

    # Whole cache: a wipe also deletes the encrypted instance-config rows.
    invalidate_instance_config_cache(None)


def record_full_export(db: Session, actor_id: str, now: Optional[datetime] = None) -> None:
    """Record that a complete full-instance export was handed out (and by whom)."""
    now = now or datetime.now(timezone.utc)
    _put_config(db, EXPORT_AT_KEY, now.isoformat())
    _put_config(db, EXPORT_BY_KEY, actor_id)
    db.commit()
    _invalidate_config_cache()


def export_status(db: Session, now: Optional[datetime] = None) -> Dict[str, Any]:
    """When the last complete export was taken and whether it's recent enough."""
    now = now or datetime.now(timezone.utc)
    row = _config_row(db, EXPORT_AT_KEY)
    at: Optional[datetime] = None
    if row is not None and row.value:
        try:
            at = datetime.fromisoformat(str(row.value))
        except ValueError:
            at = None
        if at is not None and at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
    max_age = export_max_age_hours()
    fresh = at is not None and now - at <= timedelta(hours=max_age)
    return {
        "last_export_at": at.isoformat() if at else None,
        "max_age_hours": max_age,
        "fresh": fresh,
    }


# ── closed state ───────────────────────────────────────────────────────────────


def tombstone(db: Session) -> Optional[Dict[str, Any]]:
    """The wipe record, or None if this workspace has not been wiped."""
    row = _config_row(db, TOMBSTONE_KEY)
    if row is None or not row.value:
        return None
    try:
        data = json.loads(str(row.value))
    except ValueError:
        return {"closed_at": None, "corrupt": True}
    return data if isinstance(data, dict) else {"closed_at": None, "corrupt": True}


def is_workspace_closed(db: Session) -> bool:
    """Whether this workspace has been wiped for a client exit."""
    return tombstone(db) is not None


def admin_seed_blocked(db: Session) -> bool:
    """Startup admin seeding must not reopen a wiped workspace (zero users looks
    exactly like a fresh install). The operator reopens deliberately by deleting
    the ``workspace_closed`` instance-config row; see the exit runbook."""
    try:
        return is_workspace_closed(db)
    except Exception:  # noqa: BLE001 - table missing on a brand-new database
        db.rollback()
        return False


# ── planning ───────────────────────────────────────────────────────────────────


def _existing_tables(db: Session) -> set:
    return set(sqla_inspect(db.get_bind()).get_table_names())


def _wipe_order(existing: set) -> Tuple[List[str], List[str]]:
    """WIPE tables present in the database, children before parents; plus the
    classified-WIPE tables that are missing (reported, never an error)."""
    orm_order = [t.name for t in reversed(Base.metadata.sorted_tables)]
    raw = [t for t in RAW_SQL_TABLES if t not in Base.metadata.tables]
    ordered = [t for t in orm_order + raw if TABLE_POLICY.get(t, (RETAIN, ""))[0] == WIPE]
    present = [t for t in ordered if t in existing]
    missing = [t for t in ordered if t not in existing]
    return present, missing


def _count(db: Session, table: str) -> int:
    return int(db.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar() or 0)  # nosec B608


def _file_targets(db: Session, outputs_dir: Path) -> Tuple[List[str], List[Path]]:
    """Storage keys and local export files the workspace's rows point at."""
    keys: List[str] = []
    for (url,) in db.query(MediaAsset.url).all():
        if url and not str(url).startswith(("http://", "https://")):
            keys.append(str(url))
    local: List[Path] = []
    base = outputs_dir.resolve()
    for fmt, path in db.query(Deliverable.format, Deliverable.path).all():
        if not path:
            continue
        if (fmt or "").lower() in _MEDIA_DELIVERABLE_FORMATS:
            if not str(path).startswith(("http://", "https://")):
                keys.append(str(path))
            continue
        candidate = (outputs_dir / str(path)).resolve()
        # Never follow a path out of the outputs directory.
        if base in candidate.parents and candidate.is_file():
            local.append(candidate)
    return sorted(set(keys)), sorted(set(local))


# ── the wipe ───────────────────────────────────────────────────────────────────


def _delete_rows(db: Session, table: str) -> int:
    result = db.execute(text(f"DELETE FROM {table}"))  # nosec B608 - constant names
    return int(cast(Any, result).rowcount or 0)


def _lock_tables(db: Session, tables: List[str]) -> None:
    """Postgres: block writes to every wiped table until commit, so nothing new
    lands between our DELETE and the commit. SQLite's first write locks the DB."""
    if db.get_bind().dialect.name != "postgresql" or not tables:
        return
    db.execute(text("SET LOCAL lock_timeout = '30s'"))
    db.execute(text(f"LOCK TABLE {', '.join(tables)} IN ACCESS EXCLUSIVE MODE"))  # nosec B608


def _purge_files(
    keys: List[str], local: List[Path], storage: Optional[MediaStorage]
) -> Tuple[int, List[str], int, List[str]]:
    """Delete files; returns (storage deleted, storage pending, local deleted, local pending)."""
    pending_keys: List[str] = []
    if keys:
        try:
            backend = storage if storage is not None else get_storage()
            pending_keys = list(backend.delete_objects(list(keys)))
        except StorageError as exc:
            logger.warning("workspace wipe: storage unavailable (%s); keys kept pending", exc)
            pending_keys = list(keys)
    pending_local: List[str] = []
    deleted_local = 0
    for path in local:
        try:
            path.unlink(missing_ok=True)
            deleted_local += 1
        except OSError as exc:
            logger.warning("workspace wipe: could not delete %s: %s", path, exc)
            pending_local.append(str(path))
    return len(keys) - len(pending_keys), pending_keys, deleted_local, pending_local


def _check_preconditions(
    db: Session,
    confirm: Optional[str],
    skip_export_check: bool,
    override_reason: Optional[str],
    now: datetime,
) -> Tuple[str, Dict[str, Any], Optional[str]]:
    if is_workspace_closed(db):
        raise WipeRefused("This workspace is already closed.")
    if confirm != CONFIRM_PHRASE:
        raise WipeRefused(f'To wipe the workspace, type "{CONFIRM_PHRASE}" exactly.')
    status = export_status(db, now)
    if skip_export_check:
        reason = (override_reason or "").strip()
        if not reason:
            raise WipeRefused("Skipping the export check needs a written reason.")
        return "skipped", status, reason[:_REASON_MAX]
    if not status["fresh"]:
        raise WipeRefused(
            "Download the full-instance export first (none in the last "
            f"{status['max_age_hours']} hours), or skip the check with a reason."
        )
    return "passed", status, None


def wipe_workspace(
    db: Session,
    *,
    actor_id: str,
    confirm: Optional[str],
    dry_run: bool = True,
    skip_export_check: bool = False,
    override_reason: Optional[str] = None,
    now: Optional[datetime] = None,
    storage: Optional[MediaStorage] = None,
    outputs_dir: Path = Path("data/outputs"),
) -> Dict[str, Any]:
    """Wipe every customer row and file in this instance, or report what would go.

    Args:
        db: Session; the wipe commits on it.
        actor_id: The superuser running it (recorded as an opaque id only).
        confirm: Must equal ``CONFIRM_PHRASE`` for a real wipe.
        dry_run: Report counts only (the default).
        skip_export_check: Proceed without a fresh export (needs ``override_reason``).
        override_reason: Why the export check is skipped; kept in the tombstone.
        now: Clock override for tests.
        storage: Media storage override for tests (default: configured backend).
        outputs_dir: Where deliverable export files live.

    Raises:
        WipeRefused: A precondition failed (nothing was changed).
    """
    now = now or datetime.now(timezone.utc)
    existing = _existing_tables(db)
    present, missing = _wipe_order(existing)
    retained = {
        name: reason
        for name, (action, reason) in TABLE_POLICY.items()
        if action == RETAIN and name in existing
    }

    if dry_run:
        keys, local = _file_targets(db, outputs_dir)
        return {
            "dry_run": True,
            "tables": {t: _count(db, t) for t in present},
            "missing_tables": missing,
            "retained": retained,
            "files": {"storage_objects": len(keys), "local_files": len(local)},
            "export": export_status(db, now),
            "closed": is_workspace_closed(db),
            "confirm_phrase": CONFIRM_PHRASE,
        }

    export_check, status, reason = _check_preconditions(
        db, confirm, skip_export_check, override_reason, now
    )
    keys, local = _file_targets(db, outputs_dir)
    try:
        _lock_tables(db, present)
        deleted = {t: _delete_rows(db, t) for t in present}
        db.query(InstanceConfig).filter(InstanceConfig.is_encrypted.is_(True)).delete(
            synchronize_session=False
        )
        record: Dict[str, Any] = {
            "version": 1,
            "closed_at": now.isoformat(),
            "closed_by": actor_id,
            "export_check": export_check,
            "export_at": status["last_export_at"],
            "override_reason": reason,
            "rows_deleted": deleted,
            "missing_tables": missing,
            "retained": sorted(retained),
            "storage_objects_deleted": 0,
            "local_files_deleted": 0,
            "pending_storage_keys": keys,
            "pending_local_files": [str(p) for p in local],
        }
        _put_config(db, TOMBSTONE_KEY, json.dumps(record))
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        _invalidate_config_cache()
    db.expire_all()
    logger.warning("workspace wiped: %s rows across %s tables", sum(deleted.values()), len(deleted))

    # Files only now that the rows are gone for good.
    record = _apply_file_purge(db, record, storage)
    return {"dry_run": False, "tables": deleted, "missing_tables": missing, **_file_summary(record)}


def _apply_file_purge(
    db: Session, record: Dict[str, Any], storage: Optional[MediaStorage]
) -> Dict[str, Any]:
    keys = list(record.get("pending_storage_keys") or [])
    local = [Path(p) for p in record.get("pending_local_files") or []]
    done_keys, pending_keys, done_local, pending_local = _purge_files(keys, local, storage)
    record["storage_objects_deleted"] = int(record.get("storage_objects_deleted", 0)) + done_keys
    record["local_files_deleted"] = int(record.get("local_files_deleted", 0)) + done_local
    record["pending_storage_keys"] = pending_keys
    record["pending_local_files"] = pending_local
    _put_config(db, TOMBSTONE_KEY, json.dumps(record))
    db.commit()
    _invalidate_config_cache()
    return record


def _file_summary(record: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "storage_objects_deleted": record["storage_objects_deleted"],
        "local_files_deleted": record["local_files_deleted"],
        "pending_storage_keys": record["pending_storage_keys"],
        "pending_local_files": record["pending_local_files"],
    }


def retry_file_purge(db: Session, storage: Optional[MediaStorage] = None) -> Dict[str, Any]:
    """Retry the file deletes a wipe could not finish (idempotent)."""
    record = tombstone(db)
    if record is None:
        raise WipeRefused("This workspace has not been wiped.")
    return {
        "dry_run": False,
        "retried": True,
        **_file_summary(_apply_file_purge(db, record, storage)),
    }
