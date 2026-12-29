"""
Data Privacy Service - GDPR & CCPA Compliance
"""

import logging
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional
from sqlalchemy import or_
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified
from backend.models.client import GOOGLE_LISTING_COLUMNS, Client
from backend.models.distribution import ScheduledPost
from backend.models.project import Project
from backend.models.post import Post
from backend.models.research_result import ResearchResult

logger = logging.getLogger(__name__)

# Column names redacted from any export — secrets that must never leave the DB,
# even in an owner-initiated migration bundle.
_REDACTED_COLUMNS = {
    "hashed_password",
    "mfa_secret",
    "mfa_backup_codes",
    "access_token",  # platform_credentials — encrypted OAuth tokens
    "refresh_token",
}


def _json_safe(value: Any) -> Any:
    """Convert a SQLAlchemy column value into a JSON-serializable primitive."""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    # JSONB/JSON columns already arrive as dict/list/str/int/float/bool/None.
    return value


def _row_to_dict(obj: Any) -> Dict[str, Any]:
    """Serialize an ORM row to a dict, redacting secret columns."""
    out: Dict[str, Any] = {}
    for column in obj.__table__.columns:
        name = column.name
        if name in _REDACTED_COLUMNS:
            out[name] = "[REDACTED]"
            continue
        value = getattr(obj, name)
        # Redact the value of encrypted settings rows while keeping the key/metadata.
        if name == "value" and getattr(obj, "is_encrypted", False):
            out[name] = "[ENCRYPTED]"
            continue
        out[name] = _json_safe(value)
    return out


def _rows_to_list(objs: Any) -> List[Dict[str, Any]]:
    return [_row_to_dict(o) for o in objs]


def _raw_rows(
    db: Session, table: str, id_column: str = None, ids=None, missing: list = None
) -> List[Dict[str, Any]]:
    """Export rows from a table with NO ORM model (raw-SQL-managed cost tracking,
    e.g. api_calls / budget_alerts).

    ``table`` and ``id_column`` are internal constants, never user input. If the
    table is absent (e.g. schema drift or a test DB that never created it) the
    table name is appended to ``missing`` (when provided) so the caller can flag
    the export as partial rather than silently returning empty. Values are
    JSON-normalized like the ORM path.
    """
    from sqlalchemy import inspect as sqla_inspect, text, bindparam

    if table not in sqla_inspect(db.bind).get_table_names():
        if missing is not None:
            missing.append(table)
        return []
    if id_column is not None:
        if not ids:
            return []
        stmt = text(f"SELECT * FROM {table} WHERE {id_column} IN :ids").bindparams(  # nosec B608
            bindparam("ids", expanding=True)
        )
        result = db.execute(stmt, {"ids": list(ids)})
    else:
        result = db.execute(text(f"SELECT * FROM {table}"))  # nosec B608
    return [{k: _json_safe(v) for k, v in dict(r).items()} for r in result.mappings().all()]


def _mark_deleted(row: Any, stamp: datetime) -> None:
    """Soft-delete ``row`` with an explicit ``stamp`` (BUGS #327/#329).

    ``SoftDeleteMixin.soft_delete()`` reads its own clock, so a cascade built from it
    gives every row a slightly different ``deleted_at``. The cascade stamps the client
    and every row it archives with ONE value, which is how restore tells a
    cascade-archived row from one archived on its own earlier.
    """
    row.is_deleted = True
    row.deleted_at = stamp


#: Reason written on a scheduled post the client's archive cancelled (BUGS #343). The
#: bracketed archive stamp is how restore tells these from posts cancelled any other way.
ARCHIVE_CANCEL_REASON = "Canceled because the client was archived."
#: The note carries the exact archive stamp, so restore matches it far more tightly than
#: ``CASCADE_STAMP_WINDOW`` (which exists for legacy per-row stamps); a second archive
#: seconds after a first is then still told apart.
_ARCHIVE_STAMP_TOLERANCE = timedelta(milliseconds=1)
_ARCHIVE_CANCEL_RE = re.compile(r"\[client-archive (\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6})\]")


def _naive_utc(value: Optional[datetime]) -> Optional[datetime]:
    """``value`` as a naive UTC datetime (timestamptz loads aware on Postgres, naive on SQLite)."""
    if value is None or value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _archive_cancel_note(stamp: datetime) -> str:
    """The ``error_message`` for a scheduled post cancelled by the archive stamped ``stamp``."""
    naive = _naive_utc(stamp)
    return f"{ARCHIVE_CANCEL_REASON} [client-archive {naive:%Y-%m-%dT%H:%M:%S.%f}]"


def _client_scheduled_posts(db: Session, client_id: str):
    """Query of the client's scheduled posts: tagged with the client, or with one of its projects."""
    project_ids = db.query(Project.id).filter(Project.client_id == client_id)
    return db.query(ScheduledPost).filter(
        or_(ScheduledPost.client_id == client_id, ScheduledPost.project_id.in_(project_ids))
    )


def _cancel_scheduled_posts_for_archive(db: Session, client_id: str, stamp: datetime) -> int:
    """Cancel the client's pending scheduled posts, marked with the archive stamp (BUGS #343).

    Conditional on ``status == 'pending'``, so a post the scheduler claimed meanwhile is
    left to finish. Drafts are never published, so they are left alone.

    Returns:
        How many posts were cancelled.
    """
    ids = [
        row.id
        for row in _client_scheduled_posts(db, client_id)
        .filter(ScheduledPost.status == "pending")
        .with_entities(ScheduledPost.id)
        .all()
    ]
    if not ids:
        return 0
    return (
        db.query(ScheduledPost)
        .filter(ScheduledPost.id.in_(ids), ScheduledPost.status == "pending")
        .update(
            {
                ScheduledPost.status: "canceled",
                ScheduledPost.error_message: _archive_cancel_note(stamp),
            },
            synchronize_session=False,
        )
    )


def _requeue_scheduled_posts_after_restore(
    db: Session, client_id: str, stamp: Optional[datetime]
) -> tuple[int, int]:
    """Re-queue the posts the client's archive cancelled, if their time is still ahead.

    Only posts whose note carries this archive's exact stamp (the note is written from
    the same value as the client's ``deleted_at``; ``_ARCHIVE_STAMP_TOLERANCE`` only
    absorbs storage rounding) are touched; posts cancelled before the archive, or by an earlier archive, stay
    cancelled. Past-due ones stay cancelled too: publishing them late could surprise
    the client.

    Returns:
        ``(requeued, not_requeued)``.
    """
    naive_stamp = _naive_utc(stamp)
    if naive_stamp is None:
        return 0, 0
    now = datetime.utcnow()
    requeued = not_requeued = 0
    rows = (
        _client_scheduled_posts(db, client_id)
        .filter(
            ScheduledPost.status == "canceled",
            ScheduledPost.error_message.like(f"{ARCHIVE_CANCEL_REASON}%"),
        )
        .all()
    )
    for row in rows:
        match = _ARCHIVE_CANCEL_RE.search(row.error_message or "")
        if not match:
            continue
        cancelled_by = datetime.strptime(match.group(1), "%Y-%m-%dT%H:%M:%S.%f")
        if abs(cancelled_by - naive_stamp) > _ARCHIVE_STAMP_TOLERANCE:
            continue
        when = _naive_utc(row.scheduled_for)
        if when is not None and when > now:
            row.status = "pending"
            row.error_message = None
            requeued += 1
        else:
            not_requeued += 1
    return requeued, not_requeued


def soft_delete_client(client_id: str, db: Session, cascade: bool = True) -> Dict:
    """Archive (soft-delete) a client, and with ``cascade`` its whole content tree.

    The one archive path for both ``POST /api/clients/{id}/archive`` and
    ``DELETE /api/privacy/clients/{id}`` (BUGS #329). With ``cascade`` the client's
    live projects, their live posts and its live research results are archived with
    the client's own ``deleted_at``; rows already archived keep their earlier stamp,
    so ``restore_soft_deleted_client`` leaves them archived.

    Raises:
        ValueError: the client does not exist or is already archived.
    """
    client = db.query(Client).filter(Client.id == client_id, Client.is_deleted.is_(False)).first()
    if not client:
        raise ValueError(f"Client {client_id} not found")
    stamp = datetime.utcnow()
    _mark_deleted(client, stamp)
    deleted_counts = {"client": 1, "projects": 0, "posts": 0, "research_results": 0}
    scheduled_posts_canceled = 0
    if cascade:
        # BUGS #343: an archived client's queued posts must not go out.
        scheduled_posts_canceled = _cancel_scheduled_posts_for_archive(db, client_id, stamp)
        for project in (
            db.query(Project)
            .filter(Project.client_id == client_id, Project.is_deleted.is_(False))
            .all()
        ):
            _mark_deleted(project, stamp)
            deleted_counts["projects"] += 1
            for post in (
                db.query(Post)
                .filter(Post.project_id == project.id, Post.is_deleted.is_(False))
                .all()
            ):
                _mark_deleted(post, stamp)
                deleted_counts["posts"] += 1
        for result in (
            db.query(ResearchResult)
            .filter(
                ResearchResult.client_id == client_id,
                ResearchResult.is_deleted.is_(False),
            )
            .all()
        ):
            _mark_deleted(result, stamp)
            deleted_counts["research_results"] += 1
    db.commit()
    return {
        "status": "success",
        "client_id": client_id,
        "deleted_at": stamp.isoformat(),
        "deleted_counts": deleted_counts,
        "scheduled_posts_canceled": scheduled_posts_canceled,
        "recovery_period_days": 30,
    }


def anonymize_client(client_id: str, db: Session) -> Dict:
    client = db.query(Client).filter(Client.id == client_id, Client.is_deleted.is_(False)).first()
    if not client:
        raise ValueError(f"Client {client_id} not found")
    anon_id = uuid.uuid4().hex[:8]
    client.name = f"ANONYMIZED_USER_{anon_id}"
    client.email = f"deleted_{anon_id}@anonymized.local"
    client.business_description = None
    client.ideal_customer = None
    client.main_problem_solved = None
    client.notes = None  # BUGS #337: free text about the client
    # BUGS #359: the confirmed Google listing identifies the business. Flag every
    # column as written even when it was already None when loaded: a listing saved
    # after this row was loaded must still be cleared by this commit.
    for column in GOOGLE_LISTING_COLUMNS:
        setattr(client, column, None)
        flag_modified(client, column)
    client.is_deleted = True
    client.deleted_at = datetime.utcnow()
    db.commit()
    return {
        "status": "success",
        "client_id": client_id,
        "anonymized_at": client.deleted_at.isoformat(),
    }


def export_client_data(client_id: str, db: Session) -> Dict:
    """Package ALL data owned by a client into a JSON-serializable bundle.

    GDPR Article 15 / CCPA Right to Know. Includes the client record and every
    related row across projects, posts, briefs, runs, research, keywords,
    stories, trends, deliverables and communications. Secret columns are redacted
    by ``_row_to_dict``.
    """
    from backend.models import (
        Brief,
        ClientKeyword,
        Communication,
        Deliverable,
        MinedStory,
        Run,
        TrendsKeywordInsight,
        TrendsSearch,
    )

    client = db.query(Client).filter(Client.id == client_id).first()
    if not client:
        raise ValueError(f"Client {client_id} not found")

    projects = db.query(Project).filter(Project.client_id == client_id).all()
    project_ids = [p.id for p in projects]

    posts = db.query(Post).filter(Post.project_id.in_(project_ids)).all() if project_ids else []
    briefs = db.query(Brief).filter(Brief.project_id.in_(project_ids)).all() if project_ids else []
    runs = db.query(Run).filter(Run.project_id.in_(project_ids)).all() if project_ids else []

    return {
        "export_metadata": {
            "client_id": client_id,
            "exported_at": datetime.utcnow().isoformat(),
            "format": "json",
            "version": "2.0",
            "scope": "client",
        },
        "client": _row_to_dict(client),
        "projects": _rows_to_list(projects),
        "briefs": _rows_to_list(briefs),
        "runs": _rows_to_list(runs),
        "posts": _rows_to_list(posts),
        "deliverables": _rows_to_list(
            db.query(Deliverable).filter(Deliverable.client_id == client_id).all()
        ),
        "research_results": _rows_to_list(
            db.query(ResearchResult).filter(ResearchResult.client_id == client_id).all()
        ),
        "client_keywords": _rows_to_list(
            db.query(ClientKeyword).filter(ClientKeyword.client_id == client_id).all()
        ),
        "mined_stories": _rows_to_list(
            db.query(MinedStory).filter(MinedStory.client_id == client_id).all()
        ),
        "trends_searches": _rows_to_list(
            db.query(TrendsSearch).filter(TrendsSearch.client_id == client_id).all()
        ),
        "trends_keyword_insights": _rows_to_list(
            db.query(TrendsKeywordInsight).filter(TrendsKeywordInsight.client_id == client_id).all()
        ),
        "communications": _rows_to_list(
            db.query(Communication).filter(Communication.client_id == client_id).all()
        ),
    }


def _export_row(row: Dict[str, Any]) -> Dict[str, Any]:
    """Serialize one table row (a column→value mapping), redacting secrets."""
    out: Dict[str, Any] = {}
    for name, value in row.items():
        if name in _REDACTED_COLUMNS:
            out[name] = "[REDACTED]"
        elif name == "value" and row.get("is_encrypted"):
            out[name] = "[ENCRYPTED]"
        else:
            out[name] = _json_safe(value)
    return out


def _new_export_id() -> str:
    from backend.services.workspace_wipe import new_export_id

    return new_export_id()


def export_full_instance(db: Session) -> Dict:
    """Dump the entire instance database into one JSON bundle for migration.

    Superuser-only (enforced at the router). Every table is included so the
    customer can migrate elsewhere — enumerated from the ORM metadata plus the
    raw-SQL cost tables, so a newly added table can't be silently left out (the
    hand-written list it replaces had missed nine, incl. teams, media jobs and
    post approvals). This is the "export first" half of a client exit, so it has
    to be complete. Secret columns (password hashes, MFA secrets, OAuth tokens,
    encrypted setting / instance-config values) are redacted.

    Distinct from ``export_user_data`` (one user's GDPR subject access) and from
    ``export_service.py`` (DOCX/PDF/CSV deliverables). See project/CLAUDE.md →
    "Export means three unrelated things".
    """
    from sqlalchemy import inspect as sqla_inspect, text

    import backend.models  # noqa: F401 - registers every model on the metadata
    from backend.database import Base

    existing = set(sqla_inspect(db.bind).get_table_names())
    data: Dict[str, Any] = {}
    counts: Dict[str, int] = {}
    missing_tables: List[str] = []
    for table in Base.metadata.sorted_tables:
        if table.name not in existing:
            missing_tables.append(table.name)
            continue
        rows = [_export_row(dict(r)) for r in db.execute(table.select()).mappings().all()]
        data[table.name] = rows
        counts[table.name] = len(rows)

    # Raw-SQL cost-tracking tables (no ORM model) — full dump for migration.
    for raw_table in ("api_calls", "budget_alerts"):
        if raw_table not in existing:
            missing_tables.append(raw_table)
            continue
        result = db.execute(text(f"SELECT * FROM {raw_table}"))  # nosec B608 - constant
        rows = [_export_row(dict(r)) for r in result.mappings().all()]
        data[raw_table] = rows
        counts[raw_table] = len(rows)
    if missing_tables:
        logger.warning("Instance export is PARTIAL — missing tables: %s", missing_tables)

    return {
        "export_metadata": {
            "exported_at": datetime.utcnow().isoformat(),
            "format": "json",
            "version": "1.1",
            "scope": "instance",
            # Presented back to the client-exit wipe as proof this export arrived.
            "export_id": _new_export_id(),
            "partial": bool(missing_tables),
            "missing_tables": missing_tables,
            "row_counts": counts,
            "redacted_columns": sorted(_REDACTED_COLUMNS)
            + ["settings.value / instance_config.value (when encrypted)"],
        },
        "data": data,
    }


def export_user_data(user_id: str, db: Session) -> Dict:
    """Export ALL data associated with a single user account (GDPR Article 15).

    Comprehensive subject-access export: the user's account record, every row
    keyed directly to their ``user_id`` (settings, credits, billing,
    communications, audit, assistant conversations), and the full content tree
    they generated — reached through the clients/projects they created (posts,
    briefs, runs, deliverables, keywords, trends detail, story usage, messages).
    Secret columns are redacted by ``_row_to_dict``.
    """
    from backend.models import (
        AuditLog,
        Brief,
        Client,
        ClientKeyword,
        Communication,
        Conversation,
        CreditTransaction,
        DeletionAuditLog,
        Deliverable,
        Message,
        MinedStory,
        Notification,
        NotificationPreference,
        Post,
        Project,
        ResearchResult,
        Run,
        Setting,
        StoryUsage,
        StripeCustomer,
        StripePayment,
        TrendsInterestData,
        TrendsKeywordInsight,
        TrendsRelatedQuery,
        TrendsSearch,
        User,
    )

    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise ValueError(f"User {user_id} not found")

    def by_user(model):
        return _rows_to_list(db.query(model).filter(model.user_id == user_id).all())

    def by_ids(model, column, ids):
        if not ids:
            return []
        return _rows_to_list(db.query(model).filter(column.in_(ids)).all())

    from sqlalchemy import or_

    def or_rows(model, *pairs):
        """Serialize rows of `model` matching ANY (column, ids) with non-empty ids.

        Used so records that carry no user_id (only client_id/project_id, e.g.
        trends_keyword_insights) or that may be scoped to the user's client OR
        project are still captured exhaustively.
        """
        conds = [col.in_(ids) for col, ids in pairs if ids]
        return _rows_to_list(db.query(model).filter(or_(*conds)).all()) if conds else []

    def or_objs(model, base_cond, *pairs):
        conds = [base_cond] + [col.in_(ids) for col, ids in pairs if ids]
        return db.query(model).filter(or_(*conds)).all()

    # Resolve the id sets the child records hang off.
    clients = db.query(Client).filter(Client.user_id == user_id).all()
    projects = db.query(Project).filter(Project.user_id == user_id).all()
    conversations = db.query(Conversation).filter(Conversation.user_id == user_id).all()
    client_ids = [c.id for c in clients]
    project_ids = [p.id for p in projects]
    conversation_ids = [c.id for c in conversations]

    # Stories & trends: user-owned OR scoped to the user's clients/projects.
    mined_stories = or_objs(
        MinedStory,
        MinedStory.user_id == user_id,
        (MinedStory.project_id, project_ids),
        (MinedStory.client_id, client_ids),
    )
    story_ids = [s.id for s in mined_stories]
    trends_searches = or_objs(
        TrendsSearch,
        TrendsSearch.user_id == user_id,
        (TrendsSearch.project_id, project_ids),
        (TrendsSearch.client_id, client_ids),
    )
    search_ids = [t.id for t in trends_searches]

    # Cost-tracking tables (raw SQL, no ORM). The project_id column may hold a
    # client_id as a fallback (token_sync_service), so query BOTH id sets.
    cost_ids = project_ids + client_ids
    missing_tables: List[str] = []
    api_calls = _raw_rows(db, "api_calls", "project_id", cost_ids, missing_tables)
    budget_alerts = _raw_rows(db, "budget_alerts", "project_id", cost_ids, missing_tables)
    if missing_tables:
        logger.warning(
            "User export for %s is PARTIAL — missing raw tables: %s",
            user_id,
            missing_tables,
        )

    from backend.models import (
        PlatformCredential,
        PostMetric,
        PostedContent,
        ScheduledPost,
    )

    return {
        "export_metadata": {
            "partial": bool(missing_tables),
            "missing_tables": missing_tables,
            "user_id": user_id,
            "exported_at": datetime.utcnow().isoformat(),
            "format": "json",
            "version": "2.0",
            "scope": "user",
        },
        "account": _row_to_dict(user),
        # Account-level records keyed directly to the user.
        "settings": by_user(Setting),
        "credit_transactions": by_user(CreditTransaction),
        "stripe_customers": by_user(StripeCustomer),
        "stripe_payments": by_user(StripePayment),
        "communications": by_user(Communication),
        # Personal alerts and the person's email choices (NOTIFICATIONS spec §8.6).
        "notifications": [
            {
                "id": n.id,
                "event_type": n.event_type,
                "title": n.title,
                "body": n.body,
                "link": n.link,
                "read_at": _json_safe(n.read_at),
                "created_at": _json_safe(n.created_at),
            }
            for n in db.query(Notification)
            .filter(Notification.user_id == user_id)
            .order_by(Notification.created_at.desc(), Notification.id.desc())
            .all()
        ],
        "notification_preferences": {
            p.event_type: bool(p.email_enabled)
            for p in db.query(NotificationPreference)
            .filter(NotificationPreference.user_id == user_id)
            .all()
        },
        "audit_log": _rows_to_list(db.query(AuditLog).filter(AuditLog.user_id == user_id).all()),
        "deletion_audit_log": _rows_to_list(
            db.query(DeletionAuditLog).filter(DeletionAuditLog.deleted_by_user_id == user_id).all()
        ),
        # Assistant history (user-owned).
        "conversations": _rows_to_list(conversations),
        "messages": by_ids(Message, Message.conversation_id, conversation_ids),
        # Clients + their full content tree.
        "clients": _rows_to_list(clients),
        "client_keywords": by_ids(ClientKeyword, ClientKeyword.client_id, client_ids),
        "projects": _rows_to_list(projects),
        "briefs": by_ids(Brief, Brief.project_id, project_ids),
        "runs": by_ids(Run, Run.project_id, project_ids),
        "posts": by_ids(Post, Post.project_id, project_ids),
        "deliverables": or_rows(
            Deliverable,
            (Deliverable.client_id, client_ids),
            (Deliverable.project_id, project_ids),
        ),
        "research_results": by_user(ResearchResult),
        "trends_searches": _rows_to_list(trends_searches),
        "trends_interest_data": by_ids(
            TrendsInterestData, TrendsInterestData.search_id, search_ids
        ),
        "trends_related_queries": by_ids(
            TrendsRelatedQuery, TrendsRelatedQuery.search_id, search_ids
        ),
        "trends_keyword_insights": or_rows(
            TrendsKeywordInsight,
            (TrendsKeywordInsight.client_id, client_ids),
            (TrendsKeywordInsight.project_id, project_ids),
        ),
        "mined_stories": _rows_to_list(mined_stories),
        "story_usage": or_rows(
            StoryUsage,
            (StoryUsage.story_id, story_ids),
            (StoryUsage.project_id, project_ids),
        ),
        # Raw-SQL cost-tracking tables (no ORM model), project/client-scoped.
        "api_calls": api_calls,
        "budget_alerts": budget_alerts,
        # Phase 10/11 — distribution + analytics (tokens redacted).
        "platform_credentials": by_user(PlatformCredential),
        "scheduled_posts": by_user(ScheduledPost),
        "posted_content": by_user(PostedContent),
        "post_metrics": by_user(PostMetric),
    }


def _refuse_while_owning_a_shared_team(db: Session, user_id: str) -> None:
    """Refuse self-deletion while the user owns a team that has other members.

    The team would otherwise be left with an owner who can never act again
    (Codex review of 6eaee6d). Ownership is transferred from the Team page.
    """
    from backend.models import Team, TeamMember

    shared = (
        db.query(Team.id)
        .join(TeamMember, TeamMember.team_id == Team.id)
        .filter(Team.owner_user_id == user_id, TeamMember.user_id != user_id)
        .first()
    )
    if shared is not None:
        db.rollback()
        raise PermissionError(
            "Transfer ownership of your team to another member before deleting your account"
        )


def delete_user_account(user_id: str, db: Session) -> Dict:
    """Soft-delete and deactivate a user account, revoking its sessions.

    Restorable by an administrator for ``RECOVERY_DAYS``; after that
    ``account_erasure`` erases the account's personal data for good.

    Operators have no stake in the data, so this does NOT cascade to the
    clients/projects they created (those belong to the instance). Refuses to
    delete the last active superuser to avoid locking out the instance. Raises
    PermissionError for that guard, ValueError for not-found / already-deleted.
    """
    from datetime import timezone
    from backend.models import User
    from backend.services.account_erasure import RECOVERY_DAYS

    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise ValueError(f"User {user_id} not found")
    if user.is_deleted:
        raise ValueError(f"User {user_id} is already deleted")

    # Always, not only when the user looks like an admin now: a concurrent
    # promotion could make them one (Codex reviews of 73fc697 and a8d42e5).
    # Locks the admin set and re-reads the user; committed with the delete below.
    from backend.services.admin_guard import guard_admin_removal

    guard_admin_removal(db, user, "delete")
    if user.is_deleted:
        db.rollback()
        raise ValueError(f"User {user_id} is already deleted")
    _refuse_while_owning_a_shared_team(db, user_id)

    now = datetime.now(timezone.utc)
    user.is_active = False
    user.is_deleted = True
    user.deleted_at = now
    user.password_changed_at = now  # revoke all of this user's sessions
    db.commit()
    return {
        "status": "success",
        "user_id": user_id,
        "deleted_at": now.isoformat(),
        "recovery_period_days": RECOVERY_DAYS,
    }


def restore_user_account(user_id: str, db: Session) -> Dict:
    """Restore a soft-deleted user account (superuser-gated at the router).

    Sessions stay revoked (password_changed_at unchanged) — the user signs in
    again after restore.
    """
    from backend.models import User

    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise ValueError(f"User {user_id} not found")
    if not user.is_deleted:
        raise ValueError(f"User {user_id} is not deleted")
    from backend.services.account_erasure import RECOVERY_DAYS, recovery_window_over
    from backend.services.admin_guard import lock_admin_set

    # Restoring can bring back an active admin: same lock as every other change
    # to the admin set (Codex review of a8d42e5).
    lock_admin_set(db)
    db.refresh(user)

    if recovery_window_over(user):
        # Past the window the account is (or is about to be) erased for good;
        # restoring it would resurrect an anonymised shell (BUGS #287).
        raise ValueError(
            f"User {user_id} is past the {RECOVERY_DAYS}-day recovery window and cannot be restored"
        )

    user.is_deleted = False
    user.deleted_at = None
    user.is_active = True
    db.commit()
    return {"status": "success", "user_id": user_id, "restored": True}


# How far a cascaded row's ``deleted_at`` may sit from its client's and still count as
# part of that client's archive. Legacy per-row stamps differ by milliseconds; a project
# archived on its own is normally minutes to days earlier.
CASCADE_STAMP_WINDOW = timedelta(seconds=2)


def restore_soft_deleted_client(client_id: str, db: Session) -> Dict:
    """Restore an archived client and the rows its archive cascaded to (BUGS #327).

    Only projects, posts and research results whose ``deleted_at`` lies within
    ``CASCADE_STAMP_WINDOW`` of the client's are restored: those are the rows the
    client's archive stamped. Today's cascade gives them the client's exact stamp; a
    privacy delete made before that stamped each row with its own ``utcnow()``,
    microseconds to milliseconds apart, so an exact match would leave those children
    archived. A project archived on its own before the client stays archived.

    Scheduled posts the archive cancelled are re-queued when their time is still
    ahead; past-due ones stay cancelled and are counted (BUGS #343).

    Raises:
        ValueError: the client is not archived, or was archived over 90 days ago.
    """
    client = db.query(Client).filter(Client.id == client_id, Client.is_deleted.is_(True)).first()
    if not client:
        raise ValueError(f"Client {client_id} not in deleted records")
    stamp = client.deleted_at
    # timestamptz columns load aware on Postgres, naive on SQLite: compare in naive UTC.
    naive_stamp = (
        stamp.astimezone(timezone.utc).replace(tzinfo=None)
        if stamp is not None and stamp.tzinfo is not None
        else stamp
    )
    if naive_stamp and (datetime.utcnow() - naive_stamp).days > 90:
        raise ValueError(
            f"Client {client_id} was deleted more than 90 days ago and cannot be restored"
        )
    client.restore()
    if stamp is not None:
        lo, hi = stamp - CASCADE_STAMP_WINDOW, stamp + CASCADE_STAMP_WINDOW
        projects = (
            db.query(Project)
            .filter(
                Project.client_id == client_id,
                Project.is_deleted.is_(True),
                Project.deleted_at.between(lo, hi),
            )
            .all()
        )
        for p in projects:
            p.restore()
            for post in (
                db.query(Post)
                .filter(
                    Post.project_id == p.id,
                    Post.is_deleted.is_(True),
                    Post.deleted_at.between(lo, hi),
                )
                .all()
            ):
                post.restore()
        for result in (
            db.query(ResearchResult)
            .filter(
                ResearchResult.client_id == client_id,
                ResearchResult.is_deleted.is_(True),
                ResearchResult.deleted_at.between(lo, hi),
            )
            .all()
        ):
            result.restore()
    requeued, not_requeued = _requeue_scheduled_posts_after_restore(db, client_id, stamp)
    db.commit()
    return {
        "status": "success",
        "client_id": client_id,
        "scheduled_posts_requeued": requeued,
        "scheduled_posts_not_requeued": not_requeued,
    }


def purge_soft_deleted_records(days_old: int, db: Session, dry_run: bool = True) -> Dict:
    cutoff = datetime.utcnow() - timedelta(days=days_old)
    clients = db.query(Client).filter(Client.is_deleted.is_(True), Client.deleted_at < cutoff).all()
    summary = {"dry_run": dry_run, "deleted": {"clients": len(clients)}}
    if not dry_run:
        for c in clients:
            db.delete(c)
        db.commit()
    return summary
