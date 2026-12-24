"""Research honesty: SEO keywords written back to the client (issue-019); all-"Not found"
client-brief research is failed and refunded (issue-020)."""

from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient

from backend.main import app
from backend.models import Client, Project, User
from backend.services.research_service import RESEARCH_TOOL_MAP
from backend.utils.auth import create_access_token, get_password_hash
from src.models.seo_models import (
    Keyword,
    KeywordDifficulty,
    KeywordStrategy,
    SearchIntent,
)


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


def _kw(text: str) -> Keyword:
    return Keyword(
        keyword=text,
        search_intent=SearchIntent.COMMERCIAL,
        difficulty=KeywordDifficulty.MEDIUM,
        monthly_volume_estimate="100-1K",
        relevance_score=8.0,
    )


def _strategy(primary: List[str], secondary: List[str]) -> KeywordStrategy:
    return KeywordStrategy(
        business_name="Honest Client",
        industry="Marketing",
        target_audience="Owners",
        primary_keywords=[_kw(k) for k in primary],
        secondary_keywords=[_kw(k) for k in secondary],
        strategy_summary="Summary.",
    )


def test_seo_keywords_written_to_client(
    api: TestClient, setup: Dict[str, Any], db_session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "backend.utils.web_search_validator.is_web_search_configured",
        lambda db, user_id: (True, "brave"),
    )
    primary = [f"primary {i}" for i in range(6)] + ["shared term"]  # dup of existing, any case
    secondary = [f"secondary {i}" for i in range(8)]
    strategy = _strategy(primary, secondary)
    monkeypatch.setattr(
        RESEARCH_TOOL_MAP["seo_keyword_research"],
        "run_analysis",
        lambda self, inputs: strategy,
    )
    resp = api.post(
        "/api/research/run",
        headers=setup["headers"],
        json={
            "project_id": setup["project"].id,
            "client_id": setup["client"].id,
            "tool": "seo_keyword_research",
            "params": {},
        },
    )
    assert resp.status_code == 200, resp.text
    db_session.expire_all()
    kws = db_session.get(Client, setup["client"].id).keywords
    # existing first, then the top 10 found (primary before secondary), case-insensitive dedupe
    assert kws[:2] == ["Existing Kw", "Shared Term"]
    lowered = [k.lower() for k in kws]
    assert len(lowered) == len(set(lowered))
    top10 = (primary + secondary)[:10]
    for k in top10:
        assert k.lower() in lowered
    assert "secondary 3" not in lowered  # 11th found keyword is not written
    assert len(kws) == 2 + 9  # 10 found, 1 duplicate of an existing keyword
