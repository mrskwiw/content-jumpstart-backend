"""BUGS #343 (final review I2): archiving a client stops its scheduled posts.

Archive cancels the client's pending scheduled posts, stamped with the archive's
``deleted_at`` marker. Restore re-queues only those cascade-cancelled posts whose
time is still ahead; past-due ones stay cancelled and the restore response says how
many. The scheduler never publishes a post of an archived client (defense in depth).
"""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from backend.main import app
from backend.models import Client
from backend.models.distribution import ScheduledPost
from backend.services import data_privacy_service
from backend.services.distribution import orchestrator
from tests.integration.test_client_archive_cascade import _hdr, _mk_client, _mk_project, _user


@pytest.fixture
def client(db_session):
    return TestClient(app)


def _sp(db, owner, cl, project, sp_id, *, when, status="pending", by_project_only=False):
    row = ScheduledPost(
        id=sp_id,
        user_id=owner.id,
        project_id=project.id if project is not None else None,
        client_id=None if by_project_only else cl.id,
        platform="stub",
        content=f"content {sp_id}",
        scheduled_for=when,
        status=status,
    )
    db.add(row)
    db.commit()
    return row


def _status(db, sp_id):
    db.expire_all()
    return db.get(ScheduledPost, sp_id).status


def _now():
    return datetime.now(timezone.utc)


def test_archive_cancels_pending_scheduled_posts(client, db_session):
    owner = _user(db_session, "sp-arc-owner")
    cl = _mk_client(db_session, owner)
    project = _mk_project(db_session, owner, cl)
    _sp(db_session, owner, cl, project, "sp-a1", when=_now() + timedelta(days=1))
    _sp(
        db_session,
        owner,
        cl,
        project,
        "sp-a2",
        when=_now() + timedelta(days=2),
        by_project_only=True,
    )
    _sp(db_session, owner, cl, None, "sp-a3", when=_now() + timedelta(days=3))
    _sp(
        db_session,
        owner,
        cl,
        project,
        "sp-posted",
        when=_now() - timedelta(days=1),
        status="posted",
    )
    _sp(db_session, owner, cl, project, "sp-draft", when=_now() + timedelta(days=1), status="draft")

    r = client.post(f"/api/clients/{cl.id}/archive", headers=_hdr(owner.id))
    assert r.status_code == 200, r.text

    for sp_id in ("sp-a1", "sp-a2", "sp-a3"):
        assert _status(db_session, sp_id) == "canceled"
    assert _status(db_session, "sp-posted") == "posted"
    assert _status(db_session, "sp-draft") == "draft"


def test_archive_leaves_other_clients_posts_alone(client, db_session):
    owner = _user(db_session, "sp-other-owner")
    cl = _mk_client(db_session, owner, name="Archived Co")
    other = _mk_client(db_session, owner, name="Live Co")
    other_project = _mk_project(db_session, owner, other)
    _sp(db_session, owner, other, other_project, "sp-live", when=_now() + timedelta(days=1))

    assert client.post(f"/api/clients/{cl.id}/archive", headers=_hdr(owner.id)).status_code == 200
    assert _status(db_session, "sp-live") == "pending"


def test_process_due_never_publishes_an_archived_clients_post(db_session):
    owner = _user(db_session, "sp-due-owner")
    cl = _mk_client(db_session, owner)
    project = _mk_project(db_session, owner, cl)
    other = _mk_client(db_session, owner, name="Live Co")
    _sp(db_session, owner, cl, project, "sp-due-arch", when=_now() - timedelta(minutes=5))
    _sp(
        db_session,
        owner,
        cl,
        project,
        "sp-due-arch-proj",
        when=_now() - timedelta(minutes=5),
        by_project_only=True,
    )
    _sp(db_session, owner, other, None, "sp-due-live", when=_now() - timedelta(minutes=5))
    # Archived without the cascade (e.g. a row archived before this fix): the
    # scheduler itself must still skip it.
    row = db_session.get(Client, cl.id)
    row.is_deleted = True
    row.deleted_at = datetime.utcnow()
    db_session.commit()

    orchestrator.process_due(db_session)

    assert _status(db_session, "sp-due-arch") == "pending"
    assert _status(db_session, "sp-due-arch-proj") == "pending"
    assert _status(db_session, "sp-due-live") == "posted"


def test_restore_requeues_future_posts_only(client, db_session):
    owner = _user(db_session, "sp-res-owner")
    cl = _mk_client(db_session, owner)
    project = _mk_project(db_session, owner, cl)
    _sp(db_session, owner, cl, project, "sp-future", when=_now() + timedelta(days=2))
    _sp(db_session, owner, cl, project, "sp-soon", when=_now() + timedelta(seconds=2))

    assert client.post(f"/api/clients/{cl.id}/archive", headers=_hdr(owner.id)).status_code == 200
    # "sp-soon"'s time passes while the client is archived.
    db_session.get(ScheduledPost, "sp-soon").scheduled_for = _now() - timedelta(hours=1)
    db_session.commit()

    r = client.post(f"/api/clients/{cl.id}/unarchive", headers=_hdr(owner.id))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["scheduledPostsRequeued"] == 1
    assert body["scheduledPostsNotRequeued"] == 1
    assert _status(db_session, "sp-future") == "pending"
    assert db_session.get(ScheduledPost, "sp-future").error_message is None
    assert _status(db_session, "sp-soon") == "canceled"


def test_posts_cancelled_before_the_archive_stay_cancelled(client, db_session):
    owner = _user(db_session, "sp-pre-owner")
    cl = _mk_client(db_session, owner)
    project = _mk_project(db_session, owner, cl)
    _sp(
        db_session,
        owner,
        cl,
        project,
        "sp-precancel",
        when=_now() + timedelta(days=2),
        status="canceled",
    )
    _sp(db_session, owner, cl, project, "sp-cascade", when=_now() + timedelta(days=2))

    assert client.post(f"/api/clients/{cl.id}/archive", headers=_hdr(owner.id)).status_code == 200
    r = client.post(f"/api/clients/{cl.id}/unarchive", headers=_hdr(owner.id))
    assert r.status_code == 200, r.text

    assert _status(db_session, "sp-precancel") == "canceled"
    assert _status(db_session, "sp-cascade") == "pending"
    assert r.json()["scheduledPostsRequeued"] == 1
    assert r.json()["scheduledPostsNotRequeued"] == 0


def test_an_earlier_archive_cycles_cancellations_are_not_requeued(db_session):
    """A post cancelled by an earlier archive (then left past-due) is not revived later."""
    owner = _user(db_session, "sp-cycle-owner")
    cl = _mk_client(db_session, owner)
    project = _mk_project(db_session, owner, cl)
    _sp(db_session, owner, cl, project, "sp-cycle", when=_now() + timedelta(days=2))
    data_privacy_service.soft_delete_client(cl.id, db_session, cascade=True)
    row = db_session.get(ScheduledPost, "sp-cycle")
    row.scheduled_for = _now() - timedelta(hours=1)
    db_session.commit()
    data_privacy_service.restore_soft_deleted_client(cl.id, db_session)
    assert _status(db_session, "sp-cycle") == "canceled"
    # Its time is moved ahead by hand later, then the client is archived and restored again:
    # the old cancellation belongs to the first archive and stays.
    db_session.get(ScheduledPost, "sp-cycle").scheduled_for = _now() + timedelta(days=5)
    db_session.commit()
    data_privacy_service.soft_delete_client(cl.id, db_session, cascade=True)
    result = data_privacy_service.restore_soft_deleted_client(cl.id, db_session)
    assert _status(db_session, "sp-cycle") == "canceled"
    assert result["scheduled_posts_requeued"] == 0


@pytest.mark.parametrize("by_project_only", [False, True])
@pytest.mark.parametrize("status", ["failed", "pending"])
def test_publish_now_refuses_an_archived_clients_post(client, db_session, by_project_only, status):
    """Codex review of 76ee1fd9: archive cancels only pending posts, so a failed post of an
    archived client stays in the queue with "Try again". A manual publish must refuse it
    and never reach the publisher."""
    owner = _user(db_session, f"sp-pn-{status}-{by_project_only}")
    cl = _mk_client(db_session, owner)
    project = _mk_project(db_session, owner, cl)
    sp_id = f"sp-pn-{status}-{int(by_project_only)}"
    _sp(
        db_session,
        owner,
        cl,
        project,
        sp_id,
        when=_now() - timedelta(minutes=5),
        status=status,
        by_project_only=by_project_only,
    )
    row = db_session.get(Client, cl.id)
    row.is_deleted = True
    row.deleted_at = datetime.utcnow()
    db_session.commit()

    r = client.post(f"/api/distribution/publish/{sp_id}", headers=_hdr(owner.id))

    assert r.status_code == 409, r.text
    assert "archived" in r.json()["detail"].lower()
    assert _status(db_session, sp_id) == status


def test_claim_refuses_an_archived_clients_post(db_session):
    """The claim itself skips archived clients, so an archive that lands between the
    check and the claim still publishes nothing."""
    owner = _user(db_session, "sp-claim-arch")
    cl = _mk_client(db_session, owner)
    _sp(db_session, owner, cl, None, "sp-claim-arch", when=_now(), status="failed")
    row = db_session.get(Client, cl.id)
    row.is_deleted = True
    row.deleted_at = datetime.utcnow()
    db_session.commit()
    sp = db_session.get(ScheduledPost, "sp-claim-arch")
    assert orchestrator._claim(db_session, sp) is False
    assert _status(db_session, "sp-claim-arch") == "failed"
