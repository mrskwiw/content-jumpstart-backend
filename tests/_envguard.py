"""Safety net that keeps a test run from leaving the developer's real ``.env`` files changed.

The prevention fixtures in ``tests/conftest.py`` and ``backend/tests/conftest.py`` stop
tests writing the real files; this is the second line of defence. At session start each
env file's state is snapshotted: its bytes, or the fact that it does not exist. That state
is also published on disk as ``<file>.pytest-backup-<pid>-<token>`` (an owner-only copy of
the bytes, or an empty ``...-<token>.absent`` marker), which survives a crashed run; the
random token keeps the name unique when a pid is reused. After each test a cheap check
names the test that changed a file; at session end any changed file is put back and the
run is failed.

Rules, all aimed at never destroying a version of the file:

* A changed file is first *moved* (atomically) to an owner-only
  ``<file>.pytest-replaced-<pid>-<token>``, so an edit made during the run is kept; the
  original is then re-created only if the path is still free. If something re-created
  the file in between, that version stays, this session's backup is kept as a
  ``.pytest-recovered-*`` copy, and the conflict is reported.
* Backups are written under a private temporary name and published with one rename, so
  no other session can see a half-written backup.
* A backup left by a crashed run is never written over the env file. If the file still
  matches it, the backup is deleted; otherwise it is moved to a fresh
  ``<file>.pytest-recovered-...`` and a warning tells the developer to compare.
* If another live session already guards a file, this session leaves that file alone
  (it neither snapshots nor restores it) and warns: one restorer per file, and another
  session's bytes are never adopted, which could resurrect stale data if a pid had been
  reused by an unrelated process.
* Only the exact legacy ``<file>.pytest-backup``, the previous ``-<pid>`` form and the
  ``-<pid>-<token>[.absent]`` names are touched; any other file that merely starts with
  that prefix is left alone. A session deletes only files it created itself.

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
from typing import Dict, List, Optional, Set

BACKUP_SUFFIX = ".pytest-backup"
REPLACED_SUFFIX = ".pytest-replaced"
RECOVERED_SUFFIX = ".pytest-recovered"
TEMP_SUFFIX = ".pytest-tmp"
ABSENT_MARK = ".absent"

#: ``-<pid>`` (previous revision) or ``-<pid>-<token>``, optionally ``.absent``.
_BACKUP_TAIL = re.compile(r"-(\d+)(?:-([0-9a-f]{12}))?(\.absent)?")


def _new_identity() -> str:
    return f"{os.getpid()}-{uuid.uuid4().hex[:12]}"


@dataclass
class EnvGuard:
    """Snapshot/compare/restore state for a set of env files.

    ``snapshots`` maps each guarded path to its bytes at start, or None when it did not
    exist. Paths another live session guards are in ``passive`` and are not snapshotted.
    """

    paths: List[Path]
    identity: str = field(default_factory=_new_identity)
    snapshots: Dict[Path, Optional[bytes]] = field(default_factory=dict)
    passive: Set[Path] = field(default_factory=set)
    leaked_by: Dict[Path, List[str]] = field(default_factory=dict)
    restored: List[Path] = field(default_factory=list)
    replaced_copies: Dict[Path, Path] = field(default_factory=dict)
    conflicts: Dict[Path, Path] = field(default_factory=dict)
    created: Dict[Path, Path] = field(default_factory=dict)
    active: bool = False

    def backup_path(self, path: Path) -> Path:
        """Path of this session's on-disk backup copy for ``path`` (when it exists)."""
        return path.with_name(f"{path.name}{BACKUP_SUFFIX}-{self.identity}")

    def start(self) -> None:
        """Deal with backups left by other runs, then snapshot every guarded file."""
        if self.active:
            return
        for path in self.paths:
            if self._settle_other_backups(path):
                self.passive.add(path)
                warnings.warn(
                    f"Another test run is guarding {path}; this run will not check or "
                    "restore it.",
                    stacklevel=2,
                )
                continue
            if os.path.exists(path):
                data = path.read_bytes()
                self.snapshots[path] = data
                self.created[path] = _publish_private(
                    self.backup_path(path), data, self._fresh_name(path, TEMP_SUFFIX)
                )
            else:
                self.snapshots[path] = None
                marker = self.backup_path(path).with_name(self.backup_path(path).name + ABSENT_MARK)
                self.created[path] = _publish_private(
                    marker, b"", self._fresh_name(path, TEMP_SUFFIX)
                )
        self.active = True

    def _settle_other_backups(self, path: Path) -> bool:
        """Handle backups of ``path`` left by other sessions; True if one is live."""
        live = False
        prefix = path.name + BACKUP_SUFFIX
        for backup in sorted(path.parent.glob(prefix + "*")):
            tail = backup.name[len(prefix) :]
            match = _BACKUP_TAIL.fullmatch(tail)
            if tail != "" and match is None:
                continue  # not a backup of ours (e.g. a hand-made .pytest-backup.old)
            if match is not None and f"{match.group(1)}-{match.group(2)}" == self.identity:
                continue
            owner = int(match.group(1)) if match is not None else None
            if owner is not None and owner != os.getpid() and _pid_alive(owner):
                live = True  # another session guards it (or a reused pid: leave it alone)
                continue
            absent_marker = match is not None and match.group(3) is not None
            current = path.read_bytes() if os.path.exists(path) else None
            if absent_marker:
                backup.unlink()
                if current is not None:
                    warnings.warn(
                        f"A crashed test run started without {path}, which exists now. "
                        "Check that no test created it.",
                        stacklevel=2,
                    )
                continue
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
        return live

    def _fresh_name(self, path: Path, suffix: str) -> Path:
        """A ``<path><suffix>-<identity>[-n]`` name that does not exist yet."""
        candidate = path.with_name(f"{path.name}{suffix}-{self.identity}")
        n = 1
        while os.path.exists(candidate):
            candidate = path.with_name(f"{path.name}{suffix}-{self.identity}-{n}")
            n += 1
        return candidate

    def changed(self) -> List[Path]:
        """Guarded files whose state (bytes, or existence) now differs from the snapshot."""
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
                os.chmod(copy, 0o600)
                self.replaced_copies[path] = copy
            original = self.snapshots[path]
            if original is not None:
                try:
                    _write_private(path, original, exclusive=True)
                except FileExistsError:
                    # Re-created meanwhile: keep that version, and keep the original too.
                    kept = self._fresh_name(path, RECOVERED_SUFFIX)
                    os.replace(self.created.pop(path), kept)
                    self.conflicts[path] = kept
            self.restored.append(path)
        for own in self.created.values():
            if os.path.exists(own):
                os.unlink(own)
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
                    f" version was kept and the original is at {self.conflicts[path]}"
                )
            lines.append(line)
        return "\n".join(lines)


def _publish_private(target: Path, data: bytes, temp: Path) -> Path:
    """Write ``data`` owner-only under ``temp``, then rename it to ``target`` in one step."""
    _write_private(temp, data, exclusive=True)
    os.replace(temp, target)
    return target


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
