"""QA-1223 (#342, fix round 1): run errors and remaining 5xx responses never carry exception text."""

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel, ValidationError

from backend.main import app
from backend.models import User
from backend.schemas.run import RUN_OUTCOME_PENDING_MESSAGE, RunResponse
from backend.utils.auth import create_access_token, get_password_hash

LEAK = "SECRET-INTERNAL /srv/app/data/key-7f3a Traceback"


@pytest.fixture
def client(db_session):
    return TestClient(app)


def _run(error_message):
    return RunResponse(
        id="r1",
        project_id="p1",
        is_batch=False,
        started_at="2026-12-24T00:00:00Z",
        status="failed",
        error_message=error_message,
    ).model_dump(by_alias=True)


@pytest.mark.parametrize(
    "stored",
    [
        "KeyError: 'x'",
        "Traceback (most recent call last): boom",
        "failed calling https://api.example.com/v1?access_token=abc123",
    ],
)
def test_run_response_replaces_raw_error_text(stored):
    assert _run(stored)["errorMessage"] == "This run failed. Please try again."


def test_run_response_passes_curated_messages_and_none():
    assert _run("This run failed: the provider is busy.")["errorMessage"].startswith(
        "This run failed: the provider"
    )
    assert _run(RUN_OUTCOME_PENDING_MESSAGE)["errorMessage"] == RUN_OUTCOME_PENDING_MESSAGE
    assert _run(None)["errorMessage"] is None


def test_run_json_endpoint_hides_stored_exception(
    client, test_user_headers, test_project, db_session
):
    from backend.models import Run

    db_session.add(
        Run(id="run-leak", project_id=test_project.id, status="failed", error_message=LEAK)
    )
    db_session.commit()
    r = client.get("/api/runs/run-leak", headers=test_user_headers)
    assert r.status_code == 200, r.text
    assert "SECRET-INTERNAL" not in r.text
    assert r.json()["errorMessage"] == "This run failed. Please try again."


def test_brief_download_invalid_brief_hides_exception(client, test_user_headers):
    with patch(
        "src.agents.brief_parser.BriefParserAgent._convert_to_client_brief",
        side_effect=ValueError(LEAK),
    ):
        r = client.post(
            "/api/client-research/brief/download",
            headers=test_user_headers,
            json={"brief": {"company_name": "Acme"}, "format": "md"},
        )
    assert r.status_code == 422, r.text
    assert "SECRET-INTERNAL" not in r.text


def test_brief_download_pydantic_errors_list_fields_not_values(client, test_user_headers):
    class M(BaseModel):
        secret_field: int

    try:
        M(secret_field="SECRET-INTERNAL-VALUE")  # pragma: allowlist secret
    except ValidationError as ve:
        err = ve
    with patch(
        "src.agents.brief_parser.BriefParserAgent._convert_to_client_brief", side_effect=err
    ):
        r = client.post(
            "/api/client-research/brief/download",
            headers=test_user_headers,
            json={"brief": {"company_name": "Acme"}, "format": "md"},
        )
    assert r.status_code == 422, r.text
    assert "SECRET-INTERNAL-VALUE" not in r.text
    assert "pydantic" not in r.text.lower()
    assert "secret_field" in r.json()["detail"]


def test_brief_download_generation_failure_hides_exception(client, test_user_headers):
    with patch(
        "src.utils.brief_document_generator.generate_markdown", side_effect=RuntimeError(LEAK)
    ):
        r = client.post(
            "/api/client-research/brief/download",
            headers=test_user_headers,
            json={"brief": {"company_name": "Acme"}, "format": "md"},
        )
    # Either the brief is rejected (422) before generation or generation fails (500).
    assert r.status_code in (422, 500), r.text
    assert "SECRET-INTERNAL" not in r.text
    if r.status_code == 500:
        assert r.json()["detail"] == "Document generation failed. Please try again."


def test_privacy_files_storage_error_hides_exception(client, db_session):
    from backend.services import workspace_wipe
    from backend.services.media.storage import StorageError

    db_session.add(
        User(
            id="qa-priv-su",
            email="qa-priv-su@example.com",
            hashed_password=get_password_hash("Password123!"),  # pragma: allowlist secret
            full_name="su",
            is_active=True,
            is_superuser=True,
        )
    )
    db_session.commit()
    hdr = {"Authorization": f"Bearer {create_access_token(data={'sub': 'qa-priv-su'})}"}

    def boom(db):
        raise StorageError(LEAK)

    with patch.object(workspace_wipe, "build_files_archive", boom):
        r = client.get("/api/privacy/instance/files", headers=hdr)
    assert r.status_code == 502, r.text
    assert "SECRET-INTERNAL" not in r.text
    assert r.json()["detail"] == "Could not read the media files. Please try again."


def test_media_assemble_not_implemented_hides_text(client, test_user_headers):
    with patch(
        "backend.routers.media.orchestrator.assemble", side_effect=NotImplementedError(LEAK)
    ):
        r = client.post(
            "/api/media/assemble", json={"asset_ids": ["a1"]}, headers=test_user_headers
        )
    assert r.status_code == 501, r.text
    assert "SECRET-INTERNAL" not in r.text
    assert r.json()["detail"] == "This media type isn't supported yet."


_RAW = "psycopg2.OperationalError: SECRET-INTERNAL host=db.internal"


@pytest.mark.parametrize(
    "stored, expected",
    [
        (
            f"{_RAW} \u26a0\ufe0f REFUND FAILED: 30 credits are owed for this failed run; "
            "credit the user manually",
            "This run failed and we couldn't refund your credits automatically. "
            "Contact support and we'll fix it.",
        ),
        (
            f"{_RAW} \u26a0\ufe0f REFUND UNCERTAIN: a refund of 30 credits may be owed; check "
            "the ledger for this run before crediting the user",
            "This run failed. We couldn't confirm the refund yet \u2014 check your credit "
            "balance, or contact support.",
        ),
        (
            "Reconciled: no result after 60 minutes (the worker stopped). "
            "Refunded 30 credits for 30 undelivered post(s)",
            "This run failed. Credits for any posts that were not delivered were refunded.",
        ),
        (
            "Reconciled: no result after 60 minutes (the worker stopped). Already refunded",
            "This run failed. Credits for any posts that were not delivered were refunded.",
        ),
        (
            "Reconciled: no result after 60 minutes (the worker stopped). "
            "\u26a0\ufe0f REFUND NEEDS REVIEW: 30 credits were charged",
            "This run failed. We couldn't confirm the refund yet \u2014 check your credit "
            "balance, or contact support.",
        ),
        (
            "Reconciled: no result after 60 minutes (the worker stopped). "
            "No charge was recorded, so nothing was refunded",
            "This run stopped without a result. You were not charged.",
        ),
        (
            "Reconciled: settlement in progress (stalled)",
            "This run stopped without a result. Its credit refund is being confirmed.",
        ),
        (
            "Superseded: no result after 60 minutes; a new generation started",
            "This run was replaced by a newer run.",
        ),
        (_RAW, "This run failed. Please try again."),
    ],
)
def test_run_error_maps_refund_outcome_without_raw_text(stored, expected):
    out = _run(stored)["errorMessage"]
    assert out == expected
    assert "SECRET-INTERNAL" not in out and "psycopg2" not in out
    assert "credit the user manually" not in out
