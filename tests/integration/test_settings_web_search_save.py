"""BUGS #338: saving Settings > Integrations (POST /api/settings/web-search) never 500s.

Runs against the in-memory SQLite test database always, and against real Postgres when
``TEST_POSTGRES_URL`` points at a scratch database with ``backend/schema/schema.sql``
applied (the same switch as the other Postgres tests). Production is Postgres, where
``settings.is_encrypted`` is a BOOLEAN column; SQLite accepts anything there, so the
500 only reproduces on Postgres.

BUGS #345: the save is per-user only. It never writes ``os.environ``, ``backend/.env``
or any instance-wide value, and one user's saved key is never another user's key.
"""

import os
import uuid
from pathlib import Path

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
    """Start every test with no deploy-time web-search env (restored at teardown)."""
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


REAL_ENV_FILES = tuple(
    Path(__file__).resolve().parents[2] / rel for rel in ("backend/.env", ".env")
)


def _file_state(path: Path):
    """Bytes and mtime of ``path``, or None when it does not exist."""
    if not path.is_file():
        return None
    return path.read_bytes(), path.stat().st_mtime_ns


def test_web_search_save_does_not_touch_env(db, monkeypatch, tmp_path):
    """#345: saving and deleting a key changes only the user's own rows.

    The pre-fix code mirrored each key into ``os.environ`` and, when it exists, into the
    settings module's env file. A real file stands in for it here (the conftest already
    hides the developer's real ``backend/.env`` from the old code), and the real files'
    bytes and mtimes are checked too.
    """
    stand_in = tmp_path / "stand-in.env"
    stand_in.write_text("UNRELATED=1\n", encoding="utf-8")
    monkeypatch.setattr(settings_service, "_ENV_FILE", stand_in, raising=False)
    files = (stand_in, *REAL_ENV_FILES)
    before_files = [_file_state(f) for f in files]
    before_env = dict(os.environ)

    uid = _user(db)
    client = TestClient(app)
    saved = client.post(
        "/api/settings/web-search",
        json={"provider": "brave", "brave_api_key": BRAVE_KEY},
        headers=_hdr(uid),
    )
    assert saved.status_code == 200, saved.text
    deleted = client.post(
        "/api/settings/web-search",
        json={"provider": "stub", "brave_api_key": ""},
        headers=_hdr(uid),
    )
    assert deleted.status_code == 200, deleted.text

    assert dict(os.environ) == before_env
    assert [_file_state(f) for f in files] == before_files


def test_user_b_does_not_use_user_a_key(db, monkeypatch):
    """#345: user A's saved key and provider are never user B's, on any reader."""
    from backend.services.web_search_factory import get_user_search_client
    from backend.utils.web_search_validator import is_web_search_configured

    user_a, user_b = _user(db), _user(db)
    client = TestClient(app)
    r = client.post(
        "/api/settings/web-search",
        json={"provider": "brave", "brave_api_key": BRAVE_KEY},
        headers=_hdr(user_a),
    )
    assert r.status_code == 200, r.text

    # A sees their own key everywhere.
    assert settings_service.get_web_search_config(db, user_a)["brave_api_key"] == BRAVE_KEY
    assert get_user_search_client(db, user_a).api_key == BRAVE_KEY

    # B sees nothing of A's: not the key, not the provider choice.
    cfg_b = settings_service.get_web_search_config(db, user_b)
    assert cfg_b["brave_api_key"] == "" and cfg_b["provider"] == "stub"
    search_b = get_user_search_client(db, user_b)
    assert search_b.api_key != BRAVE_KEY and search_b.provider == "stub"
    assert is_web_search_configured(db, user_b)[0] is False
    got = client.get("/api/settings/web-search", headers=_hdr(user_b)).json()
    assert got == {
        "provider": "stub",
        "brave_api_key_configured": False,
        "tavily_api_key_configured": False,
        "serpapi_api_key_configured": False,
    }
    status_b = client.get("/api/settings/integrations/status", headers=_hdr(user_b)).json()
    assert status_b["brave"] is False and status_b["web_search"] is False


def test_deploy_time_key_is_the_only_shared_fallback(db, monkeypatch):
    """A key the instance was deployed with is every user's fallback; deleting your own
    key affects only your own row and never blanks the deploy-time key."""
    monkeypatch.setenv("TAVILY_API_KEY", "deploy-time-tavily")  # pragma: allowlist secret
    user_a, user_b = _user(db), _user(db)
    client = TestClient(app)
    for body in (
        {"provider": "tavily", "tavily_api_key": "a-own-tavily"},  # pragma: allowlist secret
        {"provider": "stub", "tavily_api_key": ""},
    ):
        r = client.post("/api/settings/web-search", json=body, headers=_hdr(user_a))
        assert r.status_code == 200, r.text
    r = client.post(
        "/api/settings/web-search",
        json={"provider": "tavily", "tavily_api_key": "b-own-tavily"},  # pragma: allowlist secret
        headers=_hdr(user_b),
    )
    assert r.status_code == 200, r.text

    assert os.environ["TAVILY_API_KEY"] == "deploy-time-tavily"  # pragma: allowlist secret
    cfg_a = settings_service.get_web_search_config(db, user_a)
    # A's delete removed only A's row: A is back on the deploy-time key, not blanked.
    assert cfg_a["tavily_api_key"] == "deploy-time-tavily"  # pragma: allowlist secret
    cfg_b = settings_service.get_web_search_config(db, user_b)
    assert cfg_b["tavily_api_key"] == "b-own-tavily"  # pragma: allowlist secret
    assert cfg_b["provider"] == "tavily"


def test_configured_flag_matches_what_delete_acts_on(db, monkeypatch):
    """QA #341: a key shown as Configured must be deletable (no 404).

    A deploy-time env key is only a fallback for research; it is not the user's own key,
    so GET /web-search must not report it as Configured (delete acts on the user's row).
    """
    monkeypatch.setenv("BRAVE_API_KEY", "deploy-time-brave")  # pragma: allowlist secret
    uid = _user(db)
    client = TestClient(app)

    cfg = client.get("/api/settings/web-search", headers=_hdr(uid)).json()
    assert cfg["brave_api_key_configured"] is False
    assert (
        client.delete("/api/settings/web-search/keys/brave", headers=_hdr(uid)).status_code == 404
    )

    r = client.post(
        "/api/settings/web-search",
        json={"provider": "brave", "brave_api_key": BRAVE_KEY},
        headers=_hdr(uid),
    )
    assert r.status_code == 200 and r.json()["brave_api_key_configured"] is True
    assert (
        client.get("/api/settings/web-search", headers=_hdr(uid)).json()["brave_api_key_configured"]
        is True
    )
    assert (
        client.delete("/api/settings/web-search/keys/brave", headers=_hdr(uid)).status_code == 200
    )
    after = client.get("/api/settings/web-search", headers=_hdr(uid)).json()
    assert after["brave_api_key_configured"] is False
