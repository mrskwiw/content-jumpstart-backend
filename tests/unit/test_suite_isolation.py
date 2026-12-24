"""Suite-isolation guards (final review B2/A2).

Tests in this module run in file order: the first of each pair simulates a leak the
way a real test (or an imported CLI module) caused one, the second proves the autouse
fixtures in ``tests/conftest.py`` cleaned it up before the next test.
"""

import os
from pathlib import Path

from backend.services import settings_service

_REAL_BACKEND_ENV = (Path(__file__).resolve().parents[2] / "backend" / ".env").resolve()


def test_settings_service_has_no_env_file_writer():
    # #345: the web-search save no longer mirrors keys into os.environ or backend/.env.
    assert not hasattr(settings_service, "_persist_to_env")
    assert not hasattr(settings_service, "_ENV_FILE")


def test_leak_dry_run_and_web_search_vars():
    # What agent_cli_enhanced's import-time load_dotenv() and set_web_search_config did.
    os.environ["DISTRIBUTION_DRY_RUN"] = "true"
    os.environ["MEDIA_DRY_RUN"] = "true"
    os.environ["ANALYTICS_DRY_RUN"] = "true"
    os.environ["WEB_SEARCH_PROVIDER"] = "leaked-provider"


def test_dry_run_vars_do_not_survive_into_the_next_test():
    for name in ("DISTRIBUTION_DRY_RUN", "MEDIA_DRY_RUN", "ANALYTICS_DRY_RUN"):
        assert name not in os.environ, name


def test_web_search_env_is_cleared_before_every_test():
    # The autouse fixture removes every web-search var before each test, whatever the
    # developer's environment or backend/.env holds, so a leak can't carry over and a
    # configured machine sees the same clean state as CI.
    assert "WEB_SEARCH_PROVIDER" not in os.environ


def test_importing_the_agent_cli_does_not_load_dotenv(monkeypatch):
    import importlib
    import sys

    import dotenv

    calls = []
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **k: calls.append(1))
    sys.modules.pop("agent_cli_enhanced", None)
    importlib.import_module("agent_cli_enhanced")
    assert calls == []


def test_the_real_backend_env_reports_as_missing():
    """The autouse guard hides the developer's real backend/.env from every module, so
    code that writes an env file only when it exists can't rewrite it. Checked via
    exists() only: nothing is written even if the guard broke."""
    assert _REAL_BACKEND_ENV.exists() is False
