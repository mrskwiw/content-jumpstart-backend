"""QA-1223 (#342): a team name has a maximum length; longer is a clean 422."""

import pytest
from fastapi.testclient import TestClient

from backend.main import app
from tests.integration.test_team_invites import _hdr, _user


@pytest.fixture
def client(db_session):
    return TestClient(app)


def test_name_over_the_limit_is_422_and_creates_nothing(client, db_session):
    user = _user(db_session, "tn-long")
    r = client.post("/api/teams", json={"name": "x" * 81}, headers=_hdr(user.id))
    assert r.status_code == 422
    assert client.get("/api/teams/me", headers=_hdr(user.id)).json()["team"] is None


def test_name_at_the_limit_is_accepted(client, db_session):
    user = _user(db_session, "tn-ok")
    r = client.post("/api/teams", json={"name": "y" * 80}, headers=_hdr(user.id))
    assert r.status_code == 201
    assert r.json()["name"] == "y" * 80
