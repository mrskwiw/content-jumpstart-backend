"""Full workspace wipe for a client exit (GDPR Art. 17, whole instance).

Each customer runs as its own instance with its own database, so when a customer
leaves, "their workspace" is the entire instance database plus the files its rows
point at. The exit flow is:

1. **Export the data** — ``GET /api/privacy/instance/export`` (superuser): every
   table as JSON. A *complete* (non-partial) export records a random export id
   and returns it (``X-Export-Id`` header and ``export_metadata.export_id``).
2. **Export the files** — ``GET /api/privacy/instance/files`` (superuser): a zip
   of every media object and deliverable file the rows point at, plus a
   manifest. Records its own export id. Skipped when there are no files.
3. **Close** — ``POST /api/privacy/instance/close`` (superuser), from Settings →
   Data. ``GET /api/privacy/instance/close`` is the dry run (what would go).
   Closing needs the typed phrase ``CONFIRM_PHRASE`` and the export ids of a
   data export (and, when files exist, a files export) taken within
   ``export_max_age_hours()``. The browser only presents an id once its download
   has fully arrived (Codex review of 079ef4a). An explicit override with a
   written reason skips the export check.
4. **30 days** — the same rule as a deleted account (``RECOVERY_DAYS``).
   Closing deletes nothing yet: it deactivates every active account and revokes
   its sessions, and the publishing and media schedulers stop. Until
   ``erase_after`` the operator can ``restore`` it on the customer's request
   (CLI below). After that, the hourly loop (``erase_due_workspace``) erases it;
   ``erase-now`` does it sooner when the customer asks.
5. **Teardown** — the operator deletes the Render service and the Supabase
   project (runbook: ``docs/RUNBOOK_WORKSPACE_EXIT.md``). That destroys the
   database, its backups, the storage bucket and the encryption key for good,
   including any object a still-running worker uploaded during the erase.

The erase itself:

* locks every wiped table (Postgres; SQLite's first write locks the database),
  *then* collects the files the rows point at, then deletes every row of every
  table classified ``WIPE`` in ``TABLE_POLICY``, children before parents, in
  **one transaction** — a failure rolls the whole thing back and no file is
  touched (the hourly loop tries again);
* then deletes those files: media objects in storage and deliverable exports
  under ``data/outputs``. Failures are kept in the tombstone and retried
  automatically by the hourly background loop (``retry_pending_file_purge``),
  or by the operator with ``python -m backend.services.workspace_wipe
  retry-files`` — no login is needed, because no account survives;
* keeps only non-personal instance rows: the credit-package catalog, the schema
  version, and unencrypted instance config (plan tier, domain) — encrypted
  instance secrets are deleted — plus a **tombstone** (when, by which opaque
  user id, counts, export check), with no names or emails;
* leaves the instance closed: no users can log in (there are none), and the
  startup admin seed and self-registration refuse to reopen it — as they do
  during the 30 days.

Operator CLI (Render shell): ``python -m backend.services.workspace_wipe
status | restore | erase-now | retry-files``.

``TABLE_POLICY`` must classify every table: a test fails when a new table is
added to the models or the provisioning schema without a decision here.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import tempfile
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, cast

from sqlalchemy import inspect as sqla_inspect
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.database import Base
from backend.models import Deliverable, InstanceConfig, MediaAsset, User
from backend.services.account_erasure import RECOVERY_DAYS
from backend.services.session_revocation_service import revoke_user_sessions
from backend.services.media.storage import MediaStorage, StorageError, get_storage

logger = logging.getLogger(__name__)

WIPE = "wipe"
RETAIN = "retain"

CONFIRM_PHRASE = "DELETE ALL WORKSPACE DATA"
TOMBSTONE_KEY = "workspace_closed"
CLOSING_KEY = "workspace_closing"  # closed, still restorable (RECOVERY_DAYS)
WORKSPACE_LOCK_KEY = 0x434A5749504531  # "CJWIPE1": serializes close / restore / erase
EXPORT_KINDS = ("data", "files")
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
    "team_invites": (WIPE, "pending team invites: typed email addresses"),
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
    "request_records": (WIPE, "per-user request claims (idempotency, duplicate window)"),
    "notifications": (WIPE, "per-user alerts: names and counts"),
    "notification_email_outbox": (WIPE, "queued alert emails: recipient addresses"),
    "notification_preferences": (WIPE, "per-user alert email choices"),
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


def _export_keys(kind: str) -> Tuple[str, str, str]:
    if kind not in EXPORT_KINDS:
        raise ValueError(f"unknown export kind {kind!r}")
    return (f"last_{kind}_export_at", f"last_{kind}_export_by", f"last_{kind}_export_id")


def new_export_id() -> str:
    """A random id handed to the client with a complete export."""
    return secrets.token_hex(16)


def record_full_export(
    db: Session,
    actor_id: str,
    export_id: str,
    kind: str = "data",
    now: Optional[datetime] = None,
) -> None:
    """Record a complete export (``kind`` "data" or "files") and its id."""
    now = now or datetime.now(timezone.utc)
    at_key, by_key, id_key = _export_keys(kind)
    _put_config(db, at_key, now.isoformat())
    _put_config(db, by_key, actor_id)
    _put_config(db, id_key, export_id)
    db.commit()
    _invalidate_config_cache()


def export_status(
    db: Session, now: Optional[datetime] = None, kind: str = "data"
) -> Dict[str, Any]:
    """When the last complete export of ``kind`` was taken, and whether it's recent.

    The export id itself is never returned here: presenting it is the proof
    that the export reached the client.
    """
    now = now or datetime.now(timezone.utc)
    at_key, _, _ = _export_keys(kind)
    row = _config_row(db, at_key)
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


def _export_id_matches(db: Session, kind: str, presented: Optional[str]) -> bool:
    _, _, id_key = _export_keys(kind)
    row = _config_row(db, id_key)
    recorded = str(row.value) if row is not None and row.value else ""
    return bool(presented) and bool(recorded) and secrets.compare_digest(recorded, presented or "")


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


def closing_record(db: Session) -> Optional[Dict[str, Any]]:
    """The pending close (inside its 30-day recovery window), or None."""
    row = _config_row(db, CLOSING_KEY)
    if row is None or not row.value:
        return None
    try:
        data = json.loads(str(row.value))
    except ValueError:
        return {"erase_after": None, "corrupt": True}
    return data if isinstance(data, dict) else {"erase_after": None, "corrupt": True}


def is_workspace_locked(db: Session) -> bool:
    """Closed (pending erasure) or already erased: no logins, no sign-ups, no
    background publishing or media work."""
    return closing_record(db) is not None or is_workspace_closed(db)


def _erase_after(record: Dict[str, Any]) -> Optional[datetime]:
    try:
        at = datetime.fromisoformat(str(record.get("erase_after")))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def admin_seed_blocked(db: Session) -> bool:
    """Startup admin seeding must not reopen a wiped workspace (zero users looks
    exactly like a fresh install). The operator reopens deliberately by deleting
    the ``workspace_closed`` instance-config row; see the exit runbook."""
    try:
        return is_workspace_locked(db)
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


def _deliverable_keys(db: Session) -> List[str]:
    """Durable-storage keys of the workspace's document deliverables (BUGS #344).

    Empty when this instance has never stored a durable copy: then the only copies
    are the local files ``_file_targets`` already lists. Decided by the instance
    flag, not the current credentials (Codex review of 36df621f): copies made under
    earlier credentials still count.
    """
    from backend.services.deliverable_files import storage_key, storage_used

    if not storage_used(db):
        return []
    keys: List[str] = []
    for fmt, path in db.query(Deliverable.format, Deliverable.path).all():
        if not path or (fmt or "").lower() in _MEDIA_DELIVERABLE_FORMATS:
            continue
        try:
            keys.append(storage_key(str(path)))
        except ValueError:
            logger.warning("workspace wipe: skipping unusable deliverable path %r", path)
    return sorted(set(keys))


# ── the wipe ───────────────────────────────────────────────────────────────────


def _delete_rows(db: Session, table: str) -> int:
    result = db.execute(text(f"DELETE FROM {table}"))  # nosec B608 - constant names
    return int(cast(Any, result).rowcount or 0)


def _serialize(db: Session) -> None:
    """Take the workspace-state lock until this transaction ends.

    Close, restore and erase each read the state, then act on it; two at once
    (double click, several web workers running the hourly loop) could act on a
    stale read (Codex review of 8d05b27). Postgres: a transaction-scoped
    advisory lock. SQLite: a no-op write takes the database write lock. Callers
    re-read the state after this returns.
    """
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SET LOCAL lock_timeout = '30s'"))
        db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": WORKSPACE_LOCK_KEY})
    else:
        db.execute(text("UPDATE instance_config SET key = key WHERE 1 = 0"))
    db.expire_all()  # re-read what another transaction may have just committed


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


def _check_request(
    db: Session,
    confirm: Optional[str],
    skip_export_check: bool,
    override_reason: Optional[str],
) -> Optional[str]:
    """Checks that need no lock. Returns the cleaned override reason, if any."""
    if is_workspace_locked(db):
        raise WipeRefused("This workspace is already closed.")
    if confirm != CONFIRM_PHRASE:
        raise WipeRefused(f'To wipe the workspace, type "{CONFIRM_PHRASE}" exactly.')
    if skip_export_check:
        reason = (override_reason or "").strip()
        if not reason:
            raise WipeRefused("Skipping the export check needs a written reason.")
        return reason[:_REASON_MAX]
    return None


def _check_exports(
    db: Session,
    now: datetime,
    export_id: Optional[str],
    files_export_id: Optional[str],
    files_exist: bool,
) -> Dict[str, Any]:
    """The export-first check: a recent data export (and files export, when there
    are files) whose id the caller presents."""
    data = export_status(db, now, "data")
    if not data["fresh"] or not _export_id_matches(db, "data", export_id):
        raise WipeRefused(
            "Download the full-instance data export first (one from the last "
            f"{data['max_age_hours']} hours, presented by its export id), or skip "
            "the check with a reason."
        )
    files = export_status(db, now, "files")
    if files_exist and (not files["fresh"] or not _export_id_matches(db, "files", files_export_id)):
        raise WipeRefused(
            "Download the files export first: the wipe deletes the workspace's media "
            "and deliverable files, and the data export only references them."
        )
    return {"data": data, "files": files if files_exist else None}


def wipe_plan(
    db: Session,
    *,
    now: Optional[datetime] = None,
    outputs_dir: Path = Path("data/outputs"),
) -> Dict[str, Any]:
    """Dry run: what closing the workspace would erase, and the export status."""
    now = now or datetime.now(timezone.utc)
    existing = _existing_tables(db)
    present, missing = _wipe_order(existing)
    keys, local = _file_targets(db, outputs_dir)
    dkeys = _deliverable_keys(db)
    return {
        "dry_run": True,
        "tables": {t: _count(db, t) for t in present},
        "missing_tables": missing,
        "retained": _retained(existing),
        "files": {
            "storage_objects": len(keys),
            "local_files": len(local),
            "deliverable_objects": len(dkeys),
        },
        "export": {
            "data": export_status(db, now, "data"),
            "files": export_status(db, now, "files"),
            "files_required": bool(keys or local or dkeys),
        },
        "closed": is_workspace_closed(db),
        "closing": closing_record(db) is not None,
        "recovery_days": RECOVERY_DAYS,
        "confirm_phrase": CONFIRM_PHRASE,
    }


def _retained(existing: set) -> Dict[str, str]:
    return {
        name: reason
        for name, (action, reason) in TABLE_POLICY.items()
        if action == RETAIN and name in existing
    }


def close_workspace(
    db: Session,
    *,
    actor_id: str,
    confirm: Optional[str],
    export_id: Optional[str] = None,
    files_export_id: Optional[str] = None,
    skip_export_check: bool = False,
    override_reason: Optional[str] = None,
    now: Optional[datetime] = None,
    outputs_dir: Path = Path("data/outputs"),
) -> Dict[str, Any]:
    """Close the workspace for a client exit: lock it now, erase it in 30 days.

    The same rule as a deleted account. Every active account is deactivated
    and its sessions revoked, so nobody can sign in, and the background
    publishing and media workers stop. Nothing is deleted yet: within
    ``RECOVERY_DAYS`` the operator can ``restore`` it (on the customer's
    request). After that, the hourly loop erases it (``erase_due_workspace``).

    Args:
        db: Session; commits on it.
        actor_id: The superuser closing it (recorded as an opaque id only).
        confirm: Must equal ``CONFIRM_PHRASE``.
        export_id: Id returned with the data export (proof it was received).
        files_export_id: Id returned with the files export (needed when files exist).
        skip_export_check: Proceed without the exports (needs ``override_reason``).
        override_reason: Why the export check is skipped; kept in the record.
        now: Clock override for tests.
        outputs_dir: Where deliverable export files live.

    Raises:
        WipeRefused: A precondition failed (nothing was changed).
    """
    now = now or datetime.now(timezone.utc)
    reason = _check_request(db, confirm, skip_export_check, override_reason)
    try:
        _serialize(db)
        if is_workspace_locked(db):  # a concurrent close got there first
            raise WipeRefused("This workspace is already closed.")
        # Lock accounts too, so no one is activated or added between the
        # deactivation below and the commit.
        _lock_tables(db, ["users"])
        if reason is None:
            keys, local = _file_targets(db, outputs_dir)
            files_exist = bool(keys or local or _deliverable_keys(db))
            statuses = _check_exports(db, now, export_id, files_export_id, files_exist)
            export_check = "passed"
        else:
            statuses = {"data": export_status(db, now, "data"), "files": None}
            export_check = "skipped"
        users = db.query(User).filter(User.is_active.is_(True)).all()
        for user in users:
            setattr(user, "is_active", False)
            # The session store, not password_changed_at: current tokens carry a
            # password-fingerprint claim that ignores it, so without this a
            # restore would bring pre-close sessions back.
            revoke_user_sessions(
                db, str(user.id), reason="workspace closed", cutoff=now, commit=False
            )
        erase_after = now + timedelta(days=RECOVERY_DAYS)
        record: Dict[str, Any] = {
            "version": 1,
            "requested_at": now.isoformat(),
            "requested_by": actor_id,
            "erase_after": erase_after.isoformat(),
            "export_check": export_check,
            "export_at": statuses["data"]["last_export_at"],
            "files_export_at": (statuses["files"] or {}).get("last_export_at"),
            "override_reason": reason,
            # Exactly who a restore reactivates: accounts already inactive stay so.
            "deactivated_user_ids": [str(u.id) for u in users],
        }
        _put_config(db, CLOSING_KEY, json.dumps(record))
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        _invalidate_config_cache()
    logger.warning("workspace closed; erasure after %s", erase_after.isoformat())
    return {
        "dry_run": False,
        "closing": True,
        "erase_after": erase_after.isoformat(),
        "recovery_days": RECOVERY_DAYS,
        "accounts_deactivated": len(users),
    }


def restore_workspace(db: Session, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Undo a close inside its recovery window (operator action, on request).

    Reactivates exactly the accounts the close deactivated (not ones deleted
    since), and revokes their sessions again as of now: a login racing the
    close could have minted a token after the close's cutoff, and it must not
    come back to life with the account (Codex review of 768bfa0). Everyone
    signs in again.

    Raises:
        WipeRefused: Not closing, already erased, or past the recovery window.
    """
    now = now or datetime.now(timezone.utc)
    try:
        _serialize(db)
        if is_workspace_closed(db):
            raise WipeRefused("This workspace has already been erased; it cannot be restored.")
        record = closing_record(db)
        if record is None:
            raise WipeRefused("This workspace is not closed.")
        erase_after = _erase_after(record)
        if erase_after is not None and now >= erase_after:
            raise WipeRefused(
                f"This workspace is past its {RECOVERY_DAYS}-day recovery window and cannot be restored."
            )
        ids = [str(i) for i in record.get("deactivated_user_ids") or []]
        _lock_tables(db, ["users"])
        cutoff = max(now, datetime.now(timezone.utc))
        restored = 0
        if ids:
            for user in db.query(User).filter(User.id.in_(ids)).all():
                if getattr(user, "is_deleted", False):
                    continue
                revoke_user_sessions(
                    db, str(user.id), reason="workspace restored", cutoff=cutoff, commit=False
                )
                setattr(user, "is_active", True)
                restored += 1
        db.query(InstanceConfig).filter(InstanceConfig.key == CLOSING_KEY).delete(
            synchronize_session=False
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        _invalidate_config_cache()
    logger.warning("workspace restored: %s accounts reactivated", restored)
    return {"restored": True, "accounts_reactivated": restored}


def erase_due_workspace(
    db: Session,
    *,
    now: Optional[datetime] = None,
    force: bool = False,
    storage: Optional[MediaStorage] = None,
    outputs_dir: Path = Path("data/outputs"),
) -> Optional[Dict[str, Any]]:
    """Erase a closed workspace once its recovery window is over.

    Called by the hourly loop. ``force`` erases now (operator, when the customer
    asks for erasure sooner). Returns None when there is nothing to do.
    """
    now = now or datetime.now(timezone.utc)

    def due(record: Optional[Dict[str, Any]]) -> bool:
        if record is None or is_workspace_closed(db):
            return False
        erase_after = _erase_after(record)
        # A corrupt record never auto-erases: the operator decides (force).
        return force or (erase_after is not None and now >= erase_after)

    if not due(closing_record(db)):  # cheap, lock-free check every hour
        return None
    # Another pass (another web worker's loop) may be erasing right now: wait for
    # it, then decide again on fresh state, so the tombstone and its pending
    # file list are written once (Codex review of 8d05b27).
    _serialize(db)
    record = closing_record(db)
    if not due(record):
        db.rollback()  # release the lock
        return None
    return _erase(
        db, cast(Dict[str, Any], record), now=now, storage=storage, outputs_dir=outputs_dir
    )


def _erase(
    db: Session,
    closing: Dict[str, Any],
    *,
    now: datetime,
    storage: Optional[MediaStorage],
    outputs_dir: Path,
) -> Dict[str, Any]:
    """Delete every customer row, then the files they pointed at; leave a tombstone."""
    existing = _existing_tables(db)
    present, missing = _wipe_order(existing)
    retained = _retained(existing)
    try:
        # Lock first, then read what the rows point at: a writer can't add a file
        # row between the scan and the delete (Codex review of 079ef4a).
        _lock_tables(db, present)
        keys, local = _file_targets(db, outputs_dir)
        # Durable deliverable copies are swept by prefix after the rows are gone, so
        # copies whose row was already deleted (or never written) go too.
        from backend.services.deliverable_files import (
            clear_delete_queue,
            queue_pending,
            storage_used,
        )

        sweep = storage_used(db) or queue_pending(db)
        clear_delete_queue(db)
        deleted = {t: _delete_rows(db, t) for t in present}
        db.query(InstanceConfig).filter(InstanceConfig.is_encrypted.is_(True)).delete(
            synchronize_session=False
        )
        db.query(InstanceConfig).filter(InstanceConfig.key == CLOSING_KEY).delete(
            synchronize_session=False
        )
        record: Dict[str, Any] = {
            "version": 2,
            "closed_at": closing.get("requested_at"),
            "closed_by": closing.get("requested_by"),
            "erased_at": now.isoformat(),
            "export_check": closing.get("export_check"),
            "export_at": closing.get("export_at"),
            "files_export_at": closing.get("files_export_at"),
            "override_reason": closing.get("override_reason"),
            "rows_deleted": deleted,
            "missing_tables": missing,
            "retained": sorted(retained),
            "storage_objects_deleted": 0,
            "local_files_deleted": 0,
            "pending_storage_keys": keys,
            "pending_local_files": [str(p) for p in local],
            "deliverable_objects_deleted": 0,
            "deliverable_sweep_pending": sweep,
        }
        _put_config(db, TOMBSTONE_KEY, json.dumps(record))
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        _invalidate_config_cache()
    db.expire_all()
    logger.warning(
        "workspace erased: %s rows across %s tables", sum(deleted.values()), len(deleted)
    )

    # Files only now that the rows are gone for good.
    record = _apply_file_purge(db, record, storage)
    return {"erased": True, "tables": deleted, "missing_tables": missing, **_file_summary(record)}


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
    # Durable deliverable copies (BUGS #344): sweep everything under the prefix,
    # kept pending (and retried hourly) until a sweep completes.
    if record.get("deliverable_sweep_pending"):
        from backend.services.deliverable_files import sweep_all

        swept, complete = sweep_all()
        record["deliverable_objects_deleted"] = (
            int(record.get("deliverable_objects_deleted", 0)) + swept
        )
        record["deliverable_sweep_pending"] = not complete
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
        "deliverable_objects_deleted": record.get("deliverable_objects_deleted", 0),
        "deliverable_sweep_pending": bool(record.get("deliverable_sweep_pending")),
    }


def retry_file_purge(db: Session, storage: Optional[MediaStorage] = None) -> Dict[str, Any]:
    """Retry the file deletes a wipe could not finish (idempotent)."""
    record = tombstone(db)
    if record is None:
        raise WipeRefused("This workspace has not been wiped.")
    return {"retried": True, **_file_summary(_apply_file_purge(db, record, storage))}


def retry_pending_file_purge(
    db: Session, storage: Optional[MediaStorage] = None
) -> Optional[Dict[str, Any]]:
    """Background retry: re-run the file purge only if a wipe left files pending.

    Called by the hourly loop in ``account_erasure``. No login is involved, which
    matters: the wipe deleted every account (Codex review of 079ef4a).
    """
    record = tombstone(db)
    if not record or not (
        record.get("pending_storage_keys")
        or record.get("pending_local_files")
        or record.get("deliverable_sweep_pending")
    ):
        return None
    return retry_file_purge(db, storage)


# ── files export ───────────────────────────────────────────────────────────────


def build_files_archive(
    db: Session,
    *,
    storage: Optional[MediaStorage] = None,
    outputs_dir: Path = Path("data/outputs"),
) -> Tuple[Path, str, Dict[str, Any]]:
    """Zip every media object and deliverable file the workspace's rows point at.

    The data export only references these files, and the wipe deletes them, so a
    client exit needs them too (Codex review of 079ef4a). Objects that no longer
    exist (404) are listed as missing — there is nothing left to preserve — but
    any other storage error aborts: an incomplete archive must not satisfy the
    wipe's export check.

    Returns:
        (path to a temporary zip the caller must delete, export id, manifest).

    Raises:
        StorageError: A storage object could not be read.
    """
    keys, local = _file_targets(db, outputs_dir)
    dkeys = _deliverable_keys(db)
    export_id = new_export_id()
    manifest: Dict[str, Any] = {
        "export_id": export_id,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "storage_objects": [],
        "local_files": [],
        "missing": [],
    }
    fd, name = tempfile.mkstemp(suffix=".zip", prefix="workspace-files-")
    os.close(fd)
    path = Path(name)
    try:
        backend = storage if storage is not None else (get_storage() if keys else None)
        base = outputs_dir.resolve()
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for key in keys:
                data = backend.get_bytes(key) if backend is not None else None
                if data is None:
                    manifest["missing"].append(key)
                    continue
                archive.writestr(f"storage/{key}", data)
                manifest["storage_objects"].append(key)
            for file in local:
                rel = file.relative_to(base).as_posix()
                archive.write(file, f"deliverables/{rel}")
                manifest["local_files"].append(rel)
            # Durable copies of deliverables whose local file a redeploy removed
            # (BUGS #344). A file already archived from disk is not added twice.
            from backend.services.deliverable_files import (
                KEY_PREFIX,
                durable_storage,
                read_durable,
            )

            for dkey in dkeys:
                rel = dkey[len(KEY_PREFIX) :]
                if rel in manifest["local_files"]:
                    continue
                if durable_storage() is None:
                    # Not on disk and its copy can't be read: an archive without it
                    # must not satisfy the export check.
                    raise StorageError("deliverable storage is not configured (SUPABASE_URL/KEY)")
                data = read_durable(dkey)
                if data is None:
                    manifest["missing"].append(dkey)
                    continue
                archive.writestr(f"deliverables/{rel}", data)
                manifest["local_files"].append(rel)
            archive.writestr("manifest.json", json.dumps(manifest, indent=2))
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return path, export_id, manifest


# ── operator CLI ───────────────────────────────────────────────────────────────


def _main(argv: Optional[List[str]] = None) -> int:
    """Operator CLI (Render shell): ``python -m backend.services.workspace_wipe
    status | restore | erase-now | retry-files``. No login involved: a closed
    workspace has no active account."""
    import argparse

    from backend.database import SessionLocal

    parser = argparse.ArgumentParser(prog="python -m backend.services.workspace_wipe")
    parser.add_argument("command", choices=["status", "restore", "erase-now", "retry-files"])
    args = parser.parse_args(argv)
    db = SessionLocal()
    try:
        if args.command == "status":
            print(json.dumps({"closing": closing_record(db), "erased": tombstone(db)}, indent=2))
            return 0
        if args.command == "restore":
            print(json.dumps(restore_workspace(db), indent=2))
            return 0
        if args.command == "erase-now":
            result = erase_due_workspace(db, force=True)
            if result is None:
                print("Nothing to erase: the workspace is not closed, or is already erased.")
                return 1
            print(json.dumps(result, indent=2))
            return 0
        print(json.dumps(retry_file_purge(db), indent=2))
        return 0
    except WipeRefused as exc:
        print(str(exc))
        return 1
    finally:
        db.close()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_main())
