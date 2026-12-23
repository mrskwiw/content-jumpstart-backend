"""Safety net that keeps a test run from leaving the developer's real ``.env`` files changed.

The prevention fixtures in ``tests/conftest.py`` and ``backend/tests/conftest.py`` stop
tests writing the real files; this is the second line of defence. At session start each
env file's state is snapshotted: its bytes, or the fact that it does not exist. The bytes
are also kept in an owner-only ``<file>.pytest-backup-<pid>`` copy, which survives a
crashed run. After each test a cheap check names the test that changed a file; at
session end any changed file is put back and the run is failed.

Nothing is ever destroyed:

* Before a changed file is put back, its current bytes are saved to an owner-only
  ``<file>.pytest-replaced-<pid>``, so an edit the developer made during the run is kept.
* A backup left by a crashed run is never written over the env file. If the file still
  matches it, the backup is deleted; otherwise it is renamed to
  ``<file>.pytest-recovered-<pid>`` and a warning tells the developer to compare them.
* A backup whose process is still running belongs to a concurrent run and is left alone.

Existence is checked with ``os.path.exists``, never ``Path.exists``: the conftests patch
``Path.exists`` to hide these very files from tests.

Contents are never printed: only file names and test ids are reported.
"""

from __future__ import annotations

import hashlib
import os
import sys
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

BACKUP_SUFFIX = ".pytest-backup"
REPLACED_SUFFIX = ".pytest-replaced"
RECOVERED_SUFFIX = ".pytest-recovered"


@dataclass
class EnvGuard:
    """Snapshot/compare/restore state for a set of env files.

    ``snapshots`` maps each path to its bytes at start, or None when it did not exist.
    """

    paths: List[Path]
    pid: int = field(default_factory=os.getpid)
    snapshots: Dict[Path, Optional[bytes]] = field(default_factory=dict)
    leaked_by: Dict[Path, List[str]] = field(default_factory=dict)
    restored: List[Path] = field(default_factory=list)
    replaced_copies: Dict[Path, Path] = field(default_factory=dict)
    active: bool = False

    def backup_path(self, path: Path) -> Path:
        """Path of this run's on-disk backup copy for ``path``."""
        return _sibling(path, BACKUP_SUFFIX, self.pid)

    def start(self) -> None:
        """Deal with backups left by earlier runs, then snapshot every file's state."""
        if self.active:
            return
        for path in self.paths:
            self._settle_stale_backups(path)
            if os.path.exists(path):
                data = path.read_bytes()
                self.snapshots[path] = data
                _write_private(self.backup_path(path), data)
            else:
                self.snapshots[path] = None
        self.active = True

    def _settle_stale_backups(self, path: Path) -> None:
        """Handle every ``<path>.pytest-backup*`` that isn't this run's own."""
        for backup in sorted(path.parent.glob(path.name + BACKUP_SUFFIX + "*")):
            owner = _owner_pid(backup.name, path.name + BACKUP_SUFFIX)
            if owner == self.pid or (owner is not None and _pid_alive(owner)):
                continue  # ours, or a concurrent run's
            current = path.read_bytes() if os.path.exists(path) else None
            if current == backup.read_bytes():
                backup.unlink()
                continue
            kept = _sibling(path, RECOVERED_SUFFIX, owner if owner is not None else 0)
            os.replace(backup, kept)
            warnings.warn(
                f"A crashed test run left a backup of {path}, and the file differs from it. "
                f"It was NOT restored automatically; the backup is at {kept}. Compare the "
                "two and keep the one you want.",
                stacklevel=2,
            )

    def changed(self) -> List[Path]:
        """Files whose state (bytes, or existence) now differs from the snapshot."""
        out: List[Path] = []
        for path, data in self.snapshots.items():
            exists = os.path.exists(path)
            if data is None:
                if exists:
                    out.append(path)
            elif not exists or _digest(path.read_bytes()) != _digest(data):
                out.append(path)
        return out

    def check_after_test(self, nodeid: str) -> None:
        """Record ``nodeid`` against every file that differs from its snapshot."""
        for path in self.changed():
            self.leaked_by.setdefault(path, [])
            if nodeid not in self.leaked_by[path]:
                self.leaked_by[path].append(nodeid)

    def finish(self) -> Optional[str]:
        """Put changed files back, delete this run's backups; return a failure message."""
        if not self.active:
            return None
        for path in self.changed():
            if os.path.exists(path):
                copy = _sibling(path, REPLACED_SUFFIX, self.pid)
                _write_private(copy, path.read_bytes())
                self.replaced_copies[path] = copy
            original = self.snapshots[path]
            if original is None:
                path.unlink()
            else:
                path.write_bytes(original)
            self.restored.append(path)
        for path in self.snapshots:
            backup = self.backup_path(path)
            if os.path.exists(backup):
                backup.unlink()
        self.active = False
        if not self.restored:
            return None
        lines = ["Tests changed real env file(s); each was put back as it was at the start:"]
        for path in self.restored:
            tests = self.leaked_by.get(path) or ["(not attributable to a single test)"]
            line = f"  - {path}: changed during {', '.join(tests[:5])}"
            if path in self.replaced_copies:
                line += f" (the changed version is saved at {self.replaced_copies[path]})"
            lines.append(line)
        return "\n".join(lines)


def _sibling(path: Path, suffix: str, pid: int) -> Path:
    return path.with_name(f"{path.name}{suffix}-{pid}")


def _owner_pid(name: str, prefix: str) -> Optional[int]:
    """The pid in ``<prefix>-<pid>``; None for a legacy backup without one."""
    tail = name[len(prefix) :]
    if tail.startswith("-") and tail[1:].isdigit():
        return int(tail[1:])
    return None


def _write_private(path: Path, data: bytes) -> None:
    """Write ``data`` to ``path``, readable and writable by the owner only (POSIX 0600)."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    os.chmod(path, 0o600)  # the file may have existed with wider permissions


def _pid_alive(pid: int) -> bool:
    """Whether process ``pid`` is running (never signals it)."""
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def real_env_files(project_root: Path) -> List[Path]:
    """The developer's real env files that tests must never change."""
    return [project_root / "backend" / ".env", project_root / ".env"]


#: Process-wide guard shared by both conftests (one pytest session may load both).
_GUARD: Optional[EnvGuard] = None
_FAILURE: Optional[str] = None


def get_guard(project_root: Path) -> EnvGuard:
    """Return the single shared guard for this pytest process."""
    global _GUARD
    if _GUARD is None:
        _GUARD = EnvGuard(real_env_files(project_root))
    return _GUARD


def finish_guard() -> Optional[str]:
    """Finish the shared guard once; remember any failure message for the session hook."""
    global _FAILURE
    if _GUARD is not None:
        message = _GUARD.finish()
        if message:
            _FAILURE = message
    return _FAILURE
