"""BUGS #320: the team_invites table ships in schema.sql, the migration map and on boot."""

import json
from pathlib import Path
from unittest.mock import MagicMock

import backend
import backend.migrations as migrations


def _schema_sql() -> str:
    return (Path(backend.__file__).parent / "schema" / "schema.sql").read_text(encoding="utf-8")


def test_schema_sql_creates_team_invites_with_rls():
    sql = _schema_sql()
    assert "CREATE TABLE IF NOT EXISTS team_invites" in sql
    for column in ("expires_at", "responded_at", "created_at"):
        assert f"{column}" in sql
    assert "TIMESTAMP WITH TIME ZONE NOT NULL" in sql.split("team_invites", 1)[1]
    assert "uq_team_invites_pending" in sql
    assert "ALTER TABLE team_invites" in sql and "ENABLE ROW LEVEL SECURITY" in sql
    # created after teams/users, which it references
    assert sql.index("CREATE TABLE IF NOT EXISTS team_invites") > sql.index(
        "CREATE TABLE IF NOT EXISTS team_members"
    )


def test_schema_mapping_v13_records_team_invites():
    path = Path(migrations.__file__).parent / "schema_mapping.json"
    mapping = json.loads(path.read_text(encoding="utf-8"))
    assert mapping["current_version"] >= 13
    assert "team_invites" in mapping["version_migrations"]["13"]


def test_boot_enables_rls_on_team_invites_for_postgres_only():
    from backend.database import ensure_team_invites_rls

    conn = MagicMock()
    ensure_team_invites_rls(conn, "postgresql", {"team_invites"})
    sql = " ".join(str(c.args[0]) for c in conn.execute.call_args_list)
    assert "ALTER TABLE team_invites ENABLE ROW LEVEL SECURITY" in sql

    conn = MagicMock()
    ensure_team_invites_rls(conn, "sqlite", {"team_invites"})
    conn.execute.assert_not_called()

    conn = MagicMock()
    ensure_team_invites_rls(conn, "postgresql", set())
    conn.execute.assert_not_called()


def test_boot_rls_failure_does_not_stop_startup():
    from backend.database import ensure_team_invites_rls

    conn = MagicMock()
    conn.execute.side_effect = RuntimeError("no privilege")
    ensure_team_invites_rls(conn, "postgresql", {"team_invites"})  # must not raise
    conn.rollback.assert_called_once()
