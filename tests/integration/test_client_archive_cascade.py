"""BUGS #327 / #329 (backend) — archiving a client cascades to its projects, and an
archived project is hidden everywhere.

Both archive paths (``POST /api/clients/{id}/archive`` and
``DELETE /api/privacy/clients/{id}?cascade=true``) soft-delete the client, its
projects, their posts and its research results with ONE shared ``deleted_at``.
Restore brings back only the rows stamped with the client's ``deleted_at``, so a
project archived on its own earlier stays archived. ``/unarchive`` authorizes with
the team-aware ownership rule, so a teammate can restore.
"""

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from backend.main import app
from backend.models import Client, Deliverable, Post, Project, Run, User
from backend.models.research_result import ResearchResult
from backend.models.team import ROLE_EDITOR, ROLE_VIEWER
from backend.schemas.client import ClientCreate
from backend.schemas.project import ProjectCreate
from backend.services import crud, team_service
from backend.utils.auth import create_access_token, get_password_hash


@pytest.fixture
def client(db_session):
    return TestClient(app)


def _user(db, uid):
    u = User(
        id=uid,
        email=f"{uid}@example.com",
        hashed_password=get_password_hash("Password123!"),  # pragma: allowlist secret
        full_name=f"Name {uid}",
        is_active=True,
        email_verified=True,
    )
    db.add(u)
    db.commit()
    db.refresh(u)
    return u


def _hdr(uid):
    return {"Authorization": f"Bearer {create_access_token(data={'sub': uid})}"}


def _mk_client(db, owner, name="Archive Co"):
    return crud.create_client(
        db,
        ClientCreate(
            name=name,
            email=f"c-{owner.id}@example.com",
            business_description="A sufficiently long business description for the client model.",
            ideal_customer="Customers",
            main_problem_solved="Problems",
        ),
        user_id=owner.id,
    )


def _mk_project(db, owner, cl, name="Proj"):
    return crud.create_project(
        db, ProjectCreate(name=name, client_id=cl.id, num_posts=3), user_id=owner.id
    )


def _mk_post(db, project, cl):
    run = Run(id=f"run-{project.id}", project_id=project.id, status="succeeded")
    db.add(run)
    db.flush()
    post = Post(
        id=f"post-{project.id}",
        project_id=project.id,
        run_id=run.id,
        content="Hello world post content",
        template_id="1",
        template_name="Problem Recognition",
        target_platform="linkedin",
        word_count=4,
        status="approved",
    )
    db.add(post)
    db.commit()
    return post


def _listed_project_ids(client, uid):
    r = client.get("/api/projects/", headers=_hdr(uid))
    assert r.status_code == 200, r.text
    return {p["id"] for p in r.json()["items"]}


def _listed_client_ids(client, uid, archived=False):
    r = client.get("/api/clients/", params={"archived": str(archived).lower()}, headers=_hdr(uid))
    assert r.status_code == 200, r.text
    return {c["id"] for c in r.json()}


def _assert_hidden(client, db, owner, cl, project):
    assert project.id not in _listed_project_ids(client, owner.id)
    assert client.get(f"/api/projects/{project.id}", headers=_hdr(owner.id)).status_code == 404
    r = client.post(
        "/api/generator/generate-all",
        json={"project_id": project.id, "client_id": cl.id},
        headers=_hdr(owner.id),
    )
    assert r.status_code == 404, r.text
    detail = r.json()["detail"]
    assert isinstance(detail, str) and "not found" in detail.lower()
    assert "Traceback" not in detail and "Error" not in detail
    db.expire_all()
    row = db.query(Project).filter(Project.id == project.id).one()
    client_row = db.query(Client).filter(Client.id == cl.id).one()
    assert row.is_deleted is True
    # one shared timestamp for the whole cascade
    assert row.deleted_at == client_row.deleted_at
    post = db.query(Post).filter(Post.project_id == project.id).one()
    assert post.is_deleted is True
    assert post.deleted_at == client_row.deleted_at


def test_archived_client_projects_hidden_everywhere(client, db_session):
    owner = _user(db_session, "arc-owner")
    cl = _mk_client(db_session, owner)
    project = _mk_project(db_session, owner, cl)
    _mk_post(db_session, project, cl)
    assert project.id in _listed_project_ids(client, owner.id)

    r = client.post(f"/api/clients/{cl.id}/archive", headers=_hdr(owner.id))
    assert r.status_code == 200, r.text

    _assert_hidden(client, db_session, owner, cl, project)


def test_privacy_delete_and_archive_are_equivalent(client, db_session):
    owner = _user(db_session, "prv-owner")
    cl = _mk_client(db_session, owner)
    project = _mk_project(db_session, owner, cl)
    _mk_post(db_session, project, cl)

    r = client.delete(
        f"/api/privacy/clients/{cl.id}", params={"cascade": "true"}, headers=_hdr(owner.id)
    )
    assert r.status_code == 200, r.text

    _assert_hidden(client, db_session, owner, cl, project)


def test_unarchive_restores_client_and_projects(client, db_session):
    owner = _user(db_session, "unarc-owner")
    cl = _mk_client(db_session, owner)
    project = _mk_project(db_session, owner, cl)
    post = _mk_post(db_session, project, cl)
    research = ResearchResult(
        id="rr-unarc",
        client_id=cl.id,
        user_id=owner.id,
        tool_name="voice_analysis",
        status="completed",
    )
    db_session.add(research)
    db_session.commit()

    assert client.post(f"/api/clients/{cl.id}/archive", headers=_hdr(owner.id)).status_code == 200
    assert cl.id in _listed_client_ids(client, owner.id, archived=True)
    assert client.get(f"/api/clients/{cl.id}", headers=_hdr(owner.id)).status_code == 404

    r = client.post(f"/api/clients/{cl.id}/unarchive", headers=_hdr(owner.id))
    assert r.status_code == 200, r.text

    assert cl.id in _listed_client_ids(client, owner.id)
    assert project.id in _listed_project_ids(client, owner.id)
    assert client.get(f"/api/clients/{cl.id}", headers=_hdr(owner.id)).status_code == 200
    assert client.get(f"/api/projects/{project.id}", headers=_hdr(owner.id)).status_code == 200
    db_session.expire_all()
    assert db_session.get(Post, post.id).is_deleted is False
    assert db_session.get(ResearchResult, "rr-unarc").is_deleted is False


def test_restore_only_restores_cascade_archived_projects(client, db_session):
    owner = _user(db_session, "only-owner")
    cl = _mk_client(db_session, owner)
    proj_a = _mk_project(db_session, owner, cl, name="Project A")
    proj_b = _mk_project(db_session, owner, cl, name="Project B")
    post_a = _mk_post(db_session, proj_a, cl)

    # A is archived on its own first (an earlier, different timestamp).
    earlier = datetime.utcnow() - timedelta(days=1)
    row_a = db_session.get(Project, proj_a.id)
    row_a.is_deleted = True
    row_a.deleted_at = earlier
    pa = db_session.get(Post, post_a.id)
    pa.is_deleted = True
    pa.deleted_at = earlier
    db_session.commit()

    assert client.post(f"/api/clients/{cl.id}/archive", headers=_hdr(owner.id)).status_code == 200
    assert client.post(f"/api/clients/{cl.id}/unarchive", headers=_hdr(owner.id)).status_code == 200

    listed = _listed_project_ids(client, owner.id)
    assert proj_b.id in listed
    assert proj_a.id not in listed
    db_session.expire_all()
    assert db_session.get(Project, proj_a.id).is_deleted is True
    assert db_session.get(Post, post_a.id).is_deleted is True
    assert db_session.get(Project, proj_b.id).is_deleted is False


def test_unarchive_by_team_member(client, db_session):
    owner = _user(db_session, "team-arc-owner")
    team = team_service.create_team(db_session, owner, "Arc Team")
    mate = _user(db_session, "team-arc-mate")
    team_service._add_member(db_session, team.id, mate, ROLE_EDITOR)
    cl = _mk_client(db_session, owner)
    project = _mk_project(db_session, owner, cl)
    assert cl.team_id == team.id

    assert client.post(f"/api/clients/{cl.id}/archive", headers=_hdr(owner.id)).status_code == 200

    r = client.post(f"/api/clients/{cl.id}/unarchive", headers=_hdr(mate.id))
    assert r.status_code == 200, r.text
    assert cl.id in _listed_client_ids(client, mate.id)
    assert project.id in _listed_project_ids(client, mate.id)


def test_unarchive_by_outsider_is_404(client, db_session):
    owner = _user(db_session, "out-owner")
    outsider = _user(db_session, "out-stranger")
    cl = _mk_client(db_session, owner)
    assert client.post(f"/api/clients/{cl.id}/archive", headers=_hdr(owner.id)).status_code == 200

    r = client.post(f"/api/clients/{cl.id}/unarchive", headers=_hdr(outsider.id))
    assert r.status_code == 404
    db_session.expire_all()
    assert db_session.get(Client, cl.id).is_deleted is True


def test_unarchive_by_view_only_teammate_is_403(client, db_session):
    """A viewer can already see the archived client in ``?archived=true``, so the
    write refusal is 403 (as ``verify_client_ownership`` answers), not 404."""
    owner = _user(db_session, "view-arc-owner")
    team = team_service.create_team(db_session, owner, "View Team")
    viewer = _user(db_session, "view-arc-viewer")
    team_service._add_member(db_session, team.id, viewer, ROLE_VIEWER)
    cl = _mk_client(db_session, owner)
    assert client.post(f"/api/clients/{cl.id}/archive", headers=_hdr(owner.id)).status_code == 200
    assert cl.id in _listed_client_ids(client, viewer.id, archived=True)

    r = client.post(f"/api/clients/{cl.id}/unarchive", headers=_hdr(viewer.id))
    assert r.status_code == 403, r.text
    assert "Traceback" not in r.text
    db_session.expire_all()
    assert db_session.get(Client, cl.id).is_deleted is True


def test_restore_legacy_privacy_delete_with_per_row_stamps(client, db_session):
    """Before the shared-stamp cascade, a privacy delete called ``soft_delete()`` per row,
    so the client, project, post and research rows carry stamps microseconds-to-
    milliseconds apart. Restore must still bring them all back, while a project
    archived on its own a day earlier stays archived."""
    owner = _user(db_session, "legacy-owner")
    cl = _mk_client(db_session, owner)
    proj = _mk_project(db_session, owner, cl, name="Legacy B")
    proj_old = _mk_project(db_session, owner, cl, name="Legacy A")
    post = _mk_post(db_session, proj, cl)
    research = ResearchResult(
        id="rr-legacy",
        client_id=cl.id,
        user_id=owner.id,
        tool_name="voice_analysis",
        status="completed",
    )
    db_session.add(research)
    db_session.commit()

    t = datetime.utcnow() - timedelta(hours=1)
    rows = [
        (db_session.get(Client, cl.id), t),
        (db_session.get(Project, proj.id), t + timedelta(milliseconds=3)),
        (db_session.get(Post, post.id), t + timedelta(milliseconds=5)),
        (db_session.get(ResearchResult, "rr-legacy"), t + timedelta(milliseconds=7)),
        (db_session.get(Project, proj_old.id), t - timedelta(days=1)),
    ]
    for row, stamp in rows:
        row.is_deleted = True
        row.deleted_at = stamp
    db_session.commit()

    r = client.post(f"/api/clients/{cl.id}/unarchive", headers=_hdr(owner.id))
    assert r.status_code == 200, r.text

    db_session.expire_all()
    assert db_session.get(Client, cl.id).is_deleted is False
    assert db_session.get(Project, proj.id).is_deleted is False
    assert db_session.get(Post, post.id).is_deleted is False
    assert db_session.get(ResearchResult, "rr-legacy").is_deleted is False
    assert db_session.get(Project, proj_old.id).is_deleted is True


def _listed_post_ids(client, uid):
    r = client.get("/api/posts/", headers=_hdr(uid))
    assert r.status_code == 200, r.text
    return {p["id"] for p in r.json()["items"]}


def _listed_run_ids(client, uid):
    r = client.get("/api/runs/", headers=_hdr(uid))
    assert r.status_code == 200, r.text
    return {x["id"] for x in r.json()}


def _listed_deliverable_ids(client, uid):
    r = client.get("/api/deliverables/", headers=_hdr(uid))
    assert r.status_code == 200, r.text
    return {x["id"] for x in r.json()}


def _mk_deliverable(db, project, cl):
    d = Deliverable(
        id=f"del-{project.id}",
        project_id=project.id,
        client_id=cl.id,
        run_id=f"run-{project.id}",
        path="data/outputs/Archive/deliverable.md",
        format="markdown",
        status="ready",
    )
    db.add(d)
    db.commit()
    return d


@pytest.mark.parametrize("superuser", [False, True])
def test_archived_client_items_hidden_from_listings(client, db_session, superuser):
    """A post, run or deliverable whose detail 404s (its project is archived) must not
    be listed either; unarchiving brings them back."""
    owner = _user(db_session, f"lst-owner-{int(superuser)}")
    if superuser:
        owner.is_superuser = True
        db_session.commit()
    cl = _mk_client(db_session, owner)
    project = _mk_project(db_session, owner, cl)
    post = _mk_post(db_session, project, cl)
    deliverable = _mk_deliverable(db_session, project, cl)
    run_id = f"run-{project.id}"
    assert post.id in _listed_post_ids(client, owner.id)
    assert run_id in _listed_run_ids(client, owner.id)
    assert deliverable.id in _listed_deliverable_ids(client, owner.id)

    assert client.post(f"/api/clients/{cl.id}/archive", headers=_hdr(owner.id)).status_code == 200

    assert post.id not in _listed_post_ids(client, owner.id)
    assert run_id not in _listed_run_ids(client, owner.id)
    assert deliverable.id not in _listed_deliverable_ids(client, owner.id)
    assert client.get(f"/api/posts/{post.id}", headers=_hdr(owner.id)).status_code == 404

    assert client.post(f"/api/clients/{cl.id}/unarchive", headers=_hdr(owner.id)).status_code == 200

    assert post.id in _listed_post_ids(client, owner.id)
    assert run_id in _listed_run_ids(client, owner.id)
    assert deliverable.id in _listed_deliverable_ids(client, owner.id)


def test_soft_deleted_post_of_live_project_not_listed(client, db_session):
    """A post soft-deleted on its own (project still live) is not listed either."""
    owner = _user(db_session, "lst-solo-owner")
    cl = _mk_client(db_session, owner)
    project = _mk_project(db_session, owner, cl)
    post = _mk_post(db_session, project, cl)
    row = db_session.get(Post, post.id)
    row.is_deleted = True
    row.deleted_at = datetime.utcnow()
    db_session.commit()

    assert post.id not in _listed_post_ids(client, owner.id)
