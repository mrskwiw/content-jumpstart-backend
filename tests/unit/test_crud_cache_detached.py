"""Regression tests for Bug #295: cached, detached ORM entities.

``crud.get_client`` / ``crud.get_project`` used to be wrapped in a 10-minute
in-process TTL cache that stored the ORM instance itself. A later request (with a
NEW session) got back an instance bound to an earlier, closed session, so:

- ``setattr`` + ``commit()`` on it wrote nothing (silent data loss with a 200),
- ``db.refresh()`` on it raised ``InvalidRequestError: ... not persistent``.

Each test warms the cache in one session, mutates in a second session, and reads
back in a third, mirroring three separate HTTP requests in production. Sessions
use ``expire_on_commit=False`` to match ``backend.database.SessionLocal``.
"""

from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import backend.models  # noqa: F401 -- registers all models before create_all
from backend.database import Base
from backend.models.client import Client
from backend.models.project import Project
from backend.models.user import User
from backend.schemas import ClientUpdate, ProjectUpdate
from backend.services import crud
from backend.utils.query_cache import clear_cache

USER_ID = "user-295"
CLIENT_ID = "client-295"
PROJECT_ID = "proj-295"


@pytest.fixture()
def session_factory() -> Iterator[sessionmaker]:
    """Engine shared by several independent sessions, seeded with one user/client/project."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)

    seed = factory()
    seed.add(User(id=USER_ID, email="u295@example.com", hashed_password="x", is_active=True))
    seed.add(
        Client(
            id=CLIENT_ID,
            user_id=USER_ID,
            name="Acme",
            email="old@example.com",
            business_description="old description",
        )
    )
    seed.add(
        Project(
            id=PROJECT_ID,
            user_id=USER_ID,
            client_id=CLIENT_ID,
            name="P",
            status="draft",
            num_posts=30,
        )
    )
    seed.commit()
    seed.close()

    clear_cache()  # the query cache is process-global; start and end clean
    yield factory
    clear_cache()
    Base.metadata.drop_all(engine)
    engine.dispose()


def _warm(factory: sessionmaker) -> None:
    """Simulate an earlier request that read both entities, then closed its session."""
    s: Session = factory()
    assert crud.get_client(s, CLIENT_ID) is not None
    assert crud.get_project(s, PROJECT_ID) is not None
    s.close()


def _fresh(factory: sessionmaker, model: type, pk: str) -> object:
    s: Session = factory()
    try:
        return s.get(model, pk)
    finally:
        s.close()


def test_getters_return_instances_bound_to_the_callers_session(session_factory):
    _warm(session_factory)
    s = session_factory()
    try:
        client = crud.get_client(s, CLIENT_ID)
        project = crud.get_project(s, PROJECT_ID)
        assert client in s, "get_client returned an instance from another session"
        assert project in s, "get_project returned an instance from another session"
    finally:
        s.close()


def test_update_client_after_cache_warm_persists(session_factory):
    _warm(session_factory)

    s = session_factory()
    try:
        updated = crud.update_client(
            s,
            CLIENT_ID,
            ClientUpdate(email="new@example.com", business_description="new description"),
        )
        assert updated is not None
        assert updated.email == "new@example.com"
    finally:
        s.close()

    fresh = _fresh(session_factory, Client, CLIENT_ID)
    assert fresh.email == "new@example.com"
    assert fresh.business_description == "new description"


def test_archive_client_after_cache_warm_persists_without_error(session_factory):
    """Mirrors routers/clients.py archive_client: soft_delete -> commit -> refresh."""
    _warm(session_factory)

    s = session_factory()
    try:
        client = crud.get_client(s, CLIENT_ID)
        client.soft_delete()
        s.commit()
        s.refresh(client)  # raised InvalidRequestError on a cached instance
        assert client.is_deleted is True
    finally:
        s.close()

    assert _fresh(session_factory, Client, CLIENT_ID).is_deleted is True


def test_delete_client_after_cache_warm(session_factory):
    """Mirrors routers/clients.py delete_client: db.delete(client) -> commit."""
    _warm(session_factory)
    s = session_factory()
    try:
        client = crud.get_client(s, CLIENT_ID)
        for project in list(client.projects):
            s.delete(project)
        s.delete(client)
        s.commit()
    finally:
        s.close()
    assert _fresh(session_factory, Client, CLIENT_ID) is None


def test_update_client_recommended_platforms_after_cache_warm(session_factory):
    _warm(session_factory)
    s = session_factory()
    try:
        assert crud.update_client_recommended_platforms(s, CLIENT_ID, ["linkedin", "blog"])
    finally:
        s.close()
    assert _fresh(session_factory, Client, CLIENT_ID).recommended_platforms == [
        "linkedin",
        "blog",
    ]


def test_update_project_status_after_cache_warm_persists(session_factory):
    _warm(session_factory)
    s = session_factory()
    try:
        updated = crud.update_project(s, PROJECT_ID, ProjectUpdate(status="ready"))
        assert updated is not None and updated.status == "ready"
    finally:
        s.close()
    assert _fresh(session_factory, Project, PROJECT_ID).status == "ready"


def test_direct_project_status_mutation_after_cache_warm_persists(session_factory):
    """Mirrors generator/export paths that do ``project.status = ...; db.commit()``."""
    _warm(session_factory)
    s = session_factory()
    try:
        project = crud.get_project(s, PROJECT_ID)
        project.status = "delivered"
        s.commit()
    finally:
        s.close()
    assert _fresh(session_factory, Project, PROJECT_ID).status == "delivered"


def test_delete_project_after_cache_warm(session_factory):
    _warm(session_factory)
    s = session_factory()
    try:
        assert crud.delete_project(s, PROJECT_ID) is True
    finally:
        s.close()
    assert _fresh(session_factory, Project, PROJECT_ID) is None


def test_get_client_sees_writes_from_another_session(session_factory):
    """A stale cached read must not mask a committed change made elsewhere."""
    _warm(session_factory)
    writer = session_factory()
    writer.get(Client, CLIENT_ID).name = "Renamed"
    writer.commit()
    writer.close()

    s = session_factory()
    try:
        assert crud.get_client(s, CLIENT_ID).name == "Renamed"
    finally:
        s.close()
