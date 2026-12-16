"""
In-process reconciler for generation runs whose worker died (BUGS #286).

Generation runs in a FastAPI background task, and the task settles its own
refund. A deploy, restart or crash that kills the worker leaves the run
``running`` with the charge kept. This loop calls
``backend.routers.generator.reconcile_stale_runs`` at startup and then every
``RECONCILE_INTERVAL_SECONDS`` (default 900) to close and refund such runs.

It is on by default, because it settles money owed to customers; set
``RUN_RECONCILER=false`` to turn it off. Several app workers may tick at once:
each run is claimed with a conditional UPDATE, so only one of them settles it.
"""

from __future__ import annotations

import asyncio
import logging
import os

from backend.database import SessionLocal

logger = logging.getLogger(__name__)


def enabled() -> bool:
    """Whether the reconciler loop runs (``RUN_RECONCILER``, default true)."""
    return os.getenv("RUN_RECONCILER", "true").strip().lower() not in ("0", "false", "no")


def _interval_seconds() -> int:
    """Seconds between passes (``RECONCILE_INTERVAL_SECONDS``, at least 60)."""
    try:
        return max(60, int(os.getenv("RECONCILE_INTERVAL_SECONDS", "900")))
    except ValueError:
        return 900


def _tick() -> None:
    """One synchronous reconciliation pass (run off the event loop via to_thread)."""
    from backend.routers.generator import reconcile_stale_runs

    db = SessionLocal()
    try:
        summary = reconcile_stale_runs(db)
        if summary["closed"]:
            logger.warning("run reconciler: %s", summary)
    finally:
        db.close()


async def reconciler_loop(stop: asyncio.Event) -> None:
    """Run ``_tick`` now and then every interval until ``stop`` is set."""
    interval = _interval_seconds()
    logger.info("Run reconciler started (every %ss)", interval)
    while not stop.is_set():
        try:
            await asyncio.to_thread(_tick)
        except Exception:  # noqa: BLE001 - never let one bad pass kill the loop
            logger.exception("run reconciler pass failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass
