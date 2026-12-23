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


def _one(tmp_path, pattern):
    """The single file in ``tmp_path`` matching ``pattern``."""
    found = sorted(tmp_path.glob(pattern))
    assert len(found) == 1, found
    return found[0]


def _dead_pid() -> int:
    """The pid of a process that has already exited."""
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def test_start_snapshots_and_writes_backup(tmp_path):
    env, guard = _guard(tmp_path)
    guard.start()
    assert guard.backup_path(env).read_bytes() == b"A=1\n"
    assert guard.backup_path(env).name.startswith(f".env.pytest-backup-{os.getpid()}-")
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
    replaced = _one(tmp_path, ".env.pytest-replaced-*")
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
    assert _one(tmp_path, "missing.env.pytest-replaced-*").read_bytes() == b"NEW=1\n"


def test_a_crashed_runs_backup_never_overwrites_a_file_that_differs(tmp_path):
    env, guard = _guard(tmp_path, content=b"FIXED_BY_HAND=1\n")
    pid = _dead_pid()
    stale = tmp_path / f".env.pytest-backup-{pid}-0123456789ab"
    stale.write_bytes(b"OLD=1\n")
    with pytest.warns(UserWarning, match="NOT restored automatically"):
        guard.start()
    assert env.read_bytes() == b"FIXED_BY_HAND=1\n"
    assert not stale.exists()
    assert _one(tmp_path, ".env.pytest-recovered-*").read_bytes() == b"OLD=1\n"
    assert guard.snapshots[env] == b"FIXED_BY_HAND=1\n"
    guard.finish()


def test_a_crashed_runs_backup_that_matches_the_file_is_just_deleted(tmp_path):
    env, guard = _guard(tmp_path)
    stale = tmp_path / f".env.pytest-backup-{_dead_pid()}-0123456789ab"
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
    assert _one(tmp_path, ".env.pytest-recovered-*").read_bytes() == b"THEN=1\n"
    guard.finish()


def test_a_concurrent_runs_backup_is_left_alone_and_becomes_the_shared_baseline(tmp_path):
    # the other run started with ORIGINAL; one of its tests already changed the file
    env, guard = _guard(tmp_path, content=b"LEAKED=1\n")
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        theirs = tmp_path / f".env.pytest-backup-{other.pid}-0123456789ab"
        theirs.write_bytes(b"ORIGINAL=1\n")
        guard.start()
        assert guard.snapshots[env] == b"ORIGINAL=1\n"
        guard.finish()
        assert theirs.read_bytes() == b"ORIGINAL=1\n"
        assert env.read_bytes() == b"ORIGINAL=1\n"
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
        replaced = _one(tmp_path, ".env.pytest-replaced-*")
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


def test_two_overlapping_guard_lifecycles_end_with_the_original(tmp_path):
    env = tmp_path / ".env"
    env.write_bytes(b"X=1\n")
    # both sessions live in this process, so the first gets another (live) pid
    first = envguard.EnvGuard([env], identity="999999-0123456789ab")
    first.start()
    env.write_bytes(b"Y=1\n")  # a test of the first session leaks
    second = envguard.EnvGuard([env])
    real_alive = envguard._pid_alive
    envguard._pid_alive = lambda pid: True
    try:
        second.start()
    finally:
        envguard._pid_alive = real_alive
    assert second.snapshots[env] == b"X=1\n"
    first.finish()
    second.finish()
    assert env.read_bytes() == b"X=1\n"


def test_a_reused_pid_never_truncates_or_deletes_the_crash_backup(tmp_path):
    env, guard = _guard(tmp_path, content=b"NOW=1\n")
    crashed = tmp_path / f".env.pytest-backup-{os.getpid()}-0123456789ab"  # same pid
    crashed.write_bytes(b"BEFORE_CRASH=1\n")
    with pytest.warns(UserWarning):
        guard.start()
    guard.finish()
    assert _one(tmp_path, ".env.pytest-recovered-*").read_bytes() == b"BEFORE_CRASH=1\n"


def test_a_reused_pid_with_a_missing_env_keeps_the_crash_backup(tmp_path):
    env = tmp_path / ".env"
    crashed = tmp_path / f".env.pytest-backup-{os.getpid()}-0123456789ab"
    crashed.write_bytes(b"BEFORE_CRASH=1\n")
    guard = envguard.EnvGuard([env])
    with pytest.warns(UserWarning):
        guard.start()
    guard.finish()
    assert _one(tmp_path, ".env.pytest-recovered-*").read_bytes() == b"BEFORE_CRASH=1\n"


def test_unrelated_files_with_the_backup_prefix_are_left_alone(tmp_path):
    env, guard = _guard(tmp_path, content=b"NOW=1\n")
    mine = tmp_path / ".env.pytest-backup.old"
    mine.write_bytes(b"KEEP=1\n")
    guard.start()
    guard.finish()
    assert mine.read_bytes() == b"KEEP=1\n"


def test_recoveries_never_overwrite_each_other(tmp_path):
    env, guard = _guard(tmp_path, content=b"NOW=1\n")
    (tmp_path / ".env.pytest-backup").write_bytes(b"LEGACY=1\n")
    (tmp_path / f".env.pytest-backup-{_dead_pid()}-0123456789ab").write_bytes(b"CRASH=1\n")
    with pytest.warns(UserWarning):
        guard.start()
    guard.finish()
    kept = sorted(p.read_bytes() for p in tmp_path.glob(".env.pytest-recovered-*"))
    assert kept == [b"CRASH=1\n", b"LEGACY=1\n"]


def test_a_save_during_teardown_is_kept_and_reported(tmp_path, monkeypatch):
    env, guard = _guard(tmp_path)
    guard.start()
    env.write_bytes(b"EDIT=1\n")
    real_replace = os.replace

    def replace_then_editor_saves(src, dst):
        real_replace(src, dst)
        if Path(src) == env:
            env.write_bytes(b"NEWER=1\n")

    monkeypatch.setattr(envguard.os, "replace", replace_then_editor_saves)
    message = guard.finish()
    assert env.read_bytes() == b"NEWER=1\n"
    assert _one(tmp_path, ".env.pytest-replaced-*").read_bytes() == b"EDIT=1\n"
    assert "NOT restored" in message


def test_short_writes_still_write_every_byte(tmp_path, monkeypatch):
    real_write = os.write
    monkeypatch.setattr(envguard.os, "write", lambda fd, data: real_write(fd, bytes(data[:2])))
    env, guard = _guard(tmp_path, content=b"LONGER_VALUE=12345\n")
    guard.start()
    assert guard.backup_path(env).read_bytes() == b"LONGER_VALUE=12345\n"
    env.write_bytes(b"X\n")
    guard.finish()
    assert env.read_bytes() == b"LONGER_VALUE=12345\n"
