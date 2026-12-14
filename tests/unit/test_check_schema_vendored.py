"""Bug #239: the vendored schema copy must fail loudly when it drifts from the source."""

import importlib.util
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_schema_vendored.py"
_spec = importlib.util.spec_from_file_location("check_schema_vendored", _SCRIPT)
assert _spec and _spec.loader
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)

SQL = "CREATE TABLE users (\n    id TEXT PRIMARY KEY\n);\n"


def test_in_sync_passes(tmp_path: Path):
    src, copy = tmp_path / "a.sql", tmp_path / "b.sql"
    src.write_text(SQL, encoding="utf-8")
    copy.write_text(SQL, encoding="utf-8")
    assert mod.check(src, copy)[0] == 0


def test_crlf_only_difference_is_not_drift(tmp_path: Path):
    src, copy = tmp_path / "a.sql", tmp_path / "b.sql"
    src.write_bytes(SQL.replace("\n", "\r\n").encode())
    copy.write_text(SQL, encoding="utf-8")
    assert mod.check(src, copy)[0] == 0


def test_stale_copy_fails(tmp_path: Path):
    src, copy = tmp_path / "a.sql", tmp_path / "b.sql"
    src.write_text(SQL.replace("id TEXT", "id TEXT,\n    email TEXT"), encoding="utf-8")
    copy.write_text(SQL, encoding="utf-8")
    code, message = mod.check(src, copy)
    assert code == 1
    assert "out of date" in message


def test_missing_copy_fails(tmp_path: Path):
    src = tmp_path / "a.sql"
    src.write_text(SQL, encoding="utf-8")
    assert mod.check(src, tmp_path / "absent.sql")[0] == 1


def test_no_source_skips_but_passes(tmp_path: Path):
    copy = tmp_path / "b.sql"
    copy.write_text(SQL, encoding="utf-8")
    code, message = mod.check(tmp_path / "absent.sql", copy)
    assert code == 0
    assert message.startswith("SKIP")


def test_real_vendored_copy_is_in_sync():
    code, message = mod.check(mod.AUTHORITATIVE, mod.VENDORED)
    assert code == 0, message
