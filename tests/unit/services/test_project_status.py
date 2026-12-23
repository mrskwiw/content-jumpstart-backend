"""Unit tests for the project status ordering rule (BUGS #302)."""

import pytest

from backend.models.project import Project
from backend.services.project_status import advance_project_status, status_after_generation


def _project(db_session, sample_client, sample_user, status):
    project = Project(
        id=f"proj-302-{status}",
        name="P",
        client_id=sample_client.id,
        user_id=sample_user.id,
        status=status,
    )
    db_session.add(project)
    db_session.commit()
    return project.id


def _status(db_session, project_id):
    db_session.expire_all()
    return db_session.get(Project, project_id).status


@pytest.mark.parametrize("start", ["draft", "ready", "qa", "error"])
def test_export_advances_earlier_statuses(db_session, sample_client, sample_user, start):
    pid = _project(db_session, sample_client, sample_user, start)
    assert advance_project_status(db_session, pid, "exported") is True
    assert _status(db_session, pid) == "exported"


@pytest.mark.parametrize("start", ["draft", "qa", "exported"])
def test_delivery_advances_to_delivered(db_session, sample_client, sample_user, start):
    pid = _project(db_session, sample_client, sample_user, start)
    assert advance_project_status(db_session, pid, "delivered") is True
    assert _status(db_session, pid) == "delivered"


def test_re_export_never_regresses_a_delivered_project(db_session, sample_client, sample_user):
    pid = _project(db_session, sample_client, sample_user, "delivered")
    assert advance_project_status(db_session, pid, "exported") is False
    assert _status(db_session, pid) == "delivered"


def test_repeated_export_is_a_no_op(db_session, sample_client, sample_user):
    pid = _project(db_session, sample_client, sample_user, "exported")
    assert advance_project_status(db_session, pid, "exported") is False
    assert _status(db_session, pid) == "exported"


def test_a_generating_project_is_left_to_its_run(db_session, sample_client, sample_user):
    pid = _project(db_session, sample_client, sample_user, "generating")
    assert advance_project_status(db_session, pid, "exported") is False
    assert _status(db_session, pid) == "generating"


def test_unknown_project_is_a_no_op(db_session):
    assert advance_project_status(db_session, "missing", "exported") is False


@pytest.mark.parametrize(
    "prior,expected",
    [
        (None, "qa"),
        ("draft", "qa"),
        ("ready", "qa"),
        ("qa", "qa"),
        ("error", "qa"),
        ("exported", "exported"),
        ("delivered", "delivered"),
    ],
)
def test_generation_keeps_exported_and_delivered(prior, expected):
    assert status_after_generation(prior) == expected
