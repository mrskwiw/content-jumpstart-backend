"""Keep at least one active administrator (Codex reviews of 73fc697 and a8d42e5).

Several paths change who is an active administrator. Removals: self-deletion
(``DELETE /api/privacy/account``), deactivation and demotion. Additions:
promotion, activation and restoring a deleted account. Each removal used to
count the *other* active admins and then commit with nothing holding that count.
Two removals racing (the last two admins deleting themselves, or deactivating or
demoting each other) could both pass and leave none.

Locking only the removals is not enough either. A removal that read its target
as "not an admin" before the lock could be overtaken by a promotion of that same
user, and then commit anyway. So every path that can change admin eligibility
takes the same lock *first*, then re-reads its target under it:

* removals call ``guard_admin_removal`` (lock, re-read, refuse if last);
* additions call ``lock_admin_set`` before changing anything.

The lock lasts until the caller's transaction ends, so the caller must commit
its change on the same session.
"""

from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.models import User

# Postgres only: how long a change waits behind another one before giving up.
ADMIN_LOCK_TIMEOUT = "5s"
# Postgres advisory-lock key for "the set of active administrators" (arbitrary,
# fixed; ASCII "ADMNSET1").
ADMIN_SET_LOCK_KEY = 0x41444D4E53455431


class LastAdministratorError(PermissionError):
    """Refusal to remove the only remaining active administrator."""

    def __init__(self, action: str) -> None:
        super().__init__(f"Cannot {action} the last active administrator")


def is_active_admin(user: User) -> bool:
    """Whether removing ``user`` would shrink the active-administrator set."""
    return bool(user.is_superuser and user.is_active and not user.is_deleted)


def lock_admin_set(db: Session) -> None:
    """Serialize changes to the active-admin set until this transaction ends.

    Postgres: a transaction-scoped advisory lock, a single mutex that doesn't
    depend on which rows currently match. SQLite: any write statement (even one
    matching no rows) takes the database write lock, held until commit.
    """
    if db.get_bind().dialect.name == "sqlite":
        db.execute(text("UPDATE users SET id = id WHERE is_superuser = 1"))
        return
    db.execute(text(f"SET LOCAL lock_timeout = '{ADMIN_LOCK_TIMEOUT}'"))
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": ADMIN_SET_LOCK_KEY})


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


def guard_admin_removal(db: Session, user: User, action: str) -> None:
    """Lock the admin set, re-read ``user``, and refuse if it's the last active admin.

    Call this before *any* deletion, deactivation or demotion, whatever the
    target looked like earlier: the target's state is only trusted once it has
    been re-read under the lock. On return the lock is held, and ``user``
    reflects committed state.

    Args:
        db: The session the caller will commit its change on.
        user: The account about to be deleted, deactivated or demoted.
        action: The verb for the refusal message ("delete", "deactivate", "demote").

    Raises:
        LastAdministratorError: ``user`` is an active admin and no other remains.
    """
    lock_admin_set(db)
    db.refresh(user)
    if is_active_admin(user) and _count_other_active_admins(db, str(user.id)) == 0:
        db.rollback()
        raise LastAdministratorError(action)
