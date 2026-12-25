"""An empty Determine Competitors result is a failed, refunded run (#324, issue-002, issue-044)."""

from datetime import datetime
from typing import Any, Dict

import pytest
from fastapi.testclient import TestClient

from backend.main import app
from backend.models import Client, Project, ResearchResult, User
from backend.services.research_service import RESEARCH_TOOL_MAP, research_service
from backend.utils.auth import get_password_hash
from src.models.determine_competitors_models import DetermineCompetitorsReport
from tests.helpers.auth_tokens import access_token_from_login

EMPTY_DETAIL = (
    "No competitors were found for this business. Your credits were refunded. "
    "Add an industry or competitors to the client and try again."
)


@pytest.fixture
def api(db_session) -> TestClient:
    return TestClient(app)


@pytest.fixture
def setup(db_session, api) -> Dict[str, Any]:
    user = User(
        id="user-emptycomp",
        email="emptycomp@example.com",
        hashed_password=get_password_hash("testpass123"),  # pragma: allowlist secret
        full_name="Empty Comp",
        is_active=True,
        is_superuser=False,
        credit_balance=1000,
    )
    db_session.add(user)
    db_session.commit()
    client_obj = Client(
        id="client-emptycomp",
        user_id=user.id,
        name="Empty Comp Client",
        email="ec_client@example.com",
        business_description="A comprehensive business description that is at least 70 characters long for validation, honestly.",
        ideal_customer="Target audience description sufficient for validation purposes here.",
        main_problem_solved="Solving business problems with comprehensive solutions.",
        competitors=["Existing Rival"],
    )
    db_session.add(client_obj)
    db_session.commit()
    project = Project(
        id="project-emptycomp",
        user_id=user.id,
        client_id=client_obj.id,
        name="Empty Comp Project",
        status="draft",
    )
    db_session.add(project)
    db_session.commit()
    resp = api.post(
        "/api/auth/login",
        json={
            "email": "emptycomp@example.com",
            "password": "testpass123",  # pragma: allowlist secret
        },
    )
    headers = {"Authorization": f"Bearer {access_token_from_login(resp)}"}
    return {"user": user, "client": client_obj, "project": project, "headers": headers}


def _run_empty(api: TestClient, setup: Dict[str, Any], monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "backend.utils.web_search_validator.is_web_search_configured",
        lambda db: (True, "brave"),
    )

    def empty(self: Any, inputs: Dict[str, Any]) -> DetermineCompetitorsReport:
        return DetermineCompetitorsReport(
            business_name="Empty Comp Client",
            industry="Not specified",
            analysis_date="2026-12-23",
            primary_competitors=[],
            emerging_competitors=[],
            competitive_landscape_summary="Nothing found.",
            market_gaps=[],
            recommended_positioning="n/a",
        )

    monkeypatch.setattr(RESEARCH_TOOL_MAP["determine_competitors"], "run_analysis", empty)
    return api.post(
        "/api/research/run",
        headers=setup["headers"],
        json={
            "project_id": setup["project"].id,
            "client_id": setup["client"].id,
            "tool": "determine_competitors",
            "params": {},
        },
    )


def test_empty_competitors_is_refunded_and_failed(
    api: TestClient, setup: Dict[str, Any], db_session, monkeypatch: pytest.MonkeyPatch
) -> None:
    resp = _run_empty(api, setup, monkeypatch)
    assert resp.status_code >= 400, resp.text
    assert resp.json()["detail"] == EMPTY_DETAIL

    db_session.expire_all()
    assert db_session.get(User, setup["user"].id).credit_balance == 1000
    rows = (
        db_session.query(ResearchResult)
        .filter(ResearchResult.client_id == setup["client"].id)
        .all()
    )
    assert rows and all(r.status == "failed" for r in rows)
    # persisted text must survive public_error_message (starts with "This run failed")
    assert all((r.error_message or "").startswith("This run failed") for r in rows)
    assert "no competitors were found" in rows[0].error_message
    assert db_session.get(Client, setup["client"].id).competitors == ["Existing Rival"]

    listing = api.get("/api/research/results/", headers=setup["headers"])
    mine = [r for r in listing.json()["results"] if r["toolName"] == "determine_competitors"]
    assert mine and "no competitors were found" in mine[0]["errorMessage"]


def test_competitive_analysis_prereq_unsatisfied_after_failed_determine(
    api: TestClient, setup: Dict[str, Any], db_session, monkeypatch: pytest.MonkeyPatch
) -> None:
    resp = _run_empty(api, setup, monkeypatch)
    assert resp.status_code >= 400, resp.text
    can_run, missing_required, _ = research_service.check_client_prerequisites(
        db_session, setup["client"].id, "competitive_analysis"
    )
    assert can_run is False
    assert "determine_competitors" in missing_required


def test_completed_but_empty_determine_does_not_satisfy_prereq(
    setup: Dict[str, Any], db_session
) -> None:
    """Legacy rows: status=completed with no competitors must not satisfy competitive_analysis."""
    db_session.add(
        ResearchResult(
            id="res-legacy-empty",
            user_id=setup["user"].id,
            client_id=setup["client"].id,
            project_id=setup["project"].id,
            tool_name="determine_competitors",
            status="completed",
            data={"primary_competitors": [], "emerging_competitors": []},
            created_at=datetime.utcnow(),
        )
    )
    db_session.commit()
    can_run, missing, _ = research_service.check_client_prerequisites(
        db_session, setup["client"].id, "competitive_analysis"
    )
    assert can_run is False and "determine_competitors" in missing
    assert "determine_competitors" not in research_service._get_completed_tools(
        db_session, setup["project"].id
    )


def test_completed_determine_with_competitors_satisfies_prereq(
    setup: Dict[str, Any], db_session
) -> None:
    db_session.add(
        ResearchResult(
            id="res-good",
            user_id=setup["user"].id,
            client_id=setup["client"].id,
            project_id=setup["project"].id,
            tool_name="determine_competitors",
            status="completed",
            data={"primary_competitors": [{"name": "Rival Co"}], "emerging_competitors": []},
            created_at=datetime.utcnow(),
        )
    )
    db_session.commit()
    can_run, _, _ = research_service.check_client_prerequisites(
        db_session, setup["client"].id, "competitive_analysis"
    )
    assert can_run is True
