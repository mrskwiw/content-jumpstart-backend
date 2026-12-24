"""BUGS #337: client 'Save Notes' persists, via PATCH /api/clients/{id} ``notes``.

``clients.notes`` is a new nullable TEXT column: in the model, the provisioning schema
(``backend/schema/schema.sql``, idempotent ``ADD COLUMN IF NOT EXISTS`` for existing
databases), app schema v14 in ``schema_mapping.json`` and the boot-time column add.
"""

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

import backend
import backend.migrations as migrations
from backend.main import app
from backend.models import Client, User
from backend.utils.auth import create_access_token
from tests.fixtures.model_factories import create_test_client

UID = "t19-notes-user"


@pytest.fixture
def api(db_session):
    return TestClient(app)


@pytest.fixture
def owned_client(db_session):
    db_session.add(
        User(
            id=UID,
            email=f"{UID}@example.com",
            hashed_password="x",  # pragma: allowlist secret
            full_name=UID,
            is_active=True,
            email_verified=True,
        )
    )
    db_session.commit()
    row = Client(**create_test_client(name="Notes Client", user_id=UID))
    db_session.add(row)
    db_session.commit()
    return row


def _hdr() -> dict:
    return {"Authorization": f"Bearer {create_access_token(data={'sub': UID})}"}


def test_save_notes_persists_and_survives_reload(api, owned_client, db_session):
    text = "Prefers Tuesday calls.\nAvoid mentioning competitor X."
    r = api.patch(f"/api/clients/{owned_client.id}", json={"notes": text}, headers=_hdr())
    assert r.status_code == 200, r.text
    assert r.json()["notes"] == text

    # "Reload": a fresh GET returns the saved notes.
    r = api.get(f"/api/clients/{owned_client.id}", headers=_hdr())
    assert r.status_code == 200, r.text
    assert r.json()["notes"] == text
    db_session.expire_all()
    assert db_session.get(Client, owned_client.id).notes == text

    # Saving notes alone leaves the rest of the profile untouched.
    assert r.json()["companyName"] == "Notes Client"

    # Clearing the notes persists too.
    r = api.patch(f"/api/clients/{owned_client.id}", json={"notes": ""}, headers=_hdr())
    assert r.status_code == 200, r.text
    assert r.json()["notes"] == ""


def test_notes_have_a_length_cap(api, owned_client):
    r = api.patch(f"/api/clients/{owned_client.id}", json={"notes": "x" * 10_001}, headers=_hdr())
    assert r.status_code == 422


def test_notes_column_is_in_schema_sql_mapping_and_boot_path():
    from backend.database import MEDIA_VISUAL_COLUMNS

    column = Client.__table__.c.notes
    assert column.nullable

    sql = (Path(backend.__file__).parent / "schema" / "schema.sql").read_text(encoding="utf-8")
    block = sql.split("CREATE TABLE IF NOT EXISTS clients (", 1)[1].split(");", 1)[0]
    assert "notes" in block and "TEXT" in block
    assert "ALTER TABLE clients ADD COLUMN IF NOT EXISTS notes TEXT;" in sql

    mapping = json.loads(
        (Path(migrations.__file__).parent / "schema_mapping.json").read_text(encoding="utf-8")
    )
    assert mapping["current_version"] >= 14
    added = {c["name"]: c for c in mapping["version_migrations"]["14"]["clients"]["add_columns"]}
    assert added["notes"]["type"] == "TEXT" and added["notes"]["nullable"] is True

    assert ("clients", "notes", "TEXT") in MEDIA_VISUAL_COLUMNS


def test_boot_adds_notes_to_an_existing_clients_table():
    from backend.database import ensure_media_visual_columns

    conn = MagicMock()
    inspector = MagicMock()
    inspector.get_table_names.return_value = ["clients"]
    inspector.get_columns.return_value = [{"name": "id"}, {"name": "name"}]
    ensure_media_visual_columns(conn, inspector)
    sql = " ".join(str(c.args[0]) for c in conn.execute.call_args_list)
    assert "ALTER TABLE clients ADD COLUMN notes TEXT" in sql


def test_anonymising_a_client_clears_its_notes(owned_client, db_session):
    from backend.services.data_privacy_service import anonymize_client

    owned_client.notes = "Owner's mobile is 555-0100."
    db_session.commit()
    anonymize_client(owned_client.id, db_session)
    db_session.expire_all()
    assert db_session.get(Client, owned_client.id).notes is None
