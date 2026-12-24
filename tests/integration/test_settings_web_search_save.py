"""BUGS #338: saving Settings > Integrations (POST /api/settings/web-search) never 500s.

Runs against the in-memory SQLite test database always, and against real Postgres when
``TEST_POSTGRES_URL`` points at a scratch database with ``backend/schema/schema.sql``
applied (the same switch as the other Postgres tests). Production is Postgres, where
``settings.is_encrypted`` is a BOOLEAN column; SQLite accepts anything there, so the
500 only reproduces on Postgres.

The save path also mirrors values into ``os.environ`` and ``backend/.env``. The
``isolated_env`` fixture points that file at a temp path and restores the process
environment, so these tests never write ``backend/.env``.
"""

import os
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from backend.database import get_db
from backend.main import app
from backend.models import User
from backend.models.setting import Setting
from backend.services import settings_service
from backend.utils.auth import create_access_token

PG_URL = os.getenv("TEST_POSTGRES_URL")
ENV_KEYS = ("WEB_SEARCH_PROVIDER", "BRAVE_API_KEY", "TAVILY_API_KEY", "SERPAPI_API_KEY")
BRAVE_KEY = "brv-task19-" + "x" * 20  # pragma: allowlist secret


@pytest.fixture
def isolated_env(monkeypatch, tmp_path):
    """Keep the save's env mirroring away from backend/.env and the real process env."""
    monkeypatch.setattr(settings_service, "_ENV_FILE", tmp_path / "absent.env")
    for key in ENV_KEYS:
        monkeypatch.setenv(key, "")  # records the original so teardown restores it
        monkeypatch.delenv(key)


@pytest.fixture(params=["sqlite", "postgres"])
def db(request, isolated_env):
    """A session on SQLite (``db_session``) or on real Postgres, wired into the app."""
    if request.param == "sqlite":
        yield request.getfixturevalue("db_session")
        return
    if not PG_URL:
        pytest.skip(
            "Needs Postgres BOOLEAN columns: set TEST_POSTGRES_URL to a scratch database "
            "with backend/schema/schema.sql applied."
        )
    engine = create_engine(PG_URL)
    session = sessionmaker(bind=engine, autocommit=False, autoflush=False)()

    def override_get_db():
        yield session

    app.dependency_overrides[get_db] = override_get_db
    created: list = []
    session.info["created_users"] = created
    try:
        yield session
    finally:
        app.dependency_overrides.pop(get_db, None)
        session.rollback()
        for uid in created:
            for table in ("settings", "audit_log"):
                session.execute(text(f"DELETE FROM {table} WHERE user_id = :u"), {"u": uid})
            session.execute(text("DELETE FROM users WHERE id = :u"), {"u": uid})
        session.commit()
        session.close()
        engine.dispose()


def _user(db) -> str:
    uid = f"t19-ws-{uuid.uuid4().hex[:10]}"
    db.add(
        User(
            id=uid,
            email=f"{uid}@example.com",
            hashed_password="x",  # pragma: allowlist secret
            full_name=uid,
            is_active=True,
            email_verified=True,
        )
    )
    db.commit()
    db.info.setdefault("created_users", []).append(uid)
    return uid


def _hdr(uid: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(data={'sub': uid})}"}


def test_web_search_settings_save_200(db):
    uid = _user(db)
    client = TestClient(app)

    # 1. The QA repro: an unchanged no-op save (provider only, no keys typed).
    r = client.post("/api/settings/web-search", json={"provider": "tavily"}, headers=_hdr(uid))
    assert r.status_code == 200, r.text
    assert r.json()["provider"] == "tavily"

    # Saving the same values again also succeeds (updates the existing row).
    r = client.post("/api/settings/web-search", json={"provider": "tavily"}, headers=_hdr(uid))
    assert r.status_code == 200, r.text

    # 2. A new provider plus a new key.
    r = client.post(
        "/api/settings/web-search",
        json={"provider": "brave", "brave_api_key": BRAVE_KEY},
        headers=_hdr(uid),
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["provider"] == "brave"
    assert body["brave_api_key_configured"] is True
    assert BRAVE_KEY not in r.text  # the key is never echoed

    # Persisted: a fresh read sees it, and the stored key is encrypted at rest.
    r = client.get("/api/settings/web-search", headers=_hdr(uid))
    assert r.status_code == 200, r.text
    assert r.json()["provider"] == "brave"
    assert r.json()["brave_api_key_configured"] is True
    assert BRAVE_KEY not in r.text

    db.expire_all()
    row = db.query(Setting).filter_by(user_id=uid, key="brave_api_key").one()
    assert row.value != BRAVE_KEY
    assert bool(row.is_encrypted) is True
    assert settings_service.decrypt_value(row.value) == BRAVE_KEY
    provider_row = db.query(Setting).filter_by(user_id=uid, key="web_search_provider").one()
    assert provider_row.value == "brave"
    assert bool(provider_row.is_encrypted) is False

    # 3. Saving again with the key left blank (field omitted) keeps the stored key.
    r = client.post("/api/settings/web-search", json={"provider": "brave"}, headers=_hdr(uid))
    assert r.status_code == 200, r.text
    assert r.json()["brave_api_key_configured"] is True


def test_web_search_save_failure_is_a_clean_500_without_internals(db, monkeypatch):
    """An unexpected storage error answers a plain message, never the exception text."""
    uid = _user(db)

    def boom(*_a, **_k):
        raise RuntimeError("psycopg2.errors.DatatypeMismatch: secret internals")

    monkeypatch.setattr(settings_service, "set_web_search_config", boom)
    r = TestClient(app, raise_server_exceptions=False).post(
        "/api/settings/web-search", json={"provider": "tavily"}, headers=_hdr(uid)
    )
    assert r.status_code == 500
    assert "psycopg2" not in r.text and "secret internals" not in r.text
