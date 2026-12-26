"""Background loop for personal notifications (NOTIFICATIONS spec §8.3).

Each tick (every ``NOTIFICATION_LOOP_SECONDS``) it emails queued alerts from the outbox
with retry/backoff, and — gated by module-level last-run timestamps — hourly scans for
credit lots about to expire and daily deletes alerts past retention. The loop never dies
on a failed tick: it logs and carries on.
"""

from __future__ import annotations

import asyncio
import html
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from agent.email_system import EmailMessage, EmailSystem
from backend.config import settings
from backend.database import SessionLocal
from backend.models import CreditLot, Notification, NotificationEmailOutbox, User
from backend.models.notification import (
    OUTBOX_FAILED,
    OUTBOX_PENDING,
    OUTBOX_SENDING,
    OUTBOX_SENT,
)
from backend.services.notification_events import notify_credits_expiring

logger = logging.getLogger(__name__)

FOOTER_TEXT = (
    "You're getting this because email is on for this alert. "
    "Change it in Settings → Notifications."
)
SETTINGS_LINK = "/dashboard/settings?tab=notifications"

ERR_SEND_FAILED = "send_failed"
ERR_NO_TRANSPORT = "no_transport"
ERR_RECIPIENT_INACTIVE = "recipient_inactive"

_EXPIRING_EVERY = timedelta(hours=1)
_CLEANUP_EVERY = timedelta(days=1)

# Module-level state; tests reset these.
_last_expiring_run: Optional[datetime] = None
_last_cleanup_run: Optional[datetime] = None
_warned_no_transport = False
_warned_base_url = False


def _clock() -> datetime:
    """Real current time (UTC); a seam so tests can advance time mid-batch."""
    return datetime.now(timezone.utc)


def _renew_lease(db: Session, row_id: str) -> bool:
    """Push one claimed row's lease out from real now and commit; True if renewed.

    A slow batch must not let a later row's lease lapse before its send, or another
    worker could reclaim and resend it. The UPDATE is conditional on the row still being
    ``sending``: if our lease lapsed and another worker already finished the row (sent,
    retry-scheduled or failed), nothing is renewed and the caller must skip the row —
    neither sending it again nor overwriting that worker's outcome.
    """
    renewed = (
        db.query(NotificationEmailOutbox)
        .filter(
            NotificationEmailOutbox.id == row_id,
            NotificationEmailOutbox.status == OUTBOX_SENDING,
        )
        .update(
            {
                "lease_until": _clock() + timedelta(minutes=settings.NOTIFICATION_LEASE_MINUTES),
            },
            synchronize_session=False,
        )
    )
    db.commit()
    return renewed == 1


def _retry_delays() -> tuple[int, ...]:
    """Backoff minutes for retries 1..N (N = ``NOTIFICATION_MAX_ATTEMPTS``)."""
    return tuple(settings.NOTIFICATION_BACKOFF_MINUTES)[: settings.NOTIFICATION_MAX_ATTEMPTS]


def _base_url() -> str:
    """``APP_BASE_URL`` (no trailing slash); warns once per process when unset."""
    global _warned_base_url
    raw = (os.getenv("APP_BASE_URL") or "").strip()
    if not raw:
        if not _warned_base_url:
            _warned_base_url = True
            logger.warning(
                "APP_BASE_URL is not set; notification emails link to https://content-jumpstart.com"
            )
        raw = "https://content-jumpstart.com"
    return raw.rstrip("/")


def build_message(row: NotificationEmailOutbox, note: Notification) -> EmailMessage:
    """Build the email for one alert (subject = title; button + settings footer).

    ``message_id`` is the outbox row id: ``EmailSystem`` sends it as the Resend
    ``Idempotency-Key`` so a retry after a lost response cannot double-send.
    """
    base = _base_url()
    link = f"{base}{str(note.link)}"
    settings_link = f"{base}{SETTINGS_LINK}"
    esc = html.escape
    body_html = (
        '<div style="font-family:Arial,Helvetica,sans-serif;max-width:560px;margin:0 auto;">'
        f"<h2>{esc(str(note.title))}</h2>"
        f"<p>{esc(str(note.body))}</p>"
        f'<p><a href="{esc(link, quote=True)}" style="display:inline-block;padding:10px 18px;'
        'background:#2563eb;color:#ffffff;text-decoration:none;border-radius:6px;">'
        "Open in Content Jumpstart</a></p>"
        '<p style="color:#6b7280;font-size:12px;">'
        f'{FOOTER_TEXT} <a href="{esc(settings_link, quote=True)}">Notification settings</a>'
        "</p></div>"
    )
    body_text = f"{str(note.body)}\n\nOpen: {link}\n\n{FOOTER_TEXT}\n{settings_link}\n"
    return EmailMessage(
        message_id=str(row.id),
        to_email=str(row.to_email),
        subject=str(note.title),
        body_text=body_text,
        body_html=body_html,
    )


def _select_due(db: Session, now: datetime, limit: int) -> list[NotificationEmailOutbox]:
    """Lock and return due outbox rows (``FOR UPDATE SKIP LOCKED``; SQLite ignores it).

    Due = ``pending`` with ``next_attempt_at <= now``, or ``sending`` whose lease has lapsed.
    """
    return (
        db.query(NotificationEmailOutbox)
        .filter(
            or_(
                and_(
                    NotificationEmailOutbox.status == OUTBOX_PENDING,
                    NotificationEmailOutbox.next_attempt_at <= now,
                ),
                and_(
                    NotificationEmailOutbox.status == OUTBOX_SENDING,
                    NotificationEmailOutbox.lease_until < now,
                ),
            )
        )
        .order_by(NotificationEmailOutbox.next_attempt_at)
        .limit(limit)
        .with_for_update(skip_locked=True)
        .all()
    )


def claim_outbox(db: Session, now: datetime, limit: int = 20) -> list[NotificationEmailOutbox]:
    """Claim due rows: set ``sending`` with a lease, commit, return them."""
    rows = _select_due(db, now, limit)
    lease = now + timedelta(minutes=settings.NOTIFICATION_LEASE_MINUTES)
    for row in rows:
        row.status = OUTBOX_SENDING  # type: ignore[assignment]
        row.lease_until = lease  # type: ignore[assignment]
    db.commit()
    return rows


def _fail(db: Session, row: NotificationEmailOutbox, code: str) -> None:
    row.status = OUTBOX_FAILED  # type: ignore[assignment]
    row.lease_until = None  # type: ignore[assignment]
    row.last_error_code = code  # type: ignore[assignment]
    db.commit()


def send_one(db: Session, row: NotificationEmailOutbox, now: datetime) -> None:
    """Send one claimed row and record the outcome (sent / retry / failed); commits.

    A preference turned off after queueing does not stop the send. A deleted or inactive
    recipient fails the row with ``recipient_inactive``. The failure code is always a
    short constant, never provider or exception text.
    """
    note = db.get(Notification, row.notification_id)
    user = db.get(User, note.user_id) if note is not None else None
    if note is None or user is None or not user.is_active or user.is_deleted:
        _fail(db, row, ERR_RECIPIENT_INACTIVE)
        return
    ok = False
    try:
        ok, _detail = EmailSystem().send_email(build_message(row, note))
    except Exception:  # noqa: BLE001 - a failed send is retried, never fatal
        logger.exception("notification email send raised (outbox %s)", row.id)
    if ok:
        row.status = OUTBOX_SENT  # type: ignore[assignment]
        row.sent_at = now  # type: ignore[assignment]
        row.lease_until = None  # type: ignore[assignment]
        row.last_error_code = None  # type: ignore[assignment]
        db.commit()
        return
    row.attempts = (row.attempts or 0) + 1  # type: ignore[assignment]
    row.last_error_code = ERR_SEND_FAILED  # type: ignore[assignment]
    row.lease_until = None  # type: ignore[assignment]
    delays = _retry_delays()
    if row.attempts <= len(delays):
        row.status = OUTBOX_PENDING  # type: ignore[assignment]
        row.next_attempt_at = now + timedelta(minutes=delays[row.attempts - 1])  # type: ignore[assignment]
    else:
        row.status = OUTBOX_FAILED  # type: ignore[assignment]
    db.commit()


def scan_expiring(db: Session, now: datetime) -> int:
    """Alert admins about lots expiring within ``CREDITS_EXPIRING_DAYS``; returns lot count."""
    lots = (
        db.query(CreditLot)
        .filter(
            CreditLot.expires_at.isnot(None),
            CreditLot.expires_at > now,
            CreditLot.expires_at <= now + timedelta(days=settings.CREDITS_EXPIRING_DAYS),
            CreditLot.remaining > 0,
        )
        .all()
    )
    for lot in lots:
        notify_credits_expiring(db, lot)
    return len(lots)


def cleanup(db: Session, now: datetime) -> int:
    """Delete alerts (and their outbox rows) older than the retention window."""
    cutoff = now - timedelta(days=settings.NOTIFICATION_RETENTION_DAYS)
    old_ids = [
        nid for (nid,) in db.query(Notification.id).filter(Notification.created_at < cutoff).all()
    ]
    if not old_ids:
        return 0
    db.query(NotificationEmailOutbox).filter(
        NotificationEmailOutbox.notification_id.in_(old_ids)
    ).delete(synchronize_session=False)
    deleted = (
        db.query(Notification)
        .filter(Notification.id.in_(old_ids))
        .delete(synchronize_session=False)
    )
    db.commit()
    return int(deleted)


def run_tick(db: Session, now: datetime) -> dict[str, int]:
    """One pass: drain the outbox, then the hourly scan and daily cleanup when due."""
    global _last_expiring_run, _last_cleanup_run, _warned_no_transport
    stats = {"sent": 0, "retried": 0, "failed": 0, "expiring": 0, "deleted": 0}

    try:
        if EmailSystem().can_deliver():
            for row in claim_outbox(db, now, settings.NOTIFICATION_OUTBOX_BATCH):
                row_id = str(row.id)  # read while the session is healthy; logs use this
                try:
                    if not _renew_lease(db, row_id):
                        # Another worker finished it after our lease lapsed: skip it.
                        logger.info("outbox %s no longer ours; skipped", row_id)
                        continue
                    send_one(db, row, now)
                except Exception:  # noqa: BLE001 - one bad row must not stop the batch
                    db.rollback()
                    logger.exception("notification send_one failed (outbox %s)", row_id)
                    continue
                if row.status == OUTBOX_SENT:
                    stats["sent"] += 1
                elif row.status == OUTBOX_FAILED:
                    stats["failed"] += 1
                else:
                    stats["retried"] += 1
        elif not _warned_no_transport:
            _warned_no_transport = True
            logger.warning("No email transport configured; queued notification emails stay pending")
    except Exception:  # noqa: BLE001 - the other jobs still run this tick
        db.rollback()
        logger.exception("notification outbox job failed")

    if _last_expiring_run is None or now - _last_expiring_run >= _EXPIRING_EVERY:
        try:
            stats["expiring"] = scan_expiring(db, now)
            _last_expiring_run = now
        except Exception:  # noqa: BLE001
            db.rollback()
            logger.exception("expiring-credit scan failed")
    if _last_cleanup_run is None or now - _last_cleanup_run >= _CLEANUP_EVERY:
        try:
            stats["deleted"] = cleanup(db, now)
            _last_cleanup_run = now
        except Exception:  # noqa: BLE001
            db.rollback()
            logger.exception("notification cleanup failed")
    return stats


def _tick_once() -> None:
    """Run one tick on a fresh session."""
    db = SessionLocal()
    try:
        run_tick(db, datetime.now(timezone.utc))
    finally:
        db.close()


async def notification_loop(stop: asyncio.Event) -> None:
    """Run ``_tick_once`` every ``NOTIFICATION_LOOP_SECONDS`` until ``stop`` is set."""
    interval = settings.NOTIFICATION_LOOP_SECONDS
    logger.info("Notification loop started (every %ss)", interval)
    while not stop.is_set():
        try:
            await asyncio.to_thread(_tick_once)
        except Exception:  # noqa: BLE001 - never let one bad tick kill the loop
            logger.exception("notification tick failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass
