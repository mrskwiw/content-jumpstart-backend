"""Safety net that keeps a test run from leaving the developer's real ``.env`` files changed.

The prevention fixtures in ``tests/conftest.py`` and ``backend/tests/conftest.py`` stop
tests writing the real files; this is the second line of defence. At session start each
env file's state is snapshotted: its bytes, or the fact that it does not exist. The bytes
are also kept in an owner-only ``<file>.pytest-backup-<pid>-<token>`` copy, which survives
a crashed run (the random token makes the name unique even when a pid is reused). After
each test a cheap check names the test that changed a file; at session end any changed
file is put back and the run is failed.

Nothing is ever destroyed:

* A changed file is first *moved* (atomically) to ``<file>.pytest-replaced-<pid>-<token>``,
  so an edit made during the run is kept; the original is then re-created only if the
  path is still free. If something re-created the file in between, that version is left
  in place and the conflict is reported.
* A backup left by a crashed run is never written over the env file. If the file still
  matches it, the backup is deleted; otherwise it is moved to a fresh
  ``<file>.pytest-recovered-<pid>-<token>`` and a warning tells the developer to compare.
* A backup whose process is still running belongs to a concurrent run: this run takes
  that backup's bytes as its own baseline, so overlapping runs agree on the original
  even if a test of the first run already changed the file.
* Only the exact legacy ``<file>.pytest-backup`` and the ``-<pid>-<token>`` names are
  touched; any other file that merely starts with that prefix is left alone.
* A session deletes only backup files it created itself.

Existence is checked with ``os.path.exists``, never ``Path.exists``: the conftests patch
``Path.exists`` to hide these very files from tests.

Contents are never printed: only file names and test ids are reported.
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
import uuid
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

BACKUP_SUFFIX = ".pytest-backup"
REPLACED_SUFFIX = ".pytest-replaced"
RECOVERED_SUFFIX = ".pytest-recovered"

_IDENTITY = re.compile(r"-(\d+)-([0-9a-f]{12})")


def _new_identity() -> str:
    return f"{os.getpid()}-{uuid.uuid4().hex[:12]}"


@dataclass
class EnvGuard:
    """Snapshot/compare/restore state for a set of env files.

    ``snapshots`` maps each path to its bytes at start, or None when it did not exist.
    """

    paths: List[Path]
    identity: str = field(default_factory=_new_identity)
    snapshots: Dict[Path, Optional[bytes]] = field(default_factory=dict)
    leaked_by: Dict[Path, List[str]] = field(default_factory=dict)
    restored: List[Path] = field(default_factory=list)
    replaced_copies: Dict[Path, Path] = field(default_factory=dict)
    conflicts: List[Path] = field(default_factory=list)
    created: List[Path] = field(default_factory=list)
    active: bool = False

    def backup_path(self, path: Path) -> Path:
        """Path of this session's on-disk backup copy for ``path``."""
        return path.with_name(f"{path.name}{BACKUP_SUFFIX}-{self.identity}")

    def start(self) -> None:
        """Deal with backups left by other runs, then snapshot every file's state."""
        if self.active:
            return
        for path in self.paths:
            baseline = self._settle_other_backups(path)
            if baseline is None and os.path.exists(path):
                baseline = path.read_bytes()
            self.snapshots[path] = baseline
            if baseline is not None:
                backup = self.backup_path(path)
                _write_private(backup, baseline, exclusive=True)
                self.created.append(backup)
        self.active = True

    def _settle_other_backups(self, path: Path) -> Optional[bytes]:
        """Handle backups of ``path`` left by other sessions.

        Returns the bytes of a live concurrent session's backup (the shared baseline), or
        None when there is none.
        """
        shared: Optional[bytes] = None
        prefix = path.name + BACKUP_SUFFIX
        for backup in sorted(path.parent.glob(prefix + "*")):
            tail = backup.name[len(prefix) :]
            match = _IDENTITY.fullmatch(tail)
            if tail != "" and match is None:
                continue  # not a backup of ours (e.g. a hand-made .pytest-backup.old)
            if match is not None and tail[1:] == self.identity:
                continue
            owner = int(match.group(1)) if match is not None else None
            if owner is not None and owner != os.getpid() and _pid_alive(owner):
                shared = backup.read_bytes() if shared is None else shared
                continue
            current = path.read_bytes() if os.path.exists(path) else None
            if current == backup.read_bytes():
                backup.unlink()
                continue
            kept = self._fresh_name(path, RECOVERED_SUFFIX)
            os.replace(backup, kept)
            warnings.warn(
                f"A crashed test run left a backup of {path}, and the file differs from it. "
                f"It was NOT restored automatically; the backup is at {kept}. Compare the "
                "two and keep the one you want.",
                stacklevel=2,
            )
        return shared

    def _fresh_name(self, path: Path, suffix: str) -> Path:
        """A ``<path><suffix>-<identity>[-n]`` name that does not exist yet."""
        candidate = path.with_name(f"{path.name}{suffix}-{self.identity}")
        n = 1
        while os.path.exists(candidate):
            candidate = path.with_name(f"{path.name}{suffix}-{self.identity}-{n}")
            n += 1
        return candidate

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
        """Put changed files back, delete this session's backups; return a failure message."""
        if not self.active:
            return None
        for path in self.changed():
            if os.path.exists(path):
                copy = self._fresh_name(path, REPLACED_SUFFIX)
                os.replace(path, copy)  # atomic: no later save can be lost
                self.replaced_copies[path] = copy
            original = self.snapshots[path]
            if original is not None:
                try:
                    _write_private(path, original, exclusive=True)
                except FileExistsError:
                    self.conflicts.append(path)  # re-created meanwhile: keep that one
            self.restored.append(path)
        for backup in self.created:
            if os.path.exists(backup):
                backup.unlink()
        self.created.clear()
        self.active = False
        if not self.restored:
            return None
        lines = ["Tests changed real env file(s); each was put back as it was at the start:"]
        for path in self.restored:
            tests = self.leaked_by.get(path) or ["(not attributable to a single test)"]
            line = f"  - {path}: changed during {', '.join(tests[:5])}"
            if path in self.replaced_copies:
                line += f" (the changed version is saved at {self.replaced_copies[path]})"
            if path in self.conflicts:
                line += (
                    "; NOT restored: the file was re-created while restoring, so that"
                    " version was kept"
                )
            lines.append(line)
        return "\n".join(lines)


def _write_private(path: Path, data: bytes, *, exclusive: bool = False) -> None:
    """Write all of ``data`` to ``path``, owner-only (POSIX 0600).

    ``exclusive`` refuses (FileExistsError) when ``path`` already exists. Short writes
    are retried until every byte is written.
    """
    flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_BINARY", 0)
    flags |= os.O_EXCL if exclusive else os.O_TRUNC
    fd = os.open(path, flags, 0o600)
    try:
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError(f"could not write {path}")
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)
    os.chmod(path, 0o600)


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
