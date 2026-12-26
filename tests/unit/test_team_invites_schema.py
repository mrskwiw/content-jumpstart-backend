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


# ── fix round 1 (I1, M11) ───────────────────────────────────────────────────────


def test_team_invites_has_last_emailed_at_everywhere():
    """I1: the re-invite throttle column is in the model, schema.sql, v13 and the boot path."""
    from backend.database import MEDIA_VISUAL_COLUMNS
    from backend.models.team import TeamInvite

    column = TeamInvite.__table__.c.last_emailed_at
    assert column.nullable and column.type.timezone

    block = _schema_sql().split("CREATE TABLE IF NOT EXISTS team_invites", 1)[1].split(");", 1)[0]
    assert "last_emailed_at" in block and "TIMESTAMP WITH TIME ZONE" in block

    path = Path(migrations.__file__).parent / "schema_mapping.json"
    v13 = json.loads(path.read_text(encoding="utf-8"))["version_migrations"]["13"]
    added = {c["name"]: c for c in v13["team_invites"]["add_columns"]}
    assert added["last_emailed_at"]["type"] == "TIMESTAMP WITH TIME ZONE"
    assert added["last_emailed_at"]["nullable"] is True

    assert ("team_invites", "last_emailed_at", "TIMESTAMP WITH TIME ZONE") in MEDIA_VISUAL_COLUMNS


def test_boot_adds_last_emailed_at_to_an_existing_team_invites_table():
    from backend.database import ensure_media_visual_columns

    conn = MagicMock()
    inspector = MagicMock()
    inspector.get_table_names.return_value = ["team_invites"]
    inspector.get_columns.return_value = [{"name": "id"}, {"name": "expires_at"}]
    ensure_media_visual_columns(conn, inspector)
    sql = " ".join(str(c.args[0]) for c in conn.execute.call_args_list)
    assert "ALTER TABLE team_invites ADD COLUMN last_emailed_at TIMESTAMP WITH TIME ZONE" in sql


def test_boot_rls_failure_is_logged_as_an_error(caplog):
    import logging

    from backend.database import ensure_team_invites_rls

    conn = MagicMock()
    conn.execute.side_effect = RuntimeError("no privilege")
    with caplog.at_level(logging.ERROR, logger="backend.database"):
        ensure_team_invites_rls(conn, "postgresql", {"team_invites"})
    assert any(
        r.levelno == logging.ERROR and "team_invites" in r.getMessage() for r in caplog.records
    )


def test_boot_enables_rls_on_notification_tables_for_postgres_only():
    from backend.database import ensure_notifications_rls

    tables = {"notifications", "notification_email_outbox", "notification_preferences"}
    conn = MagicMock()
    ensure_notifications_rls(conn, "postgresql", tables)
    sql = " ".join(str(c.args[0]) for c in conn.execute.call_args_list)
    for t in tables:
        assert f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY" in sql

    conn = MagicMock()
    ensure_notifications_rls(conn, "sqlite", tables)
    conn.execute.assert_not_called()

    conn = MagicMock()
    ensure_notifications_rls(conn, "postgresql", set())
    conn.execute.assert_not_called()


def test_notifications_rls_failure_does_not_stop_startup():
    from backend.database import ensure_notifications_rls

    conn = MagicMock()
    conn.execute.side_effect = RuntimeError("no privilege")
    ensure_notifications_rls(conn, "postgresql", {"notifications"})  # must not raise
    conn.rollback.assert_called()
