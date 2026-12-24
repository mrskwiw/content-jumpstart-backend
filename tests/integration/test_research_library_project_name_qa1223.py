"""QA-1223 (#342): the hidden research-library project never shows its internal name."""

import pytest
from fastapi.testclient import TestClient

from backend.main import app
from backend.models import Client, User
from backend.services import crud
from backend.utils.auth import create_access_token

UID = "t22-lib-user"


@pytest.fixture
def api(db_session):
    return TestClient(app)


@pytest.fixture
def library_project(db_session):
    db_session.add(
        User(
            id=UID,
            email=f"{UID}@example.com",
            hashed_password="x",  # pragma: allowlist secret
            full_name=UID,
            is_active=True,
            email_verified=True,
        )
    )
    db_session.commit()
    client = Client(
        id="client-lib22abcd",
        user_id=UID,
        name="Lib Client",
        email="lib@example.com",
        business_description="A comprehensive business description that is at least 70 characters long for validation, honestly.",
        ideal_customer="Target audience description sufficient for validation purposes here.",
        main_problem_solved="Solving business problems with comprehensive solutions.",
    )
    db_session.add(client)
    db_session.commit()
    return crud.get_or_create_research_project(db_session, client.id, UID)


def test_project_detail_shows_a_friendly_name(api, library_project):
    r = api.get(
        f"/api/projects/{library_project.id}",
        headers={"Authorization": f"Bearer {create_access_token(data={'sub': UID})}"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "Research Library"
    assert "_research_library_" not in r.text
