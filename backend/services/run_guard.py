"""
Run ownership checks shared by the generation router and service (BUGS #286).

A generation run is *active* while it is ``pending`` or ``running``. Once the
reconciler or a newer generation closes it (status ``failed``), its worker may
still be alive, but it must not publish posts or rewrite the run: the run may
already have been refunded as undelivered (Codex review of f3014e6).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy.orm import Session

from backend.models import Run

ACTIVE_RUN_STATUSES = ("pending", "running")
DELIVERED_LOG_PREFIX = "Delivered at save: "


class RunNoLongerActive(Exception):
    """The run was closed (reconciled or superseded) before its worker finished."""


def lock_active_run(db: Session, run_id: str) -> None:
    """Lock the run row until the caller commits, and check it is still active.

    Reads the status as a column (not through the identity map), so the value is
    the one the lock protects. The reconciler's claim is an UPDATE of the same
    row, so it either waits for the caller's commit or lands first and makes this
    raise.

    Raises:
        RunNoLongerActive: the run is missing or no longer pending/running.
    """
    status = db.query(Run.status).filter(Run.id == run_id).with_for_update().scalar()
    if status not in ACTIVE_RUN_STATUSES:
        raise RunNoLongerActive(f"Run {run_id} was closed ({status}) before its posts were saved")


def record_delivery(db: Session, run_id: str, delivered: int) -> None:
    """Append the delivered-post count to the run's log, in the caller's transaction.

    Raises:
        RunNoLongerActive: the run is no longer pending/running.

    The reconciler settles from this count, not from the posts table: a later
    paid regeneration rewrites placeholders under the same ``run_id``, which
    would make undelivered posts look delivered (Codex review of f3014e6).
    """
    logs = db.query(Run.logs).filter(Run.id == run_id).scalar()
    entries = list(logs) if isinstance(logs, list) else []
    entries.append(
        {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "message": f"{DELIVERED_LOG_PREFIX}{int(delivered)} posts",
        }
    )
    # Conditional on the run still being active: where ``FOR UPDATE`` is a no-op
    # (SQLite), this write is what refuses a run closed after the check (Codex
    # review of 5f1096d). The caller's rollback then drops the pending posts.
    updated = (
        db.query(Run)
        .filter(Run.id == run_id, Run.status.in_(ACTIVE_RUN_STATUSES))
        .update({Run.logs: entries}, synchronize_session=False)
    )
    if updated != 1:
        raise RunNoLongerActive(f"Run {run_id} was closed before its posts were saved")


def delivered_from_logs(logs: Any) -> Optional[int]:
    """The delivered-post count ``record_delivery`` wrote, if any."""
    for entry in logs or []:
        message = entry.get("message", "") if isinstance(entry, dict) else ""
        if message.startswith(DELIVERED_LOG_PREFIX):
            count = message[len(DELIVERED_LOG_PREFIX) :].split(" ", 1)[0]
            return int(count) if count.isdigit() else None
    return None
