"""Unit tests for the real-.env restore safety net helpers (tmp_path only, no real files)."""

import importlib.util
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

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


def _dead_pid() -> int:
    """The pid of a process that has already exited."""
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def test_start_snapshots_and_writes_backup(tmp_path):
    env, guard = _guard(tmp_path)
    guard.start()
    assert guard.backup_path(env).read_bytes() == b"A=1\n"
    assert guard.backup_path(env).name == f".env.pytest-backup-{os.getpid()}"
    assert guard.snapshots == {env: b"A=1\n", tmp_path / "missing.env": None}
    guard.finish()


def test_unchanged_file_passes_and_backup_is_deleted(tmp_path):
    env, guard = _guard(tmp_path)
    guard.start()
    assert guard.finish() is None
    assert not guard.backup_path(env).exists()
    assert env.read_bytes() == b"A=1\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == [".env"]


def test_changed_file_is_restored_and_reported_with_the_test_name(tmp_path):
    env, guard = _guard(tmp_path)
    guard.start()
    guard.check_after_test("tests/x.py::ok")
    env.write_bytes(b"A=2\n")
    guard.check_after_test("tests/x.py::culprit")
    message = guard.finish()
    assert env.read_bytes() == b"A=1\n"
    assert not guard.backup_path(env).exists()
    assert str(env) in message and "tests/x.py::culprit" in message
    assert "ok" not in message.replace("tests/x.py::culprit", "")
    assert "A=2" not in message and "A=1" not in message


def test_the_changed_version_is_kept_beside_the_file_not_destroyed(tmp_path):
    env, guard = _guard(tmp_path)
    guard.start()
    env.write_bytes(b"ROTATED=1\n")  # e.g. the developer edited it during the run
    message = guard.finish()
    replaced = tmp_path / f".env.pytest-replaced-{os.getpid()}"
    assert replaced.read_bytes() == b"ROTATED=1\n"
    assert str(replaced) in message
    assert env.read_bytes() == b"A=1\n"


def test_deleted_file_is_restored(tmp_path):
    env, guard = _guard(tmp_path)
    guard.start()
    env.unlink()
    assert guard.finish() is not None
    assert env.read_bytes() == b"A=1\n"


def test_a_file_created_during_the_run_is_reported_and_removed(tmp_path):
    env, guard = _guard(tmp_path)
    created = tmp_path / "missing.env"
    guard.start()
    created.write_bytes(b"NEW=1\n")
    guard.check_after_test("tests/x.py::creator")
    message = guard.finish()
    assert not created.exists()
    assert str(created) in message and "tests/x.py::creator" in message
    kept = tmp_path / f"missing.env.pytest-replaced-{os.getpid()}"
    assert kept.read_bytes() == b"NEW=1\n"


def test_a_crashed_runs_backup_never_overwrites_a_file_that_differs(tmp_path):
    env, guard = _guard(tmp_path, content=b"FIXED_BY_HAND=1\n")
    pid = _dead_pid()
    stale = tmp_path / f".env.pytest-backup-{pid}"
    stale.write_bytes(b"OLD=1\n")
    with pytest.warns(UserWarning, match="NOT restored automatically"):
        guard.start()
    assert env.read_bytes() == b"FIXED_BY_HAND=1\n"
    assert not stale.exists()
    assert (tmp_path / f".env.pytest-recovered-{pid}").read_bytes() == b"OLD=1\n"
    assert guard.snapshots[env] == b"FIXED_BY_HAND=1\n"
    guard.finish()


def test_a_crashed_runs_backup_that_matches_the_file_is_just_deleted(tmp_path):
    env, guard = _guard(tmp_path)
    stale = tmp_path / f".env.pytest-backup-{_dead_pid()}"
    stale.write_bytes(b"A=1\n")
    guard.start()
    assert not stale.exists()
    guard.finish()
    assert sorted(p.name for p in tmp_path.iterdir()) == [".env"]


def test_a_legacy_backup_without_a_pid_is_treated_as_stale(tmp_path):
    env, guard = _guard(tmp_path, content=b"NOW=1\n")
    (tmp_path / ".env.pytest-backup").write_bytes(b"THEN=1\n")
    with pytest.warns(UserWarning):
        guard.start()
    assert env.read_bytes() == b"NOW=1\n"
    assert (tmp_path / ".env.pytest-recovered-0").read_bytes() == b"THEN=1\n"
    guard.finish()


def test_a_concurrent_runs_backup_is_left_alone_and_survives_our_finish(tmp_path):
    env, guard = _guard(tmp_path)
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        theirs = tmp_path / f".env.pytest-backup-{other.pid}"
        theirs.write_bytes(b"THEIRS=1\n")
        guard.start()
        assert env.read_bytes() == b"A=1\n"
        guard.finish()
        assert theirs.read_bytes() == b"THEIRS=1\n"
    finally:
        other.kill()
        other.wait()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
def test_backup_and_replaced_copies_are_owner_only(tmp_path):
    old = os.umask(0o022)
    try:
        env, guard = _guard(tmp_path)
        guard.start()
        assert stat.S_IMODE(guard.backup_path(env).stat().st_mode) == 0o600
        env.write_bytes(b"A=2\n")
        guard.finish()
        replaced = tmp_path / f".env.pytest-replaced-{os.getpid()}"
        assert stat.S_IMODE(replaced.stat().st_mode) == 0o600
    finally:
        os.umask(old)


def test_the_guard_still_sees_files_when_path_exists_is_patched(tmp_path, monkeypatch):
    env, guard = _guard(tmp_path)
    guard.start()
    monkeypatch.setattr(Path, "exists", lambda self, *a, **k: False)  # what the conftest does
    env.write_bytes(b"A=2\n")
    assert guard.changed() == [env]
    monkeypatch.undo()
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
