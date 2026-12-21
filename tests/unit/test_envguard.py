"""Unit tests for the real-.env restore safety net helpers (tmp_path only, no real files)."""

import importlib.util
import sys
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "envguard_under_test", Path(__file__).resolve().parents[1] / "_envguard.py"
)
envguard = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = envguard
_spec.loader.exec_module(envguard)


def _guard(tmp_path, content=b"A=1\n"):
    env = tmp_path / ".env"
    env.write_bytes(content)
    return env, envguard.EnvGuard([env, tmp_path / "missing.env"])


def test_start_snapshots_and_writes_backup(tmp_path):
    env, guard = _guard(tmp_path)
    guard.start()
    assert envguard.EnvGuard.backup_path(env).read_bytes() == b"A=1\n"
    assert guard.snapshots == {env: b"A=1\n"}  # the missing file is ignored


def test_unchanged_file_passes_and_backup_is_deleted(tmp_path):
    env, guard = _guard(tmp_path)
    guard.start()
    assert guard.finish() is None
    assert not envguard.EnvGuard.backup_path(env).exists()
    assert env.read_bytes() == b"A=1\n"


def test_changed_file_is_restored_and_reported_with_the_test_name(tmp_path):
    env, guard = _guard(tmp_path)
    guard.start()
    guard.check_after_test("tests/x.py::ok")
    env.write_bytes(b"A=2\n")
    guard.check_after_test("tests/x.py::culprit")
    message = guard.finish()
    assert env.read_bytes() == b"A=1\n"
    assert not envguard.EnvGuard.backup_path(env).exists()
    assert str(env) in message and "tests/x.py::culprit" in message
    assert "ok" not in message.replace("tests/x.py::culprit", "")
    assert "A=2" not in message and "A=1" not in message


def test_deleted_file_is_restored(tmp_path):
    env, guard = _guard(tmp_path)
    guard.start()
    env.unlink()
    assert guard.finish() is not None
    assert env.read_bytes() == b"A=1\n"


def test_leftover_backup_from_a_crashed_run_is_restored_first(tmp_path):
    env, guard = _guard(tmp_path, content=b"WIPED=1\n")
    envguard.EnvGuard.backup_path(env).write_bytes(b"GOOD=1\n")
    guard.start()
    assert env.read_bytes() == b"GOOD=1\n"
    assert guard.snapshots[env] == b"GOOD=1\n"
    guard.finish()


def test_start_is_idempotent_so_two_conftests_can_share_one_guard(tmp_path):
    env, guard = _guard(tmp_path)
    guard.start()
    env.write_bytes(b"A=2\n")
    guard.start()  # a second conftest must not re-snapshot the modified file
    assert guard.snapshots[env] == b"A=1\n"
    guard.finish()


def test_finish_without_start_is_a_noop(tmp_path):
    env, guard = _guard(tmp_path)
    assert guard.finish() is None
