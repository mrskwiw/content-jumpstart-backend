"""Client-brief research that finds nothing is failed and refunded (issue-020)."""

from typing import Any, Dict
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from backend.main import app
from backend.models import Client, Project, User
from backend.utils.auth import create_access_token, get_password_hash


@pytest.fixture
def api(db_session) -> TestClient:
    return TestClient(app)


@pytest.fixture
def setup(db_session) -> Dict[str, Any]:
    user = User(
        id="user-honest",
        email="honest@example.com",
        hashed_password=get_password_hash("testpass123"),  # pragma: allowlist secret
        full_name="Honest",
        is_active=True,
        is_superuser=False,
        credit_balance=2000,
    )
    db_session.add(user)
    db_session.commit()
    client_obj = Client(
        id="client-honest",
        user_id=user.id,
        name="Honest Client",
        email="hc@example.com",
        location="Austin, TX",
        business_description="A comprehensive business description that is at least 70 characters long for validation, honestly.",
        ideal_customer="Target audience description sufficient for validation purposes here.",
        main_problem_solved="Solving business problems with comprehensive solutions.",
        keywords=["Existing Kw", "Shared Term"],
    )
    db_session.add(client_obj)
    db_session.commit()
    project = Project(
        id="project-honest",
        user_id=user.id,
        client_id=client_obj.id,
        name="Honest Project",
        status="draft",
    )
    db_session.add(project)
    db_session.commit()
    headers = {"Authorization": f"Bearer {create_access_token(data={'sub': user.id})}"}
    return {"user": user, "client": client_obj, "project": project, "headers": headers}


def _empty_result():
    from src.agents.client_research_agent import ClientResearchResult
    from src.models.client_brief import ClientBrief, DataUsagePreference

    brief = ClientBrief(
        company_name="QA Research Client",
        business_description="No description provided",
        ideal_customer="Not specified",
        main_problem_solved="Not specified",
        location="Austin, TX",
        data_usage=DataUsagePreference.MODERATE,
    )
    return ClientResearchResult(
        brief=brief,
        confidence={},
        sources=["https://example.com/qa-jobs"],
        duration_seconds=1.0,
        stub_mode=False,
        warning=None,
    )


def test_client_brief_research_all_not_found_is_refunded(
    api: TestClient, setup: Dict[str, Any], db_session
) -> None:
    before = setup["user"].credit_balance
    with patch("backend.routers.client_research.ClientResearchAgent") as agent:
        agent.return_value.run = AsyncMock(return_value=_empty_result())
        resp = api.post(
            "/api/client-research/brief",
            json={"name": "QA Research Client", "location": "Austin, TX"},
            headers=setup["headers"],
        )
    assert resp.status_code >= 400, resp.text
    detail = resp.json()["detail"]
    assert "No business details were found" in detail
    assert "refunded" in detail
    assert "Traceback" not in detail and "Exception" not in detail
    db_session.expire_all()
    assert db_session.get(User, setup["user"].id).credit_balance == before


def test_client_apply_research_all_not_found_is_refunded(
    api: TestClient, setup: Dict[str, Any], db_session
) -> None:
    before = setup["user"].credit_balance
    with patch("backend.routers.client_research.ClientResearchAgent") as agent:
        agent.return_value.run = AsyncMock(return_value=_empty_result())
        resp = api.post(
            f"/api/client-research/clients/{setup['client'].id}/apply",
            headers=setup["headers"],
        )
    assert resp.status_code >= 400, resp.text
    assert "refunded" in resp.json()["detail"]
    db_session.expire_all()
    assert db_session.get(User, setup["user"].id).credit_balance == before


def test_client_brief_research_with_findings_is_still_charged(
    api: TestClient, setup: Dict[str, Any], db_session
) -> None:
    result = _empty_result()
    result.brief.industry = "Marketing"
    before = setup["user"].credit_balance
    with patch("backend.routers.client_research.ClientResearchAgent") as agent:
        agent.return_value.run = AsyncMock(return_value=result)
        resp = api.post(
            "/api/client-research/brief",
            json={"name": "QA Research Client", "location": "Austin, TX"},
            headers=setup["headers"],
        )
    assert resp.status_code == 200, resp.text
    db_session.expire_all()
    assert db_session.get(User, setup["user"].id).credit_balance == before - 200


def test_client_research_agent_crash_hides_exception_text(
    api: TestClient, setup: Dict[str, Any]
) -> None:
    with patch("backend.routers.client_research.ClientResearchAgent") as agent:
        agent.return_value.run = AsyncMock(side_effect=RuntimeError("boom secret detail"))
        resp = api.post(
            "/api/client-research/brief",
            json={"name": "QA Research Client", "location": "Austin, TX"},
            headers=setup["headers"],
        )
    assert resp.status_code == 500
    assert "boom" not in resp.json()["detail"]
    assert "refunded" in resp.json()["detail"]
