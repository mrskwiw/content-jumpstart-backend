"""Keep at least one active administrator (Codex review of 73fc697, BUGS #287).

Three paths can take an administrator out of the active set: self-deletion
(``DELETE /api/privacy/account``), deactivation and demotion (``/api/admin/users``).
Each used to count the *other* active admins and then commit, with nothing
holding the count, so two of them racing — the last two admins deleting
themselves, or deactivating or demoting each other — could both pass and leave
the workspace with no administrator at all.

``ensure_another_active_admin`` locks the active-admin set before counting and
the caller commits its change in the same transaction, so those paths serialize.
"""

from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.models import User

# Postgres only: how long a removal waits behind another one before giving up.
ADMIN_LOCK_TIMEOUT = "5s"


class LastAdministratorError(PermissionError):
    """Refusal to remove the only remaining active administrator."""

    def __init__(self, action: str) -> None:
        super().__init__(f"Cannot {action} the last active administrator")


def is_active_admin(user: User) -> bool:
    """Whether removing ``user`` would shrink the active-administrator set."""
    return bool(user.is_superuser and user.is_active and not user.is_deleted)


def _lock_active_admins(db: Session) -> None:
    """Hold the active-admin rows until this transaction ends.

    Postgres: ``FOR UPDATE`` on every active admin row. A second removal waits,
    then re-reads the rows as committed, so it sees the first removal. SQLite
    ignores ``FOR UPDATE``; any write takes its database write lock, held until
    commit, which serializes the same way.
    """
    if db.get_bind().dialect.name == "sqlite":
        db.execute(text("UPDATE users SET id = id WHERE is_superuser = 1"))
        return
    db.execute(text(f"SET LOCAL lock_timeout = '{ADMIN_LOCK_TIMEOUT}'"))
    (
        db.query(User.id)
        .filter(
            User.is_superuser.is_(True),
            User.is_active.is_(True),
            User.is_deleted.is_(False),
        )
        .with_for_update()
        .all()
    )


def _count_other_active_admins(db: Session, user_id: str) -> int:
    """Active, undeleted administrators other than ``user_id``."""
    return (
        db.query(User)
        .filter(
            User.is_superuser.is_(True),
            User.is_active.is_(True),
            User.is_deleted.is_(False),
            User.id != user_id,
        )
        .count()
    )


def ensure_another_active_admin(db: Session, user_id: str, action: str) -> None:
    """Lock the admin set, then refuse if ``user_id`` is the only active admin left.

    The caller must commit its change in the same transaction (the lock lasts
    until then), and should call this only when the target is an active admin.

    Args:
        db: The session the caller will commit its change on.
        user_id: The administrator about to be deleted, deactivated or demoted.
        action: The verb for the refusal message ("delete", "deactivate", "demote").

    Raises:
        LastAdministratorError: No other active administrator would remain.
    """
    _lock_active_admins(db)
    if _count_other_active_admins(db, user_id) == 0:
        db.rollback()
        raise LastAdministratorError(action)
