"""Safety net that keeps a test run from leaving the developer's real ``.env`` files changed.

The prevention fixtures in ``tests/conftest.py`` and ``backend/tests/conftest.py`` stop
tests writing the real files; this is the second line of defence. At session start each
existing env file is snapshotted (bytes kept in memory and in a ``<file>.pytest-backup``
copy, which survives a crashed run); after each test a cheap stat/hash check names the
test that changed it; at session end any changed file is restored and the run is failed.

Contents are never printed: only file names, test ids and hashes' equality are reported.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional

BACKUP_SUFFIX = ".pytest-backup"


@dataclass
class EnvGuard:
    """Snapshot/compare/restore state for a set of env files."""

    paths: List[Path]
    snapshots: Dict[Path, bytes] = field(default_factory=dict)
    leaked_by: Dict[Path, List[str]] = field(default_factory=dict)
    restored: List[Path] = field(default_factory=list)
    active: bool = False

    @staticmethod
    def backup_path(path: Path) -> Path:
        """Path of the on-disk backup copy for ``path``."""
        return path.with_name(path.name + BACKUP_SUFFIX)

    def start(self) -> None:
        """Restore any backup left by a crashed run, then snapshot every existing file."""
        if self.active:
            return
        for path in self.paths:
            backup = self.backup_path(path)
            if os.path.exists(backup):
                path.write_bytes(backup.read_bytes())
                backup.unlink()
            if os.path.exists(path):
                data = path.read_bytes()
                self.snapshots[path] = data
                backup.write_bytes(data)
        self.active = True

    def changed(self) -> List[Path]:
        """Snapshotted files whose bytes now differ from the snapshot (or vanished)."""
        out: List[Path] = []
        for path, data in self.snapshots.items():
            if not os.path.exists(path) or _digest(path.read_bytes()) != _digest(data):
                out.append(path)
        return out

    def check_after_test(self, nodeid: str) -> None:
        """Record ``nodeid`` against every file that differs from its snapshot."""
        for path in self.changed():
            self.leaked_by.setdefault(path, [])
            if nodeid not in self.leaked_by[path]:
                self.leaked_by[path].append(nodeid)

    def finish(self) -> Optional[str]:
        """Restore changed files, delete backups; return a failure message if any changed."""
        if not self.active:
            return None
        for path in self.changed():
            path.write_bytes(self.snapshots[path])
            self.restored.append(path)
        for path in self.snapshots:
            backup = self.backup_path(path)
            if os.path.exists(backup):
                backup.unlink()
        self.active = False
        if not self.restored:
            return None
        lines = ["Tests modified real env file(s); the original bytes were restored:"]
        for path in self.restored:
            tests = self.leaked_by.get(path) or ["(not attributable to a single test)"]
            lines.append(f"  - {path}: changed during {', '.join(tests[:5])}")
        return "\n".join(lines)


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


def recorded_failure() -> Optional[str]:
    """The leak message recorded by ``finish_guard`` (None when clean)."""
    return _FAILURE


def reset_for_tests(paths: Iterable[Path]) -> EnvGuard:
    """Install a fresh guard over ``paths`` (unit tests only)."""
    global _GUARD, _FAILURE
    _GUARD = EnvGuard(list(paths))
    _FAILURE = None
    return _GUARD
