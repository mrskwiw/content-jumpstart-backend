"""A crashing research tool: friendly error, refund, and a 'failed' (never 'completed') row (#325)."""

from typing import Any, Dict

import pytest
from fastapi.testclient import TestClient

from backend.main import app
from backend.models import Client, Project, User
from backend.utils.auth import get_password_hash
from tests.helpers.auth_tokens import access_token_from_login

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
    headers = {"Authorization": f"Bearer {access_token_from_login(resp)}"}
    return {"user": user, "client": client_obj, "project": project, "headers": headers}


def _run_crashing(
    api: TestClient,
    setup: Dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    message: str = LEAK,
    params: Dict[str, Any] | None = None,
):
    from backend.services.research_service import RESEARCH_TOOL_MAP

    monkeypatch.setattr(
        "backend.utils.web_search_validator.is_web_search_configured",
        lambda db: (True, "brave"),
    )

    def boom(self: Any, inputs: Dict[str, Any]) -> Any:
        raise TypeError(message)

    monkeypatch.setattr(RESEARCH_TOOL_MAP["business_report"], "run_analysis", boom)
    return api.post(
        "/api/research/run",
        headers=setup["headers"],
        json={
            "project_id": setup["project"].id,
            "client_id": setup["client"].id,
            "tool": "business_report",
            "params": params if params is not None else {"location": "Seattle, WA"},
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
    # Fix round 1: the persisted/serialized error text must not leak the exception either.
    assert LEAK not in listing.text
    assert all(r["errorMessage"] for r in mine)


def _insert_failed_row(db_session: Any, setup: Dict[str, Any], row_id: str, message: str) -> None:
    from datetime import datetime

    from backend.models import ResearchResult

    db_session.add(
        ResearchResult(
            id=row_id,
            user_id=setup["user"].id,
            client_id=setup["client"].id,
            project_id=setup["project"].id,
            tool_name="voice_analysis",
            status="failed",
            error_message=message,
            created_at=datetime.utcnow(),
        )
    )
    db_session.commit()


def test_legacy_raw_error_text_is_sanitized_in_listing(
    api: TestClient, setup: Dict[str, Any], db_session: Any
) -> None:
    """Existing rows that stored str(e) must not leak through GET /results/."""
    _insert_failed_row(db_session, setup, "res-legacy-raw", f"TypeError: {LEAK}")
    _insert_failed_row(db_session, setup, "res-friendly", "This run failed. Please try again.")
    listing = api.get("/api/research/results/", headers=setup["headers"])
    assert listing.status_code == 200, listing.text
    assert LEAK not in listing.text
    by_id = {r["id"]: r for r in listing.json()["results"]}
    assert by_id["res-legacy-raw"]["errorMessage"] == "This run failed. Please try again."
    assert by_id["res-friendly"]["errorMessage"] == "This run failed. Please try again."


def test_keyword_in_exception_text_is_not_passed_through(
    api: TestClient, setup: Dict[str, Any], db_session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = "f() missing 1 required positional argument: 'x'"
    resp = _run_crashing(api, setup, monkeypatch, message=raw)
    assert resp.status_code == 500, resp.text
    assert "missing 1 required" not in resp.text
    assert "refunded" in resp.json()["detail"]
    db_session.refresh(setup["user"])
    assert setup["user"].credit_balance == 1000


def test_validation_message_still_passes_through(
    api: TestClient, setup: Dict[str, Any], db_session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A service-authored (blocked) validation message stays visible as a 400 and is refunded."""
    resp = _run_crashing(api, setup, monkeypatch, params={"location": "n/a"})
    assert resp.status_code == 400, resp.text
    assert "requires a specific location" in resp.json()["detail"]
    db_session.refresh(setup["user"])
    assert setup["user"].credit_balance == 1000


def test_value_error_after_deduction_is_refunded_and_friendly(
    api: TestClient, setup: Dict[str, Any], db_session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = "Project secret-internal-id not found"

    async def boom(*args: Any, **kwargs: Any) -> Any:
        raise ValueError(raw)

    monkeypatch.setattr("backend.routers.research.research_service.execute_research_tool", boom)
    resp = _run_crashing(api, setup, monkeypatch)
    assert resp.status_code >= 400, resp.text
    assert "secret-internal-id" not in resp.text
    assert "refunded" in resp.json()["detail"]
    db_session.refresh(setup["user"])
    assert setup["user"].credit_balance == 1000


def test_failure_detail_does_not_claim_refund_when_refund_raises(
    api: TestClient, setup: Dict[str, Any], db_session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_refund(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("db down")

    monkeypatch.setattr("backend.routers.research.credit_service.refund_credits", no_refund)
    resp = _run_crashing(api, setup, monkeypatch)
    assert resp.status_code == 500, resp.text
    detail = resp.json()["detail"]
    assert "were refunded" not in detail
    assert "contact support" in detail.lower()
    assert "db down" not in detail


def test_sanitizer_crash_returns_fixed_message_without_exception_text(
    api: TestClient, setup: Dict[str, Any], monkeypatch: pytest.MonkeyPatch, db_session
):
    """Final review M1: the sanitizer's 500 never echoes exception text, and charges nothing."""
    from backend.routers import research as research_router

    monkeypatch.setattr(
        "backend.utils.web_search_validator.is_web_search_configured",
        lambda db: (True, "brave"),
    )

    def boom(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("SECRET-INTERNAL sanitizer blew up at /srv/app")

    monkeypatch.setattr(research_router, "sanitize_research_params", boom)
    before = db_session.get(User, setup["user"].id).credit_balance
    r = api.post(
        "/api/research/run",
        headers=setup["headers"],
        json={
            "project_id": setup["project"].id,
            "client_id": setup["client"].id,
            "tool": "business_report",
            "params": {"location": "Seattle, WA"},
        },
    )
    assert r.status_code == 500, r.text
    assert "SECRET-INTERNAL" not in r.text
    assert r.json()["detail"] == "Couldn't validate the research inputs. Please try again."
    db_session.expire_all()
    assert db_session.get(User, setup["user"].id).credit_balance == before
