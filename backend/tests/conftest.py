"""
Pytest configuration for backend integration tests.

Sets up test environment before imports to avoid configuration conflicts.
"""

import os
import sys
import tempfile
from pathlib import Path
import pytest

# Add both project root and backend directory so legacy imports continue working.
project_root = Path(__file__).resolve().parents[2]
backend_dir = project_root / "backend"
for path in (project_root, backend_dir):
    path_str = str(path)
    if path_str not in sys.path:
        sys.path.insert(0, path_str)

# Set minimal environment variables for testing
# This prevents Settings validation errors from conflicting .env files
os.environ.setdefault("ANTHROPIC_API_KEY", "test-key-for-integration-tests")
os.environ.setdefault("SECRET_KEY", "x" * 32)
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
# GAP-AUTH-02: production defaults REQUIRE_EMAIL_VERIFICATION=True, which gates every
# authenticated request. Test fixtures create users straight through the ORM (unverified
# by column default) and then log in for real, so the gate is off by default here and the
# tests that are ABOUT the gate turn it on explicitly (see test_email_verification_api.py).
os.environ.setdefault("REQUIRE_EMAIL_VERIFICATION", "false")
os.environ.setdefault("RUN_RECONCILER", "false")  # BUGS #286: no background reconciler in tests
os.environ.setdefault("RUN_ACCOUNT_ERASURE", "false")  # BUGS #287: no background erasure in tests

# Keep pytest temp files inside a pre-created repo directory so Windows ACLs do not block tmp_path.
temp_root = project_root / "backend" / "data" / ".pytest-temp"
temp_root.mkdir(exist_ok=True)
for key in ("TMP", "TEMP", "TMPDIR"):
    os.environ[key] = str(temp_root)
tempfile.tempdir = str(temp_root)

# Prevent loading .env files during tests
os.environ["ENV_FILE"] = ".env.test.nonexistent"


@pytest.fixture
def client():
    """Create a TestClient for backend test modules that expect a shared client fixture."""
    from fastapi.testclient import TestClient
    from main import app

    with TestClient(app, headers={"Authorization": "Bearer test-token"}) as test_client:
        yield test_client


@pytest.fixture
def tmp_path():
    """Provide a stable repo-local temporary path for tests that need filesystem writes."""

    yield temp_root


@pytest.fixture(autouse=True)
def _clear_instance_config_cache():
    """Reset the instance-config read cache between tests — see tests/conftest.py."""
    from backend.services.settings_service import invalidate_instance_config_cache

    invalidate_instance_config_cache()
    yield
    invalidate_instance_config_cache()


_DRY_RUN_VARS = ("DISTRIBUTION_DRY_RUN", "MEDIA_DRY_RUN", "ANALYTICS_DRY_RUN")
_WEB_SEARCH_ENV_VARS = (
    "WEB_SEARCH_PROVIDER",
    "BRAVE_API_KEY",
    "TAVILY_API_KEY",
    "SERPAPI_API_KEY",
)


#: The developer's real env files. Code that rewrites an env file usually does so only
#: when the path ``exists()`` (the pre-#345 web-search save did).
_REAL_ENV_FILES = frozenset(
    str(p.resolve()).lower() for p in (project_root / "backend" / ".env", project_root / ".env")
)


def _guard_real_env_files(monkeypatch):
    """Make the real ``.env`` files report as missing, so nothing can rewrite them.

    ``Path.exists`` is looked up on the class, so every module (and every re-imported
    copy of one) sees this guard.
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
def _isolate_process_env(monkeypatch):
    """Keep tests out of the real environment and ``backend/.env`` — see tests/conftest.py.

    The real ``.env`` files report as missing, so nothing can rewrite them.
    """
    for name in _DRY_RUN_VARS:
        monkeypatch.delenv(name, raising=False)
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
