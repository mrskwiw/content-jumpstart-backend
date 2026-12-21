import pytest
import os
import sys
from pathlib import Path

# MUST be set before any backend imports to prevent FileHandler creation
# during pytest collection (fixes ValueError: I/O operation on closed file)
os.environ["TESTING"] = "1"


def pytest_ignore_collect(collection_path, config):
    """Skip Windows reserved device names (NUL, CON, PRN, etc.) during collection."""
    reserved = {"NUL", "CON", "PRN", "AUX"}
    if collection_path.name.upper() in reserved:
        return True
    # Skip COM1-COM9 and LPT1-LPT9
    if len(collection_path.name) == 4 and collection_path.name[:3].upper() in {"COM", "LPT"}:
        return True
    return None


# Add project directory to Python path for imports.
# Tests now live INSIDE the repo at project/tests/, so the project root is the
# parent of this file's parent (project/tests/conftest.py -> project/).
# (Was `.parent.parent / "project"` when tests lived at ../tests, outside the repo.)
project_root = Path(__file__).parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

# Set up test environment before any imports
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("ANTHROPIC_API_KEY", "test-key-anthropic-for-testing-only")
os.environ.setdefault("SECRET_KEY", "test-secret-key-for-testing-only-min-32-chars")
# GAP-AUTH-02: production defaults REQUIRE_EMAIL_VERIFICATION=True, which gates every
# authenticated request. Test fixtures create users straight through the ORM (unverified
# by column default) and then log in for real, so the gate is off by default here and the
# tests that are ABOUT the gate turn it on explicitly (see test_email_verification_api.py).
os.environ.setdefault("REQUIRE_EMAIL_VERIFICATION", "false")
os.environ.setdefault("RUN_RECONCILER", "false")  # BUGS #286: no background reconciler in tests
os.environ.setdefault("RUN_ACCOUNT_ERASURE", "false")  # BUGS #287: no background erasure in tests


@pytest.fixture(autouse=True)
def _clear_instance_config_cache():
    """Reset the instance-config read cache between tests (AUDIT-01 / P1).

    That cache is module-level and keyed by config key alone, which is correct in
    production — one process serves exactly one instance database. Tests violate
    that assumption: each test builds a fresh DB while the cache persists, so a
    value written by one test would be read by the next. Autouse, because the
    failure mode is a confusing cross-test leak rather than an obvious error.
    """
    from backend.services.settings_service import invalidate_instance_config_cache

    invalidate_instance_config_cache()
    yield
    invalidate_instance_config_cache()


#: Stub-provider switches. A module that loads a ``.env`` at import time (it was
#: ``agent_cli_enhanced``) used to leak these into every later test, which then got the
#: stub publisher instead of the fail-closed path they assert (final review B2).
_DRY_RUN_VARS = ("DISTRIBUTION_DRY_RUN", "MEDIA_DRY_RUN", "ANALYTICS_DRY_RUN")

#: Env vars ``settings_service._persist_to_env`` writes (web-search settings).
_WEB_SEARCH_ENV_VARS = (
    "WEB_SEARCH_PROVIDER",
    "BRAVE_API_KEY",
    "TAVILY_API_KEY",
    "SERPAPI_API_KEY",
)


#: The developer's real env files. ``settings_service._persist_to_env`` rewrites its
#: ``_ENV_FILE`` only when that path ``exists()``.
_REAL_ENV_FILES = frozenset(
    str(p.resolve()).lower()
    for p in (
        Path(__file__).resolve().parent.parent / "backend" / ".env",
        Path(__file__).resolve().parent.parent / ".env",
    )
)


def _guard_real_env_files(monkeypatch):
    """Make the real ``.env`` files report as missing, so nothing can rewrite them.

    Redirecting ``settings_service._ENV_FILE`` covers the module object found in
    ``sys.modules`` at fixture time; a test that imported the functions from another
    copy of the module (one re-imported after a ``sys.modules`` reshuffle) would still
    write the real file. ``Path.exists`` is looked up on the class, so every copy sees
    this guard.
    """
    real_exists = Path.exists

    def exists(self, *args, **kwargs):
        try:
            if str(Path(self).resolve()).lower() in _REAL_ENV_FILES:
                return False
        except OSError:
            pass
        return real_exists(self, *args, **kwargs)

    monkeypatch.setattr(Path, "exists", exists)


@pytest.fixture(autouse=True)
def _isolate_process_env(monkeypatch, tmp_path):
    """Keep tests out of the real environment and the developer's ``backend/.env``.

    * Clears the ``*_DRY_RUN`` switches; tests that want a stub set them explicitly.
    * Points ``settings_service._ENV_FILE`` at a path under ``tmp_path`` that does not
      exist, so ``_persist_to_env`` can never rewrite ``project/backend/.env``.
    * Snapshots the web-search env vars and restores them afterwards (``_persist_to_env``
      writes ``os.environ`` directly, which monkeypatch would not undo).
    """
    for name in _DRY_RUN_VARS:
        monkeypatch.delenv(name, raising=False)
    from backend.services import settings_service

    monkeypatch.setattr(settings_service, "_ENV_FILE", tmp_path / "isolated-settings.env")
    _guard_real_env_files(monkeypatch)
    # Importing backend.main load_dotenv()s the developer's real backend/.env, so real
    # search keys would otherwise reach every later test (order-dependent failures).
    for name in _WEB_SEARCH_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    saved = {name: os.environ.get(name) for name in _WEB_SEARCH_ENV_VARS}
    yield
    for name, value in saved.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


# --- real .env restore safety net (second line of defence; see tests/_envguard.py) ---
import importlib.util as _ilu  # noqa: E402

if "_envguard_shared" in sys.modules:
    _envguard = sys.modules["_envguard_shared"]
else:  # loaded by path: `tests` may resolve to backend/tests on sys.path
    _spec = _ilu.spec_from_file_location(
        "_envguard_shared", project_root / "tests" / "_envguard.py"
    )
    assert _spec is not None and _spec.loader is not None
    _envguard = _ilu.module_from_spec(_spec)
    sys.modules["_envguard_shared"] = _envguard
    _spec.loader.exec_module(_envguard)


@pytest.fixture(scope="session", autouse=True)
def _env_files_restore_net(request):
    """Snapshot the real env files for the session; restore + flag them at the end."""
    _envguard.get_guard(project_root).start()
    yield
    _envguard.finish_guard()


@pytest.fixture(autouse=True)
def _env_files_leak_detector(request):
    """Name the test that changed a real env file (reported at session end)."""
    yield
    _envguard.get_guard(project_root).check_after_test(request.node.nodeid)


def pytest_sessionfinish(session, exitstatus):
    """Fail the run, naming the file and test, when a real env file was changed."""
    message = _envguard.finish_guard()
    if message:
        print("\n" + message)
        session.exitstatus = 1
