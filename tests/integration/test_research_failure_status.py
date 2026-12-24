"""A crashing research tool: friendly error, refund, and a 'failed' (never 'completed') row (#325)."""

from typing import Any, Dict

import pytest
from fastapi.testclient import TestClient

from backend.main import app
from backend.models import Client, Project, User
from backend.utils.auth import get_password_hash

LEAK = "can't multiply sequence"


@pytest.fixture
def api(db_session) -> TestClient:
    return TestClient(app)


@pytest.fixture
def setup(db_session, api) -> Dict[str, Any]:
    user = User(
        id="user-failstatus",
        email="failstatus@example.com",
        hashed_password=get_password_hash("testpass123"),  # pragma: allowlist secret
        full_name="Fail Status",
        is_active=True,
        is_superuser=False,
        credit_balance=1000,
    )
    db_session.add(user)
    db_session.commit()
    client_obj = Client(
        id="client-failstatus",
        user_id=user.id,
        name="Fail Status Client",
        email="fs_client@example.com",
        business_description="A comprehensive business description that is at least 50 characters long for validation.",
        ideal_customer="Target audience description sufficient for validation purposes here.",
        main_problem_solved="Solving business problems with comprehensive solutions.",
    )
    db_session.add(client_obj)
    db_session.commit()
    project = Project(
        id="project-failstatus",
        user_id=user.id,
        client_id=client_obj.id,
        name="Fail Status Project",
        status="draft",
    )
    db_session.add(project)
    db_session.commit()
    resp = api.post(
        "/api/auth/login",
        json={
            "email": "failstatus@example.com",
            "password": "testpass123",  # pragma: allowlist secret
        },
    )
    headers = {"Authorization": f"Bearer {resp.json()['access_token']}"}
    return {"user": user, "client": client_obj, "project": project, "headers": headers}


def _run_crashing(api: TestClient, setup: Dict[str, Any], monkeypatch: pytest.MonkeyPatch):
    from backend.services.research_service import RESEARCH_TOOL_MAP

    monkeypatch.setattr(
        "backend.utils.web_search_validator.is_web_search_configured",
        lambda db, user_id: (True, "brave"),
    )

    def boom(self: Any, inputs: Dict[str, Any]) -> Any:
        raise TypeError(LEAK)

    monkeypatch.setattr(RESEARCH_TOOL_MAP["business_report"], "run_analysis", boom)
    return api.post(
        "/api/research/run",
        headers=setup["headers"],
        json={
            "project_id": setup["project"].id,
            "client_id": setup["client"].id,
            "tool": "business_report",
            "params": {"location": "Seattle, WA"},
        },
    )


def test_run_failure_message_has_no_exception_text(
    api: TestClient, setup: Dict[str, Any], db_session, monkeypatch: pytest.MonkeyPatch
) -> None:
    resp = _run_crashing(api, setup, monkeypatch)
    assert resp.status_code >= 400, resp.text
    detail = str(resp.json()["detail"])
    assert LEAK not in detail
    assert "refunded" in detail
    db_session.refresh(setup["user"])
    assert setup["user"].credit_balance == 1000


def test_failed_run_listed_as_failed(
    api: TestClient, setup: Dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    resp = _run_crashing(api, setup, monkeypatch)
    assert resp.status_code >= 400, resp.text
    listing = api.get("/api/research/results/", headers=setup["headers"])
    assert listing.status_code == 200, listing.text
    body = listing.json()
    rows = body["results"] if isinstance(body, dict) and "results" in body else body
    mine = [r for r in rows if r.get("toolName") == "business_report"]
    assert mine, body
    assert all(r["status"] == "failed" for r in mine)
    assert not any(r["status"] == "completed" for r in mine)
