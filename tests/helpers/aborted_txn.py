"""Postgres' aborted-transaction rule, simulated on a SQLite test engine.

On Postgres a failed statement aborts the transaction: every later statement on that
session raises ``InFailedSqlTransaction`` until something rolls back. SQLite has no such
rule, so a test that only raises a Python exception can't see a helper that forgets to
roll back. ``AbortedTxn`` adds the rule to one engine for the length of a test.
"""

from typing import Any

from sqlalchemy import event, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session


class AbortedTxn:
    """After :meth:`fail`, every statement on the engine raises until a rollback.

    Args:
        session: The test session; its bind gets the listeners.
    """

    def __init__(self, session: Session) -> None:
        self.session = session
        self.engine = session.get_bind()
        self.aborted = False
        self.failures = 0
        self.rollbacks = 0
        self._armed: str | None = None
        event.listen(self.engine, "before_cursor_execute", self._before_execute)
        event.listen(self.engine, "rollback", self._on_rollback)
        event.listen(self.engine, "rollback_savepoint", self._on_rollback_savepoint)

    def _before_execute(self, _conn: Any, _cursor: Any, statement: str, params: Any, *_a: Any):
        """Refuse every statement while the transaction is aborted (or the armed one)."""
        if self._armed is not None and self._armed in statement:
            self._armed = None
            self.aborted = True
            self.failures += 1
        if self.aborted:
            raise OperationalError(
                statement,
                params,
                Exception("current transaction is aborted, commands ignored until rollback"),
            )

    def _on_rollback(self, _conn: Any) -> None:
        """A rollback ends the aborted transaction."""
        self.rollbacks += 1
        self.aborted = False

    def fail(self, *_args: Any, **_kwargs: Any) -> Any:
        """A read that fails the way it does on Postgres; use as a ``side_effect``.

        Runs a real SELECT (so a transaction is open), then marks it aborted and raises.
        """
        self.session.execute(text("SELECT 1"))
        self.aborted = True
        self.failures += 1
        raise OperationalError("SELECT ...", {}, Exception("server closed the connection"))

    def _on_rollback_savepoint(self, _conn: Any, _name: Any, _context: Any) -> None:
        """``ROLLBACK TO SAVEPOINT`` also ends the aborted state, as on Postgres."""
        self._on_rollback(_conn)

    def arm(self, match: str) -> None:
        """Fail the next statement containing ``match`` and abort the transaction."""
        self._armed = match

    def abort_now(self) -> None:
        """Open a transaction and mark it aborted, as after a failed statement."""
        self.session.execute(text("SELECT 1"))
        self.aborted = True

    def close(self) -> None:
        """Remove the listeners."""
        event.remove(self.engine, "before_cursor_execute", self._before_execute)
        event.remove(self.engine, "rollback", self._on_rollback)
        event.remove(self.engine, "rollback_savepoint", self._on_rollback_savepoint)
