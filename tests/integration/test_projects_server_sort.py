"""Projects list sorts server-side across pages, validated against an allowlist (QA-1223 #342)."""

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from backend.main import app
from backend.models import Client, Project, User
from backend.utils.auth import create_access_token, get_password_hash


@pytest.fixture
def api(db_session) -> TestClient:
    return TestClient(app)


@pytest.fixture
def seeded(db_session):
    user = User(
        id="user-sort",
        email="sort@example.com",
        hashed_password=get_password_hash("testpass123"),  # pragma: allowlist secret
        full_name="Sorter",
        is_active=True,
        is_superuser=False,
    )
    db_session.add(user)
    db_session.commit()
    zed = Client(id="c-zed", user_id=user.id, name="Zed Co", email="z@example.com")
    abe = Client(id="c-abe", user_id=user.id, name="Abe Co", email="a@example.com")
    db_session.add_all([zed, abe])
    db_session.commit()
    base = datetime(2026, 1, 1)
    # Creation order is the opposite of name order, so a per-page client sort can't fake it.
    names = [f"Project {c}" for c in "ZYXWVUTSRQ"]
    for i, name in enumerate(names):
        db_session.add(
            Project(
                id=f"p-{i:02d}",
                user_id=user.id,
                client_id=zed.id if i < 5 else abe.id,
                name=name,
                status="draft" if i % 2 == 0 else "delivered",
                created_at=base + timedelta(days=i),
            )
        )
    db_session.commit()
    return {"headers": {"Authorization": f"Bearer {create_access_token(data={'sub': user.id})}"}}


def _names(resp):
    assert resp.status_code == 200, resp.text
    return [p["name"] for p in resp.json()["items"]]


def test_name_sort_orders_across_pages(api, seeded):
    page1 = _names(
        api.get("/api/projects/?sort=name&order=asc&page=1&page_size=4", headers=seeded["headers"])
    )
    page2 = _names(
        api.get("/api/projects/?sort=name&order=asc&page=2&page_size=4", headers=seeded["headers"])
    )
    assert page1 == ["Project Q", "Project R", "Project S", "Project T"]
    assert page2 == ["Project U", "Project V", "Project W", "Project X"]


def test_name_sort_descending(api, seeded):
    got = _names(
        api.get("/api/projects/?sort=name&order=desc&page_size=3", headers=seeded["headers"])
    )
    assert got == ["Project Z", "Project Y", "Project X"]


def test_client_sort_uses_client_name(api, seeded):
    got = api.get("/api/projects/?sort=client&order=asc&page_size=5", headers=seeded["headers"])
    assert {p["clientId"] for p in got.json()["items"]} == {"c-abe"}


def test_status_sort_follows_workflow_order(api, seeded):
    got = api.get("/api/projects/?sort=status&order=asc&page_size=5", headers=seeded["headers"])
    assert {p["status"] for p in got.json()["items"]} == {"draft"}


def test_unknown_sort_column_is_rejected_not_passed_to_sql(api, seeded):
    for bad in ("hashed_password", "name; DROP TABLE projects", "user_id"):
        resp = api.get("/api/projects/", params={"sort": bad}, headers=seeded["headers"])
        assert resp.status_code == 422, bad
    assert api.get("/api/projects/?order=sideways", headers=seeded["headers"]).status_code == 422


def test_default_order_is_unchanged(api, seeded):
    got = _names(api.get("/api/projects/?page_size=3", headers=seeded["headers"]))
    assert got == ["Project Q", "Project R", "Project S"]
