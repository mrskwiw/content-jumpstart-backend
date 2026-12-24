"""QA-1223 (#342): Export Profile includes Industry and Location and labels its time zone."""

import re

import pytest
from fastapi.testclient import TestClient

from backend.main import app
from backend.models import Client, User
from backend.utils.auth import create_access_token
from tests.fixtures.model_factories import create_test_client

UID = "t22-export-user"


@pytest.fixture
def api(db_session):
    return TestClient(app)


@pytest.fixture
def owned_client(db_session):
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
    row = Client(
        **create_test_client(name="Bookshop Co", user_id=UID),
    )
    row.industry = "independent bookstore"
    row.location = "Portland, Oregon, USA"
    db_session.add(row)
    db_session.commit()
    return row


def _export(api, client_id) -> str:
    r = api.get(
        f"/api/clients/{client_id}/export-profile",
        headers={"Authorization": f"Bearer {create_access_token(data={'sub': UID})}"},
    )
    assert r.status_code == 200, r.text
    return r.text


def test_export_includes_industry_and_location(api, owned_client):
    text = _export(api, owned_client.id)
    assert "**Industry:** independent bookstore" in text
    assert "**Location:** Portland, Oregon, USA" in text


def test_export_date_names_its_time_zone(api, owned_client):
    text = _export(api, owned_client.id)
    line = next(ln for ln in text.splitlines() if ln.startswith("**Export Date:**"))
    assert re.search(r"\d{2}:\d{2} (AM|PM) UTC$", line), line


def test_missing_industry_and_location_say_not_provided(api, owned_client, db_session):
    owned_client.industry = None
    owned_client.location = None
    db_session.commit()
    text = _export(api, owned_client.id)
    assert "**Industry:** Not provided" in text
    assert "**Location:** Not provided" in text
