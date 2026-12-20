"""Project status lifecycle (BUGS #302).

A project moves forward through ``draft`` -> ``ready`` -> ``qa`` -> ``exported`` ->
``delivered``. Generation owns ``generating`` (a claim, written by the generator
router); this module owns the export and delivery steps, and the ordering rule that
a later re-export, re-delivery or regeneration never moves a project backwards.
"""

import logging
from typing import Optional

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from backend.models import Project
from backend.utils.query_cache import invalidate_related_caches

logger = logging.getLogger(__name__)

STATUS_GENERATING = "generating"
STATUS_QA = "qa"
STATUS_EXPORTED = "exported"
STATUS_DELIVERED = "delivered"

# Forward order. Anything not listed (``error``, NULL, unknown) ranks below ``draft``.
_ORDER = ("draft", "ready", STATUS_QA, STATUS_EXPORTED, STATUS_DELIVERED)


def _rank(status: Optional[str]) -> int:
    """Position of ``status`` in the forward order; -1 when it is not part of it."""
    return _ORDER.index(status) if status in _ORDER else -1


def status_after_generation(prior_status: Optional[str]) -> str:
    """The status a successful generation leaves behind.

    New content opens review (``qa``), but a project already exported or delivered
    keeps that status: regenerating some posts must not erase the delivery record.
    """
    if _rank(prior_status) >= _rank(STATUS_EXPORTED):
        return str(prior_status)
    return STATUS_QA


def advance_project_status(db: Session, project_id: str, target: str) -> bool:
    """Move a project forward to ``target``, never backwards and never mid-generation.

    One conditional UPDATE in the caller's session (not ``crud.update_project``,
    whose cached ORM object can drop the write; see ``_set_project_status``).
    A project that is ``generating`` is left alone: that run owns the status and
    writes its own result. Errors are logged, not raised: a status write must not
    fail an export or a delivery that already succeeded.

    Args:
        db: The request's session.
        project_id: The project to advance.
        target: ``exported`` or ``delivered`` (any status in the forward order).

    Returns:
        True when the status changed.
    """
    try:
        behind = [s for s in _ORDER if _rank(s) < _rank(target)]
        # NULL / unknown statuses (e.g. ``error``) are behind every target too.
        earlier = or_(
            Project.status.in_(behind),
            Project.status.is_(None),
            Project.status.notin_([*_ORDER, STATUS_GENERATING]),
        )
        updated = (
            db.query(Project)
            .filter(Project.id == project_id, earlier)
            .update(
                {Project.status: target, Project.updated_at: func.now()},
                synchronize_session=False,
            )
        )
        db.commit()
        if updated:
            invalidate_related_caches("project", "projects", "client")
        return bool(updated)
    except Exception as err:
        logger.error(f"Failed to advance project {project_id} to {target}: {err}")
        db.rollback()
        return False
