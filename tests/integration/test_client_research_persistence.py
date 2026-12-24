"""A paid client-research result is saved as a research result for that client (QA-1223 #342)."""

from typing import Any, Dict
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from backend.main import app
from backend.models import Client, CreditTransaction, ResearchResult, User
from backend.utils.auth import create_access_token, get_password_hash


@pytest.fixture
def api(db_session) -> TestClient:
    return TestClient(app)


@pytest.fixture
def setup(db_session) -> Dict[str, Any]:
    user = User(
        id="user-persist",
        email="persist@example.com",
        hashed_password=get_password_hash("testpass123"),  # pragma: allowlist secret
        full_name="Persist",
        is_active=True,
        is_superuser=False,
        credit_balance=2000,
    )
    other = User(
        id="user-other-persist",
        email="other-persist@example.com",
        hashed_password=get_password_hash("testpass123"),  # pragma: allowlist secret
        full_name="Other",
        is_active=True,
        is_superuser=False,
        credit_balance=2000,
    )
    db_session.add_all([user, other])
    db_session.commit()
    client_obj = Client(
        id="client-persist",
        user_id=user.id,
        name="Blue Bottle Coffee",
        email="bb@example.com",
        location="Oakland, CA",
        business_description="A comprehensive business description that is at least 70 characters long for validation, honestly.",
        ideal_customer="Target audience description sufficient for validation purposes here.",
        main_problem_solved="Solving business problems with comprehensive solutions.",
    )
    db_session.add(client_obj)
    db_session.commit()
    headers = {"Authorization": f"Bearer {create_access_token(data={'sub': user.id})}"}
    other_headers = {"Authorization": f"Bearer {create_access_token(data={'sub': other.id})}"}
    return {"user": user, "client": client_obj, "headers": headers, "other_headers": other_headers}


def _found_result():
    from src.agents.client_research_agent import ClientResearchResult
    from src.models.client_brief import ClientBrief, DataUsagePreference

    brief = ClientBrief(
        company_name="Blue Bottle Coffee",
        business_description="Specialty coffee roaster in Oakland",
        industry="Coffee",
        ideal_customer="Coffee lovers",
        main_problem_solved="Fresh coffee",
        location="Oakland, CA",
        data_usage=DataUsagePreference.MODERATE,
    )
    return ClientResearchResult(
        brief=brief,
        confidence={"industry": 0.9},
        sources=["https://example.com/bb"],
        duration_seconds=2.0,
        stub_mode=False,
        warning=None,
    )


def _rows(db_session, client_id: str):
    db_session.expire_all()
    return (
        db_session.query(ResearchResult)
        .filter(
            ResearchResult.client_id == client_id, ResearchResult.tool_name == "client_research"
        )
        .all()
    )


def test_apply_saves_a_research_result_listed_in_research_results(
    api: TestClient, setup: Dict[str, Any], db_session
) -> None:
    with patch("backend.routers.client_research.ClientResearchAgent") as agent:
        agent.return_value.run = AsyncMock(return_value=_found_result())
        resp = api.post(
            f"/api/client-research/clients/{setup['client'].id}/apply", headers=setup["headers"]
        )
    assert resp.status_code == 200, resp.text
    rows = _rows(db_session, setup["client"].id)
    assert len(rows) == 1
    assert rows[0].status == "completed"
    assert rows[0].user_id == setup["user"].id
    assert rows[0].data["brief"]["industry"] == "Coffee"
    # one charge in the ledger, not two
    charges = (
        db_session.query(CreditTransaction)
        .filter(CreditTransaction.reference_type == "client_research")
        .count()
    )
    assert charges == 1
    listed = api.get("/api/research/results/", headers=setup["headers"])
    assert listed.status_code == 200, listed.text
    assert [r["toolName"] for r in listed.json()["results"]] == ["client_research"]


def test_brief_with_client_id_saves_and_without_does_not(
    api: TestClient, setup: Dict[str, Any], db_session
) -> None:
    with patch("backend.routers.client_research.ClientResearchAgent") as agent:
        agent.return_value.run = AsyncMock(return_value=_found_result())
        plain = api.post(
            "/api/client-research/brief",
            json={"name": "Blue Bottle Coffee", "location": "Oakland, CA"},
            headers=setup["headers"],
        )
        assert plain.status_code == 200, plain.text
        assert _rows(db_session, setup["client"].id) == []
        saved = api.post(
            "/api/client-research/brief",
            json={
                "name": "Blue Bottle Coffee",
                "location": "Oakland, CA",
                "client_id": setup["client"].id,
            },
            headers=setup["headers"],
        )
    assert saved.status_code == 200, saved.text
    assert len(_rows(db_session, setup["client"].id)) == 1


def test_brief_with_someone_elses_client_id_is_refused_before_charging(
    api: TestClient, setup: Dict[str, Any], db_session
) -> None:
    before = db_session.get(User, "user-other-persist").credit_balance
    with patch("backend.routers.client_research.ClientResearchAgent") as agent:
        agent.return_value.run = AsyncMock(return_value=_found_result())
        resp = api.post(
            "/api/client-research/brief",
            json={"name": "x", "location": "y", "client_id": setup["client"].id},
            headers=setup["other_headers"],
        )
    assert resp.status_code in (403, 404), resp.text
    db_session.expire_all()
    assert db_session.get(User, "user-other-persist").credit_balance == before
    assert _rows(db_session, setup["client"].id) == []


def test_attach_saves_the_brief_once_for_a_client_created_after_research(
    api: TestClient, setup: Dict[str, Any], db_session
) -> None:
    body = {
        "brief": {"company_name": "Blue Bottle Coffee", "industry": "Coffee"},
        "confidence": {"industry": 0.9},
        "sources": ["https://example.com/bb"],
        "duration_seconds": 2.0,
    }
    url = f"/api/client-research/clients/{setup['client'].id}/result"
    first = api.post(url, json=body, headers=setup["headers"])
    second = api.post(url, json=body, headers=setup["headers"])
    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert len(_rows(db_session, setup["client"].id)) == 1
    assert first.json()["id"] == second.json()["id"]
    assert api.post(url, json=body, headers=setup["other_headers"]).status_code in (403, 404)


TOO_LARGE = "This research result is too large to save."


def _attach_url(setup: Dict[str, Any]) -> str:
    return f"/api/client-research/clients/{setup['client'].id}/result"


def test_attach_rejects_an_oversized_brief_field(
    api: TestClient, setup: Dict[str, Any], db_session
) -> None:
    """Final review M2: the brief is size-capped; nothing is saved."""
    body = {"brief": {"company_name": "Acme", "notes": "x" * 150_000}}
    r = api.post(_attach_url(setup), json=body, headers=setup["headers"])
    assert r.status_code == 413, r.text
    assert r.json()["detail"] == TOO_LARGE
    assert _rows(db_session, setup["client"].id) == []


def test_attach_rejects_too_many_sources(
    api: TestClient, setup: Dict[str, Any], db_session
) -> None:
    body = {
        "brief": {"company_name": "Acme"},
        "sources": [f"https://example.com/{i}" for i in range(500)],
    }
    r = api.post(_attach_url(setup), json=body, headers=setup["headers"])
    assert r.status_code == 413, r.text
    assert r.json()["detail"] == TOO_LARGE
    assert _rows(db_session, setup["client"].id) == []


def test_attach_rejects_an_oversized_body_before_parsing(
    api: TestClient, setup: Dict[str, Any], db_session
) -> None:
    body = {"brief": {"company_name": "Acme", "notes": "x" * 400_000}}
    r = api.post(_attach_url(setup), json=body, headers=setup["headers"])
    assert r.status_code == 413, r.text
    assert "x" * 50 not in r.text
    assert _rows(db_session, setup["client"].id) == []


def test_attach_size_check_still_requires_ownership(
    api: TestClient, setup: Dict[str, Any], db_session
) -> None:
    body = {"brief": {"company_name": "Acme", "notes": "x" * 150_000}}
    r = api.post(_attach_url(setup), json=body, headers=setup["other_headers"])
    assert r.status_code in (403, 404), r.text
