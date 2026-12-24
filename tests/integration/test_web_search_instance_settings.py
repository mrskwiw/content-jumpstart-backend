"""#345 / Task 23: web-search keys and the active provider are per instance, admin-set.

Owner decision 2026-12-24: one shared set of Brave / Tavily / SerpAPI keys and one active
provider per instance, changed only by an admin (``require_admin``, ``is_superuser``).
Supersedes the per-user design of 01f781b; keeps its guarantees: saving never writes
``os.environ`` or ``backend/.env``, and a save takes effect for the next run without a
restart (no module-global key cache).

Reader order: stored instance setting -> deploy-time env.
"""

import os
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from backend.main import app
from backend.models import User
from backend.models.audit_log import AuditLog
from backend.models.instance_config import InstanceConfig
from backend.models.setting import Setting
from backend.services import settings_service
from backend.utils.auth import create_access_token, get_password_hash

BRAVE_KEY = "brv-instance-" + "k" * 20  # pragma: allowlist secret
DEPLOY_BRAVE = "deploy-time-brave-key"  # pragma: allowlist secret
ENV_KEYS = ("WEB_SEARCH_PROVIDER", "BRAVE_API_KEY", "TAVILY_API_KEY", "SERPAPI_API_KEY")
WEB_SEARCH_KEYS = ("web_search_provider", "brave_api_key", "tavily_api_key", "serpapi_api_key")
REAL_ENV_FILES = tuple(
    Path(__file__).resolve().parents[2] / rel for rel in ("backend/.env", ".env")
)


@pytest.fixture(autouse=True)
def _no_deploy_keys(monkeypatch):
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def client(db_session):
    return TestClient(app)


def _user(db, uid, superuser=False, credits=0):
    u = User(
        id=uid,
        email=f"{uid}@example.com",
        hashed_password=get_password_hash("Password123!"),  # pragma: allowlist secret
        full_name=uid,
        is_active=True,
        is_superuser=superuser,
        email_verified=True,
        credit_balance=credits,
    )
    db.add(u)
    db.commit()
    return u


def _hdr(uid):
    return {"Authorization": f"Bearer {create_access_token(data={'sub': uid})}"}


def _save(client, uid, **body):
    return client.post("/api/settings/web-search", json=body, headers=_hdr(uid))


def _file_state(path: Path):
    if not path.is_file():
        return None
    return path.read_bytes(), path.stat().st_mtime_ns


# ── every user shares the instance key ─────────────────────────────────────


def test_instance_key_used_by_every_user(client, db_session):
    """An admin saves a Brave key; user B (not an admin) gets it on every reader,
    including B's own research run."""
    from backend.services.web_search_factory import get_instance_search_client
    from backend.utils.web_search_validator import is_web_search_configured
    from src.utils.web_search import get_search_client

    _user(db_session, "t23-admin", superuser=True)
    _user(db_session, "t23-b", credits=500)

    r = _save(client, "t23-admin", provider="brave", brave_api_key=BRAVE_KEY)
    assert r.status_code == 200, r.text

    cfg = settings_service.get_web_search_config(db_session)
    assert cfg["provider"] == "brave" and cfg["brave_api_key"] == BRAVE_KEY
    search = get_instance_search_client(db_session)
    assert search.provider == "brave" and search.api_key == BRAVE_KEY
    assert is_web_search_configured(db_session) == (True, "brave")

    got = client.get("/api/settings/web-search", headers=_hdr("t23-b"))
    assert got.status_code == 200, got.text
    body = got.json()
    assert body["provider"] == "brave"
    assert body["brave_api_key_configured"] is True
    assert body["brave_api_key_source"] == "app"  # pragma: allowlist secret
    assert body["can_edit"] is False
    assert BRAVE_KEY not in got.text
    status_b = client.get("/api/settings/integrations/status", headers=_hdr("t23-b")).json()
    assert status_b["brave"] is True and status_b["web_search"] is True

    # B's research run searches with the instance key.
    from tests.integration.test_client_research_router import _make_fake_result

    seen = {}

    async def fake_run(**_kwargs):
        seen["client"] = get_search_client()
        return _make_fake_result()

    with patch("backend.routers.client_research.ClientResearchAgent") as MockAgent:
        MockAgent.return_value.run = fake_run
        resp = client.post(
            "/api/client-research/brief",
            json={"name": "Acme Agency", "location": "Austin, TX"},
            headers=_hdr("t23-b"),
        )
    assert resp.status_code == 200, resp.text
    assert seen["client"].provider == "brave" and seen["client"].api_key == BRAVE_KEY
    # Scoped to the run: a caller with no request context gets the deploy env only.
    assert get_search_client().api_key != BRAVE_KEY


def test_stored_instance_key_is_encrypted_with_no_user_rows(client, db_session):
    _user(db_session, "t23-adm-enc", superuser=True)
    r = _save(client, "t23-adm-enc", provider="brave", brave_api_key=BRAVE_KEY)
    assert r.status_code == 200, r.text
    assert BRAVE_KEY not in r.text

    db_session.expire_all()
    row = db_session.query(InstanceConfig).filter_by(key="brave_api_key").one()
    assert row.value != BRAVE_KEY and row.is_encrypted is True
    assert settings_service.decrypt_value(row.value) == BRAVE_KEY
    provider = db_session.query(InstanceConfig).filter_by(key="web_search_provider").one()
    assert provider.value == "brave" and provider.is_encrypted is False
    # Nothing per-user is written any more.
    assert db_session.query(Setting).filter(Setting.key.in_(WEB_SEARCH_KEYS)).count() == 0

    # Saving again with the key field omitted keeps the stored key.
    r = _save(client, "t23-adm-enc", provider="brave")
    assert r.status_code == 200 and r.json()["brave_api_key_configured"] is True


# ── only an admin changes it ───────────────────────────────────────────────


def test_non_admin_cannot_change_web_search(client, db_session, monkeypatch):
    _user(db_session, "t23-plain")
    _user(db_session, "t23-adm2", superuser=True)
    assert _save(client, "t23-adm2", provider="brave", brave_api_key=BRAVE_KEY).status_code == 200

    r = _save(client, "t23-plain", provider="tavily", tavily_api_key="mine")
    assert r.status_code == 403, r.text
    r = client.delete("/api/settings/web-search/keys/brave", headers=_hdr("t23-plain"))
    assert r.status_code == 403, r.text
    # The connection test stays admin-only too: it would otherwise let any user drive
    # the server as a key-testing proxy (or spend the instance key).
    r = client.post(
        "/api/settings/web-search/test",
        json={"provider": "brave", "api_key": "anything"},  # pragma: allowlist secret
        headers=_hdr("t23-plain"),
    )
    assert r.status_code == 403, r.text

    # Nothing changed.
    cfg = settings_service.get_web_search_config(db_session)
    assert cfg["provider"] == "brave" and cfg["brave_api_key"] == BRAVE_KEY
    assert cfg["tavily_api_key"] == ""

    # GET still shows the provider and the flags, never the key.
    got = client.get("/api/settings/web-search", headers=_hdr("t23-plain"))
    assert got.status_code == 200
    assert got.json() == {
        "provider": "brave",
        "brave_api_key_configured": True,
        "tavily_api_key_configured": False,
        "serpapi_api_key_configured": False,
        "brave_api_key_source": "app",  # pragma: allowlist secret
        "tavily_api_key_source": None,
        "serpapi_api_key_source": None,
        "can_edit": False,
    }
    assert BRAVE_KEY not in got.text
    assert client.get("/api/settings/web-search", headers=_hdr("t23-adm2")).json()["can_edit"]


# ── never the shared env ───────────────────────────────────────────────────


def test_save_does_not_touch_env(client, db_session):
    """Kept from 01f781b: saving or deleting writes neither os.environ nor the env files."""
    _user(db_session, "t23-adm-env", superuser=True)
    before_files = [_file_state(f) for f in REAL_ENV_FILES]
    before_env = dict(os.environ)

    assert (
        _save(client, "t23-adm-env", provider="brave", brave_api_key=BRAVE_KEY).status_code == 200
    )
    tavily = {"tavily_api_key": "tv-k"}  # pragma: allowlist secret
    assert _save(client, "t23-adm-env", provider="tavily", **tavily).status_code == 200
    assert _save(client, "t23-adm-env", provider="stub", tavily_api_key="").status_code == 200
    r = client.delete("/api/settings/web-search/keys/brave", headers=_hdr("t23-adm-env"))
    assert r.status_code == 200, r.text

    assert dict(os.environ) == before_env
    assert [_file_state(f) for f in REAL_ENV_FILES] == before_files
    assert not hasattr(settings_service, "_persist_to_env")


# ── stored instance setting -> deploy-time env ─────────────────────────────


def test_instance_setting_overrides_deploy_env(client, db_session, monkeypatch):
    from backend.services.web_search_factory import get_instance_search_client

    monkeypatch.setenv("BRAVE_API_KEY", DEPLOY_BRAVE)
    _user(db_session, "t23-adm3", superuser=True)
    hdr = _hdr("t23-adm3")

    # Only the deploy env: configured, and it says so.
    cfg = client.get("/api/settings/web-search", headers=hdr).json()
    assert cfg["brave_api_key_configured"] is True
    assert cfg["brave_api_key_source"] == "environment"  # pragma: allowlist secret
    assert get_instance_search_client(db_session).api_key == DEPLOY_BRAVE
    # Delete acts on the stored key only, so there is nothing to delete yet.
    assert client.delete("/api/settings/web-search/keys/brave", headers=hdr).status_code == 404

    # A stored key wins over the deploy env.
    assert _save(client, "t23-adm3", provider="brave", brave_api_key=BRAVE_KEY).status_code == 200
    cfg = client.get("/api/settings/web-search", headers=hdr).json()
    assert cfg["brave_api_key_configured"] is True
    assert cfg["brave_api_key_source"] == "app"  # pragma: allowlist secret
    assert settings_service.get_web_search_config(db_session)["brave_api_key"] == BRAVE_KEY
    assert get_instance_search_client(db_session).api_key == BRAVE_KEY

    # Deleting the stored key falls back to the deploy env, shown as configured from it.
    assert client.delete("/api/settings/web-search/keys/brave", headers=hdr).status_code == 200
    cfg = client.get("/api/settings/web-search", headers=hdr).json()
    assert cfg["brave_api_key_configured"] is True
    assert cfg["brave_api_key_source"] == "environment"  # pragma: allowlist secret
    assert get_instance_search_client(db_session).api_key == DEPLOY_BRAVE
    assert os.environ["BRAVE_API_KEY"] == DEPLOY_BRAVE


def test_save_takes_effect_for_new_runs_without_restart(client, db_session):
    from backend.services.web_search_factory import get_instance_search_client
    from src.utils.web_search import get_search_client, use_search_client

    _user(db_session, "t23-adm4", superuser=True)
    assert get_instance_search_client(db_session).provider == "stub"

    assert _save(client, "t23-adm4", provider="brave", brave_api_key=BRAVE_KEY).status_code == 200
    with use_search_client(get_instance_search_client(db_session)):
        assert get_search_client().api_key == BRAVE_KEY

    new_key = "brv-rotated-key-0001"  # pragma: allowlist secret
    assert _save(client, "t23-adm4", provider="brave", brave_api_key=new_key).status_code == 200
    with use_search_client(get_instance_search_client(db_session)):
        assert get_search_client().api_key == new_key

    assert (
        client.delete("/api/settings/web-search/keys/brave", headers=_hdr("t23-adm4")).status_code
        == 200
    )
    with use_search_client(get_instance_search_client(db_session)):
        assert get_search_client().provider == "stub"


# ── audit ──────────────────────────────────────────────────────────────────


def test_changes_are_audited_with_who_and_provider_never_the_key(client, db_session):
    _user(db_session, "t23-adm5", superuser=True)
    assert _save(client, "t23-adm5", provider="brave", brave_api_key=BRAVE_KEY).status_code == 200
    assert (
        client.delete("/api/settings/web-search/keys/brave", headers=_hdr("t23-adm5")).status_code
        == 200
    )

    rows = db_session.query(AuditLog).filter_by(resource_type="settings").all()
    assert len(rows) == 2
    assert {r.user_id for r in rows} == {"t23-adm5"}
    assert any("brave" in (r.details or "").lower() for r in rows if r.action_type == "update")
    assert any(
        "brave" in (r.resource_name or "").lower() for r in rows if r.action_type == "delete"
    )
    for r in rows:
        for col in AuditLog.__table__.columns.keys():
            value = str(getattr(r, col) or "")
            assert BRAVE_KEY not in value and BRAVE_KEY[-8:] not in value


# ── test-connection ────────────────────────────────────────────────────────


def test_admin_tests_the_instance_key_without_retyping(client, db_session, monkeypatch):
    _user(db_session, "t23-adm6", superuser=True)
    assert _save(client, "t23-adm6", provider="brave", brave_api_key=BRAVE_KEY).status_code == 200
    seen = {}

    class FakeClient:
        def __init__(self, provider, api_key):
            seen["key"] = api_key

        def search(self, q, max_results=5):
            return SimpleNamespace(results=[SimpleNamespace(source="brave")])

    monkeypatch.setattr("src.utils.web_search.WebSearchClient", FakeClient)
    r = client.post(
        "/api/settings/web-search/test", json={"provider": "brave"}, headers=_hdr("t23-adm6")
    )
    assert r.status_code == 200, r.text
    assert r.json()["success"] is True and seen["key"] == BRAVE_KEY


def test_connection_failure_never_shows_exception_text(client, db_session, monkeypatch):
    _user(db_session, "t23-adm7", superuser=True)

    class Boom:
        def __init__(self, provider, api_key):
            pass

        def search(self, q, max_results=5):
            raise RuntimeError("HTTPSConnectionPool internals api_key=leaked")

    monkeypatch.setattr("src.utils.web_search.WebSearchClient", Boom)
    r = client.post(
        "/api/settings/web-search/test",
        json={"provider": "brave", "api_key": "typed-key"},  # pragma: allowlist secret
        headers=_hdr("t23-adm7"),
    )
    assert r.status_code == 200
    assert r.json()["success"] is False
    assert "HTTPSConnectionPool" not in r.text and "leaked" not in r.text


# ── migration of 01f781b per-user rows ─────────────────────────────────────


def _legacy(db, uid, key, value, encrypt, when):
    db.add(
        Setting(
            user_id=uid,
            key=key,
            value=settings_service.encrypt_value(value) if encrypt else value,
            category="integrations",
            is_encrypted=encrypt,
            created_at=when,
            updated_at=when,
        )
    )
    db.commit()


def test_migration_takes_the_most_recent_superusers_rows(db_session):
    now = datetime(2026, 12, 20, 12, 0, 0)
    _user(db_session, "t23-old-admin", superuser=True)
    _user(db_session, "t23-new-admin", superuser=True)
    _user(db_session, "t23-member")
    _legacy(db_session, "t23-old-admin", "web_search_provider", "tavily", False, now)
    _legacy(db_session, "t23-old-admin", "tavily_api_key", "old-tavily", True, now)
    _legacy(
        db_session, "t23-new-admin", "web_search_provider", "brave", False, now + timedelta(days=1)
    )
    _legacy(db_session, "t23-new-admin", "brave_api_key", BRAVE_KEY, True, now + timedelta(days=1))
    # A non-admin's rows are newer still, but never become the instance setting.
    _legacy(
        db_session, "t23-member", "web_search_provider", "serpapi", False, now + timedelta(days=2)
    )
    _legacy(
        db_session, "t23-member", "serpapi_api_key", "member-serp", True, now + timedelta(days=2)
    )

    assert settings_service.migrate_user_web_search_settings(db_session) == "t23-new-admin"

    cfg = settings_service.get_web_search_config(db_session)
    assert cfg["provider"] == "brave" and cfg["brave_api_key"] == BRAVE_KEY
    assert cfg["tavily_api_key"] == "" and cfg["serpapi_api_key"] == ""
    row = db_session.query(InstanceConfig).filter_by(key="brave_api_key").one()
    assert row.is_encrypted is True and row.value != BRAVE_KEY
    # The per-user rows are gone, so the migration runs once.
    assert db_session.query(Setting).filter(Setting.key.in_(WEB_SEARCH_KEYS)).count() == 0
    assert settings_service.migrate_user_web_search_settings(db_session) is None
    assert settings_service.get_web_search_config(db_session)["brave_api_key"] == BRAVE_KEY


def test_migration_without_a_superuser_leaves_the_instance_unset(db_session):
    _user(db_session, "t23-only-member")
    _legacy(
        db_session, "t23-only-member", "brave_api_key", "member-key", True, datetime(2026, 12, 20)
    )
    assert settings_service.migrate_user_web_search_settings(db_session) is None
    cfg = settings_service.get_web_search_config(db_session)
    assert cfg["brave_api_key"] == "" and cfg["provider"] == "stub"
    assert db_session.query(InstanceConfig).count() == 0
    assert db_session.query(Setting).filter(Setting.key.in_(WEB_SEARCH_KEYS)).count() == 0


def test_migration_never_overwrites_an_existing_instance_setting(client, db_session):
    _user(db_session, "t23-adm8", superuser=True)
    assert _save(client, "t23-adm8", provider="brave", brave_api_key=BRAVE_KEY).status_code == 200
    _legacy(db_session, "t23-adm8", "tavily_api_key", "stale-tavily", True, datetime(2026, 12, 25))
    _legacy(db_session, "t23-adm8", "web_search_provider", "tavily", False, datetime(2026, 12, 25))
    settings_service.migrate_user_web_search_settings(db_session)
    cfg = settings_service.get_web_search_config(db_session)
    assert cfg["provider"] == "brave" and cfg["tavily_api_key"] == ""
    assert db_session.query(Setting).filter(Setting.key.in_(WEB_SEARCH_KEYS)).count() == 0


def test_generation_live_data_searches_with_the_instance_keys(client, db_session):
    """Generation runs inside the instance search scope, so its live-data context
    (src/utils/web_search_context) uses the stored instance keys."""
    from backend.services.generator_service import _instance_search_scope
    from src.utils import web_search_context

    _user(db_session, "t23-adm9", superuser=True)
    r = _save(client, "t23-adm9", provider="tavily", tavily_api_key="tv-instance")
    assert r.status_code == 200, r.text
    assert web_search_context._get_available_clients() == []
    with _instance_search_scope(db_session):
        clients = web_search_context._get_available_clients()
    assert [(c.provider, c.api_key) for c in clients] == [("tavily", "tv-instance")]
