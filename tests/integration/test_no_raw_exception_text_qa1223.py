"""QA-1223 (#342): user-visible error responses never carry a Python exception string.

Each test makes the underlying call raise an exception whose text looks like an internal
detail and asserts the response body contains a fixed, friendly message instead.
"""

import uuid
from unittest.mock import AsyncMock, patch

import pytest

from backend.models import Deliverable, MediaAsset, MediaJob, Post
from backend.services.media.storage import StorageError

LEAK = "SECRET-INTERNAL /srv/app/data/outputs/key-7f3a Traceback"


@pytest.fixture
def user_credits(db_session, test_user):
    test_user.credit_balance = 5000
    db_session.commit()


def _assert_clean(response, status_code: int) -> str:
    assert response.status_code == status_code, response.text
    assert LEAK not in response.text
    assert "SECRET-INTERNAL" not in response.text
    detail = response.json()["detail"]
    assert isinstance(detail, str) and detail
    return detail


def test_research_report_failure_is_a_fixed_message(client, test_user_headers, test_client):
    with patch(
        "backend.routers.deliverables.generate_export_file",
        new_callable=AsyncMock,
        side_effect=RuntimeError(LEAK),
    ):
        r = client.post(
            f"/api/deliverables/from-research?client_id={test_client.id}&tools=voice_analysis&format=md",
            headers=test_user_headers,
        )
    detail = _assert_clean(r, 500)
    assert "research report" in detail.lower()


def test_generator_export_failure_is_a_fixed_message(
    client, test_user_headers, test_project, test_client, db_session
):
    db_session.add(
        Post(
            id="post-exp-1",
            project_id=test_project.id,
            run_id="run-exp-1",
            content="Some post",
            template_id=1,
            target_platform="linkedin",
            status="approved",
        )
    )
    db_session.commit()
    with patch(
        "backend.services.export_service.generate_export_file",
        new_callable=AsyncMock,
        side_effect=RuntimeError(LEAK),
    ):
        r = client.post(
            "/api/generator/export",
            headers=test_user_headers,
            json={"project_id": test_project.id, "format": "txt"},
        )
    detail = _assert_clean(r, 500)
    assert "export" in detail.lower()


def test_generator_regenerate_failure_is_a_fixed_message(
    client, test_user_headers, test_project, db_session, user_credits
):
    db_session.add(
        Post(
            id="post-rg-1",
            project_id=test_project.id,
            run_id="run-rg-1",
            content="Original",
            template_id=1,
            target_platform="linkedin",
            status="flagged",
        )
    )
    db_session.commit()
    with patch(
        "backend.routers.generator.generator_service.regenerate_posts",
        new_callable=AsyncMock,
        side_effect=RuntimeError(LEAK),
    ):
        r = client.post(
            "/api/generator/regenerate",
            headers=test_user_headers,
            json={"project_id": test_project.id, "post_ids": ["post-rg-1"]},
        )
    detail = _assert_clean(r, 500)
    assert "regenerat" in detail.lower()


def _media_asset(db_session, user_id: str) -> MediaAsset:
    db_session.add(
        MediaJob(
            id="mj-leak",
            user_id=user_id,
            kind="tts",
            provider="stub",
            status="done",
            pipeline_run_id="r",
        )
    )
    asset = MediaAsset(
        id="ma-leak", user_id=user_id, job_id="mj-leak", kind="final", url="media/u/mj/ma.mp4"
    )
    db_session.add(asset)
    db_session.commit()
    return asset


@pytest.mark.parametrize(
    "path", ["/api/media/assets/ma-leak/download", "/api/media/assets/ma-leak/url"]
)
def test_media_asset_download_failure_is_a_fixed_message(
    client, test_user_headers, test_user, db_session, path
):
    _media_asset(db_session, test_user.id)
    with patch("backend.routers.media._servable_url", side_effect=StorageError(LEAK)):
        r = client.get(path, headers=test_user_headers, follow_redirects=False)
    _assert_clean(r, 502)


def test_media_deliverable_download_failure_is_a_fixed_message(
    client, test_user_headers, test_project, test_client, db_session
):
    d = Deliverable(
        id=f"del-{uuid.uuid4().hex[:12]}",
        project_id=test_project.id,
        client_id=test_client.id,
        path="media/u/j/asset.png",
        format="image",
        status="ready",
    )
    db_session.add(d)
    db_session.commit()
    with patch("backend.services.media.storage.signed_url_for", side_effect=StorageError(LEAK)):
        r = client.get(
            f"/api/deliverables/{d.id}/download", headers=test_user_headers, follow_redirects=False
        )
    _assert_clean(r, 502)
