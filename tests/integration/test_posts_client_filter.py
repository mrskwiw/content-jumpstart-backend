"""
`GET /api/posts?client_id=` narrows to one client's posts (BUGS #267).

Client Detail used to fetch the first page of *all* posts and projects and filter
them in the browser. Once a user had more than 20 projects, any client whose
projects fell off that page showed "Posts Generated: 0" (production: a client's
newest project had 33 newer projects ahead of it). The page now asks the server
for exactly one client's data, which needs this filter.
"""

import uuid

import pytest

from backend.models import Client, Post, Project, Run


def _project_with_posts(db, user_id: str, client_id: str, n: int) -> Project:
    project = Project(
        id=f"proj-{uuid.uuid4().hex[:12]}",
        name=f"Project for {client_id}",
        client_id=client_id,
        user_id=user_id,
        status="draft",
    )
    run = Run(id=f"run-{uuid.uuid4().hex[:12]}", project_id=project.id, status="completed")
    db.add_all([project, run])
    for i in range(n):
        db.add(
            Post(
                id=f"post-{uuid.uuid4().hex[:12]}",
                project_id=project.id,
                run_id=run.id,
                content=f"Post {i} for {client_id}",
            )
        )
    db.commit()
    return project


@pytest.fixture
def second_client(db_session, test_user):
    other = Client(id="client-second267", user_id=test_user.id, name="Second Client")
    db_session.add(other)
    db_session.commit()
    return other


def test_client_id_narrows_posts_to_that_client(
    client, test_user_headers, db_session, test_user, test_client, second_client
):
    _project_with_posts(db_session, test_user.id, test_client.id, 3)
    _project_with_posts(db_session, test_user.id, second_client.id, 5)

    resp = client.get(
        "/api/posts/",
        params={"client_id": test_client.id, "page_size": 500},
        headers=test_user_headers,
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert len(body["items"]) == 3
    assert body["metadata"]["total"] == 3
    assert all(p["content"].endswith(test_client.id) for p in body["items"])


def test_client_id_cannot_reach_another_users_posts(client, test_user_headers, db_session):
    from backend.models import User

    other = User(
        id="user-other267",
        email="other267@example.com",
        hashed_password="x",
        full_name="Other",
        is_active=True,
    )
    their_client = Client(id="client-theirs267", user_id=other.id, name="Theirs")
    db_session.add_all([other, their_client])
    db_session.commit()
    _project_with_posts(db_session, other.id, their_client.id, 2)

    resp = client.get(
        "/api/posts/", params={"client_id": their_client.id}, headers=test_user_headers
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["items"] == []


def test_projects_client_id_filter_beyond_first_page(
    client, test_user_headers, db_session, test_user, test_client, second_client
):
    """The target client's only project is older than 25 others — still found."""
    _project_with_posts(db_session, test_user.id, test_client.id, 1)
    for _ in range(25):
        _project_with_posts(db_session, test_user.id, second_client.id, 0)

    resp = client.get(
        "/api/projects/", params={"client_id": test_client.id}, headers=test_user_headers
    )

    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    assert len(items) >= 1
    assert {p["clientId"] for p in items} == {test_client.id}


def test_projects_list_hides_internal_research_library_projects_bug_282(
    client, test_user_headers, db_session, test_user, test_client
):
    """BUGS #282: research-only reports store deliverables under a hidden
    `_research_library_<client>` project; it leaked into the Projects list,
    Overview activity and project counts."""
    from backend.services import crud

    crud.get_or_create_research_project(db_session, test_client.id, test_user.id)
    _project_with_posts(db_session, test_user.id, test_client.id, 0)

    resp = client.get("/api/projects/", headers=test_user_headers)

    assert resp.status_code == 200, resp.text
    names = [p["name"] for p in resp.json()["items"]]
    assert names, "the real project must still be listed"
    assert not any(n.startswith("_research_library_") for n in names)


@pytest.mark.parametrize("op", ["create", "update"])
def test_reserved_research_library_name_is_rejected_codex_9451781(
    client, test_user_headers, db_session, test_user, test_client, op
):
    reserved = f"_research_library_{test_client.id}"
    if op == "create":
        resp = client.post(
            "/api/projects/",
            json={"name": reserved, "clientId": test_client.id},
            headers=test_user_headers,
        )
    else:
        project = _project_with_posts(db_session, test_user.id, test_client.id, 0)
        resp = client.put(
            f"/api/projects/{project.id}", json={"name": reserved}, headers=test_user_headers
        )

    assert resp.status_code == 422, resp.text
