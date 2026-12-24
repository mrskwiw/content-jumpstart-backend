"""
BUGS #336 — downloading a deliverable must serve the stored file and never rewrite it.

QA (2026-12-23) found that ``GET /api/deliverables/{id}/download`` regenerated the
document whenever the stored file was missing (e.g. after a Render redeploy wiped
the ephemeral disk) and wrote the new document over the delivered record's path.
The client's delivered file silently changed and its "last modified" moved to the
moment of the download.

Ruling: missing stored file → 404 ``This file is no longer available``. A download
never regenerates; regeneration is a separate, explicit action that creates a NEW
deliverable record (``POST /api/generator/export``).

Storage is redirected into ``tmp_path`` by changing the working directory, because
the router resolves ``data/outputs`` relative to the process CWD.
"""

import os
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from backend.models import Deliverable, Post, Run

MISSING_FILE_DETAIL = "This file is no longer available"


@pytest.fixture
def outputs_dir(tmp_path, monkeypatch) -> Path:
    """Point the CWD-relative ``data/outputs`` storage root at ``tmp_path``."""
    monkeypatch.chdir(tmp_path)
    base = tmp_path / "data" / "outputs"
    base.mkdir(parents=True)
    return base


def _make_deliverable(
    db_session, project_id: str, client_id: str, *, path: str, size: int, run_id=None
) -> Deliverable:
    """Insert a delivered deliverable row and return it refreshed."""
    deliverable = Deliverable(
        id=f"del-{uuid.uuid4().hex[:12]}",
        project_id=project_id,
        client_id=client_id,
        run_id=run_id,
        path=path,
        format="docx",
        status="delivered",
        delivered_at=datetime.utcnow() - timedelta(days=30),
        file_size_bytes=size,
    )
    db_session.add(deliverable)
    db_session.commit()
    db_session.refresh(deliverable)
    return deliverable


def _make_run_with_post(db_session, project_id: str) -> Run:
    """A succeeded run with one real post, so the old regeneration path had material."""
    run = Run(id=f"run-{uuid.uuid4().hex[:8]}", project_id=project_id, status="succeeded")
    db_session.add(run)
    db_session.flush()
    db_session.add(
        Post(
            id=f"post-{uuid.uuid4().hex[:8]}",
            project_id=project_id,
            run_id=run.id,
            content="A post that would be re-rendered by a regeneration.",
            template_id=1,
            template_name="Problem Recognition",
            word_count=9,
            status="approved",
        )
    )
    db_session.commit()
    return run


def test_download_returns_stored_bytes_unchanged(
    client, db_session, test_user_headers, test_project, test_client, outputs_dir
):
    """Two downloads return exactly the stored bytes; file, DB size and timestamps stay put."""
    stored = b"PK\x03\x04 delivered-on-oct-30 \x00\x01\x02 original bytes"
    rel_path = "QuizSquirrel/QuizSquirrel_20261030_deliverable.docx"
    file_path = outputs_dir / rel_path
    file_path.parent.mkdir(parents=True)
    file_path.write_bytes(stored)
    old = time.time() - 86400 * 30
    os.utime(file_path, (old, old))
    mtime_before = file_path.stat().st_mtime

    run = _make_run_with_post(db_session, test_project.id)
    deliverable = _make_deliverable(
        db_session,
        test_project.id,
        test_client.id,
        path=rel_path,
        size=len(stored),
        run_id=run.id,
    )
    created_before = deliverable.created_at
    delivered_before = deliverable.delivered_at

    with patch(
        "backend.routers.deliverables.generate_export_file", new_callable=AsyncMock
    ) as regen:
        for _ in range(2):
            response = client.get(
                f"/api/deliverables/{deliverable.id}/download", headers=test_user_headers
            )
            assert response.status_code == 200, response.text
            assert response.content == stored
            assert "attachment" in response.headers.get("content-disposition", "")
        regen.assert_not_called()

    assert file_path.read_bytes() == stored
    assert file_path.stat().st_mtime == mtime_before

    db_session.expire_all()
    fresh = db_session.get(Deliverable, deliverable.id)
    assert fresh.file_size_bytes == len(stored)
    assert fresh.path == rel_path
    assert fresh.status == "delivered"
    assert fresh.created_at == created_before
    assert fresh.delivered_at == delivered_before


def test_download_of_missing_file_is_404_not_regenerated(
    client, db_session, test_user_headers, test_project, test_client, outputs_dir
):
    """A gone stored file is a 404 with plain copy — never a regenerated file at that path."""
    rel_path = "Stumptown/Stumptown_20260919_deliverable.docx"
    run = _make_run_with_post(db_session, test_project.id)
    deliverable = _make_deliverable(
        db_session, test_project.id, test_client.id, path=rel_path, size=62_000, run_id=run.id
    )
    created_before = deliverable.created_at

    with patch(
        "backend.routers.deliverables.generate_export_file", new_callable=AsyncMock
    ) as regen:
        response = client.get(
            f"/api/deliverables/{deliverable.id}/download", headers=test_user_headers
        )
        regen.assert_not_called()

    assert response.status_code == 404
    assert response.json()["detail"] == MISSING_FILE_DETAIL
    assert not (outputs_dir / rel_path).exists()

    db_session.expire_all()
    fresh = db_session.get(Deliverable, deliverable.id)
    assert fresh.file_size_bytes == 62_000
    assert fresh.created_at == created_before
    assert fresh.path == rel_path


def test_download_of_missing_research_report_is_404_not_regenerated(
    client, db_session, test_user_headers, test_project, test_client, outputs_dir
):
    """Research-only deliverables (no run_id) took a separate regeneration branch — same rule."""
    rel_path = "Acme/Acme_research_report_20261001_120000.md"
    deliverable = _make_deliverable(
        db_session, test_project.id, test_client.id, path=rel_path, size=4096
    )

    with patch(
        "backend.routers.deliverables.generate_export_file", new_callable=AsyncMock
    ) as regen:
        response = client.get(
            f"/api/deliverables/{deliverable.id}/download", headers=test_user_headers
        )
        regen.assert_not_called()

    assert response.status_code == 404
    assert response.json()["detail"] == MISSING_FILE_DETAIL
    assert not (outputs_dir / rel_path).exists()
