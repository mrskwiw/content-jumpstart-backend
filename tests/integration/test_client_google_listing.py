"""BUGS #359: an operator confirms the client's own Google listing.

The Business Report reads reviews only from the listing confirmed here. Endpoints:

- GET    /api/clients/{id}/google-listing/candidates  ranked Maps listings to choose from
- PUT    /api/clients/{id}/google-listing             save one, or "no_listing"
- DELETE /api/clients/{id}/google-listing             forget it

Stored in six nullable ``clients.google_*`` columns (app schema v15, provisioning
schema v7), added on boot to existing tables and cleared by client anonymisation.
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict
from unittest.mock import MagicMock, Mock, patch

import pytest
from fastapi.testclient import TestClient

import backend
import backend.migrations as migrations
from backend.main import app
from backend.models import Client, User
from backend.utils.auth import create_access_token
from src.research.business_report import LISTING_FOR_ANOTHER_SUBJECT, NO_LISTING_CONFIRMED
from src.utils.google_maps_search import GoogleMapsPlace
from tests.fixtures.model_factories import create_test_client

UID = "t359-listing-user"
OTHER = "t359-other-user"
COLUMNS = (
    "google_place_id",
    "google_listing_name",
    "google_listing_address",
    "google_listing_status",
    "google_listing_confirmed_at",
    "google_listing_confirmed_by",
    "google_listing_subject",
)

NORTHWIND = GoogleMapsPlace(
    place_id="ChIJ-northwind",
    name="QA1227 Northwind Bakery",
    address="900 E 6th St, Austin, TX 78702",
    rating=4.6,
    reviews_count=12,
    category="Bakery",
)
UPPER_CRUST = GoogleMapsPlace(
    place_id="ChIJ-upper-crust",
    name="Upper Crust Bakery",
    address="4508 Burnet Rd, Austin, TX 78756",
    rating=4.7,
    reviews_count=1530,
)


def _user(uid: str) -> User:
    return User(
        id=uid,
        email=f"{uid}@example.com",
        hashed_password="x",  # pragma: allowlist secret
        full_name=uid,
        is_active=True,
        email_verified=True,
    )


@pytest.fixture
def api(db_session):
    return TestClient(app)


@pytest.fixture
def owned_client(db_session):
    db_session.add(_user(UID))
    db_session.add(_user(OTHER))
    db_session.commit()
    row = Client(
        **create_test_client(name="QA1227 Northwind Bakery", user_id=UID, location="Austin, TX")
    )
    db_session.add(row)
    db_session.commit()
    return row


def _hdr(uid: str = UID) -> dict:
    return {"Authorization": f"Bearer {create_access_token(data={'sub': uid})}"}


def _maps(places=None, error: Exception | None = None) -> Mock:
    maps = Mock()
    if error is not None:
        maps.search_local_businesses.side_effect = error
    else:
        maps.search_local_businesses.return_value = places or []
    return maps


def _candidates(api, client_id: str, maps: Mock, **params: str):
    with patch("src.research.business_report.get_google_maps_client", return_value=maps):
        return api.get(
            f"/api/clients/{client_id}/google-listing/candidates", params=params, headers=_hdr()
        )


# ── Candidates ───────────────────────────────────────────────────────────────


def test_candidates_default_to_the_profile_and_rank_the_clients_own_first(api, owned_client):
    maps = _maps([UPPER_CRUST, NORTHWIND])
    r = _candidates(api, owned_client.id, maps)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["queryName"] == "QA1227 Northwind Bakery"
    assert body["queryLocation"] == "Austin, TX"
    assert [c["placeId"] for c in body["candidates"]] == ["ChIJ-northwind", "ChIJ-upper-crust"]
    first = body["candidates"][0]
    assert first == {
        "placeId": "ChIJ-northwind",
        "name": "QA1227 Northwind Bakery",
        "address": "900 E 6th St, Austin, TX 78702",
        "website": None,
        "rating": 4.6,
        "reviewsCount": 12,
        "category": "Bakery",
        "suggested": True,
    }
    assert body["candidates"][1]["suggested"] is False
    query, location = maps.search_local_businesses.call_args.args
    assert query == "QA1227 Northwind Bakery Austin, TX" and location == "Austin, TX"


def test_candidates_never_suggest_another_business(api, owned_client):
    r = _candidates(api, owned_client.id, _maps([UPPER_CRUST]))
    assert r.status_code == 200, r.text
    assert [c["suggested"] for c in r.json()["candidates"]] == [False]


def test_candidates_accept_an_edited_name_and_location(api, owned_client):
    maps = _maps([])
    r = _candidates(api, owned_client.id, maps, name="Northwind", location="Round Rock, TX")
    assert r.status_code == 200, r.text
    assert r.json() == {
        "queryName": "Northwind",
        "queryLocation": "Round Rock, TX",
        "candidates": [],
    }


def test_candidates_need_a_location(api, owned_client, db_session):
    owned_client.location = None
    db_session.commit()
    maps = _maps([NORTHWIND])
    r = _candidates(api, owned_client.id, maps)
    assert r.status_code == 400
    assert "location" in r.json()["detail"]
    maps.search_local_businesses.assert_not_called()


@pytest.mark.parametrize(
    "error, code",
    [
        (RuntimeError("No SerpAPI key configured"), 503),
        (RuntimeError("Google Maps search failed: timeout"), 502),
    ],
)
def test_candidate_search_failures_are_explained(api, owned_client, error, code):
    r = _candidates(api, owned_client.id, _maps(error=error))
    assert r.status_code == code
    assert "Google Maps search" in r.json()["detail"]


# ── Save / clear ─────────────────────────────────────────────────────────────


# The subject the picker searched for: the client's profile (owned_client).
SUBJECT = {"forName": "QA1227 Northwind Bakery", "forLocation": "Austin, TX"}


def _put(api, client_id: str, body: Dict[str, Any], uid: str = UID, subject=SUBJECT):
    """PUT a listing, sending the searched subject the way the picker does."""
    return api.put(
        f"/api/clients/{client_id}/google-listing",
        json={**subject, **body},
        headers=_hdr(uid),
    )


def test_new_client_has_no_confirmed_listing(api, owned_client):
    r = api.get(f"/api/clients/{owned_client.id}", headers=_hdr())
    assert r.status_code == 200, r.text
    assert r.json()["googleListing"] is None


def test_confirming_a_listing_persists_and_survives_reload(api, owned_client, db_session):
    r = _put(
        api,
        owned_client.id,
        {
            "status": "confirmed",
            "placeId": " ChIJ-northwind ",
            "name": "QA1227 Northwind Bakery",
            "address": "900 E 6th St, Austin, TX 78702",
        },
    )
    assert r.status_code == 200, r.text
    listing = r.json()["googleListing"]
    assert listing["status"] == "confirmed"
    assert listing["placeId"] == "ChIJ-northwind"
    assert listing["name"] == "QA1227 Northwind Bakery"
    assert listing["address"] == "900 E 6th St, Austin, TX 78702"
    assert datetime.fromisoformat(listing["confirmedAt"]).tzinfo is not None

    r = api.get(f"/api/clients/{owned_client.id}", headers=_hdr())
    assert r.json()["googleListing"]["placeId"] == "ChIJ-northwind"
    db_session.expire_all()
    row = db_session.get(Client, owned_client.id)
    assert row.google_listing_confirmed_by == UID
    assert row.google_place_id == "ChIJ-northwind"


def test_no_listing_answer_clears_any_earlier_listing(api, owned_client, db_session):
    _put(api, owned_client.id, {"status": "confirmed", "placeId": "ChIJ-northwind", "name": "N"})
    r = _put(api, owned_client.id, {"status": "no_listing"})
    assert r.status_code == 200, r.text
    listing = r.json()["googleListing"]
    assert listing["status"] == "no_listing"
    assert listing["placeId"] is None and listing["name"] is None and listing["address"] is None
    db_session.expire_all()
    assert db_session.get(Client, owned_client.id).google_place_id is None


@pytest.mark.parametrize(
    "body",
    [
        {"status": "confirmed"},
        {"status": "confirmed", "placeId": ""},
        {"status": "no_listing", "placeId": "ChIJ-x"},
        {"status": "maybe", "placeId": "ChIJ-x"},
        {"status": "confirmed", "placeId": "ChIJ-x", "reviews": 5},
        {"status": "confirmed", "placeId": "x" * 256},
        {"status": "confirmed", "placeId": "ChIJ-x", "address": "x" * 501},
    ],
)
def test_invalid_listing_bodies_are_rejected(api, owned_client, body):
    assert _put(api, owned_client.id, body).status_code == 422


def test_clearing_forgets_the_listing(api, owned_client, db_session):
    _put(api, owned_client.id, {"status": "confirmed", "placeId": "ChIJ-northwind"})
    r = api.delete(f"/api/clients/{owned_client.id}/google-listing", headers=_hdr())
    assert r.status_code == 200, r.text
    assert r.json()["googleListing"] is None
    db_session.expire_all()
    row = db_session.get(Client, owned_client.id)
    assert all(getattr(row, column) is None for column in COLUMNS)


def test_listing_changes_are_audit_logged(api, owned_client):
    with patch("backend.routers.clients.log_action") as log:
        _put(api, owned_client.id, {"status": "confirmed", "placeId": "ChIJ-n", "name": "N"})
        _put(api, owned_client.id, {"status": "no_listing"})
        api.delete(f"/api/clients/{owned_client.id}/google-listing", headers=_hdr())
    actions = [c.kwargs["action"] for c in log.call_args_list]
    assert actions == [
        "Confirmed Google listing: N",
        "Confirmed client has no Google listing",
        "Cleared Google listing",
    ]


def test_profile_patch_cannot_set_the_listing(api, owned_client, db_session):
    r = api.patch(
        f"/api/clients/{owned_client.id}",
        json={"googleListing": {"status": "confirmed", "placeId": "ChIJ-x"}},
        headers=_hdr(),
    )
    assert r.status_code in (200, 422)
    db_session.expire_all()
    assert db_session.get(Client, owned_client.id).google_place_id is None


# ── Ownership ────────────────────────────────────────────────────────────────


def test_another_user_cannot_see_or_change_the_listing(api, owned_client):
    base = f"/api/clients/{owned_client.id}/google-listing"
    maps = _maps([NORTHWIND])
    with patch("src.research.business_report.get_google_maps_client", return_value=maps):
        r = api.get(f"{base}/candidates", headers=_hdr(OTHER))
    assert r.status_code in (403, 404)
    maps.search_local_businesses.assert_not_called()
    assert _put(api, owned_client.id, {"status": "no_listing"}, uid=OTHER).status_code in (403, 404)
    assert api.delete(base, headers=_hdr(OTHER)).status_code in (403, 404)


def test_endpoints_require_authentication(api, owned_client):
    base = f"/api/clients/{owned_client.id}/google-listing"
    assert api.get(f"{base}/candidates").status_code == 401
    assert api.put(base, json={"status": "no_listing"}).status_code in (401, 403)
    assert api.delete(base).status_code in (401, 403)


# ── Schema and data lifecycle ────────────────────────────────────────────────


def test_columns_are_in_schema_sql_mapping_and_boot_path():
    from backend.database import MEDIA_VISUAL_COLUMNS

    for column in COLUMNS:
        assert Client.__table__.c[column].nullable

    sql = (Path(backend.__file__).parent / "schema" / "schema.sql").read_text(encoding="utf-8")
    block = sql.split("CREATE TABLE IF NOT EXISTS clients (", 1)[1].split(");", 1)[0]
    for column in COLUMNS:
        assert column in block
        assert f"ALTER TABLE clients ADD COLUMN IF NOT EXISTS {column} " in sql
    assert "(7) ON CONFLICT DO NOTHING" in sql

    mapping = json.loads(
        (Path(migrations.__file__).parent / "schema_mapping.json").read_text(encoding="utf-8")
    )
    assert mapping["current_version"] >= 15
    added = {c["name"] for c in mapping["version_migrations"]["15"]["clients"]["add_columns"]}
    assert added == set(COLUMNS)

    booted = {column for table, column, _ in MEDIA_VISUAL_COLUMNS if table == "clients"}
    assert set(COLUMNS) <= booted


def test_boot_adds_the_listing_columns_to_an_existing_clients_table():
    from backend.database import ensure_media_visual_columns

    conn = MagicMock()
    inspector = MagicMock()
    inspector.get_table_names.return_value = ["clients"]
    inspector.get_columns.return_value = [{"name": "id"}, {"name": "name"}]
    ensure_media_visual_columns(conn, inspector)
    sql = " ".join(str(c.args[0]) for c in conn.execute.call_args_list)
    assert "ALTER TABLE clients ADD COLUMN google_place_id VARCHAR(255)" in sql
    assert (
        "ALTER TABLE clients ADD COLUMN google_listing_confirmed_at TIMESTAMP WITH TIME ZONE" in sql
    )


def test_anonymising_a_client_clears_its_listing(api, owned_client, db_session):
    from backend.services.data_privacy_service import anonymize_client

    _put(
        api,
        owned_client.id,
        {"status": "confirmed", "placeId": "ChIJ-n", "name": "N", "address": "A"},
    )
    anonymize_client(owned_client.id, db_session)
    db_session.expire_all()
    row = db_session.get(Client, owned_client.id)
    assert all(getattr(row, column) is None for column in COLUMNS)


# ── Codex review of e19e6549 ─────────────────────────────────────────────────


def test_candidates_use_the_serpapi_key_saved_in_settings(api, owned_client, monkeypatch):
    """A key stored only in Settings (no env var) still powers the lookup."""
    import src.utils.google_maps_search as gms
    from src.utils.web_search import WebSearchClient

    monkeypatch.delenv("SERPAPI_API_KEY", raising=False)
    monkeypatch.setattr(gms, "_default_client", None)
    settings_client = WebSearchClient(provider="stub", provider_keys={"serpapi": "settings-key"})
    response = Mock()
    response.json.return_value = {
        "local_results": [{"place_id": "ChIJ-n", "title": "QA1227 Northwind Bakery"}]
    }
    with (
        patch(
            "backend.services.web_search_factory.get_instance_search_client",
            return_value=settings_client,
        ),
        patch("requests.get", return_value=response) as http,
    ):
        r = api.get(f"/api/clients/{owned_client.id}/google-listing/candidates", headers=_hdr())
    assert r.status_code == 200, r.text
    assert http.call_args.kwargs["params"]["api_key"] == "settings-key"  # pragma: allowlist secret
    assert r.json()["candidates"][0]["placeId"] == "ChIJ-n"


def test_candidates_without_any_serpapi_key_say_search_is_not_configured(
    api, owned_client, monkeypatch
):
    import src.utils.google_maps_search as gms
    from src.utils.web_search import WebSearchClient

    monkeypatch.delenv("SERPAPI_API_KEY", raising=False)
    monkeypatch.setattr(gms, "_default_client", None)
    with patch(
        "backend.services.web_search_factory.get_instance_search_client",
        return_value=WebSearchClient(provider="stub"),
    ):
        r = api.get(f"/api/clients/{owned_client.id}/google-listing/candidates", headers=_hdr())
    assert r.status_code == 503


def test_candidate_search_runs_off_the_event_loop(api, owned_client):
    from fastapi.concurrency import run_in_threadpool

    calls = []

    async def spy(func, *args, **kwargs):
        calls.append(func)
        return await run_in_threadpool(func, *args, **kwargs)

    with patch("backend.routers.clients.run_in_threadpool", side_effect=spy):
        r = _candidates(api, owned_client.id, _maps([NORTHWIND]))
    assert r.status_code == 200, r.text
    assert len(calls) == 1


def test_a_save_from_a_stale_row_writes_every_listing_column(api, owned_client, db_session):
    """Load listing A in one session, clear it in another, then save B from the first.

    Setting attributes on the stale row would skip the unchanged status, leaving
    B's place id with a NULL status; one UPDATE of every column cannot.
    """
    from sqlalchemy.orm import Session

    from backend.routers.clients import _write_google_listing

    _put(api, owned_client.id, {"status": "confirmed", "placeId": "ChIJ-a", "name": "A"})
    other = Session(bind=db_session.get_bind())
    try:
        stale = other.get(Client, owned_client.id)
        assert stale.google_listing_status == "confirmed"
        cleared = api.delete(f"/api/clients/{owned_client.id}/google-listing", headers=_hdr())
        assert cleared.status_code == 200
        _write_google_listing(
            other,
            stale,
            listing_status="confirmed",
            place_id="ChIJ-b",
            name="B",
            address=None,
            confirmed_at=datetime.now().astimezone(),
            confirmed_by=UID,
            subject="qa1227 northwind bakery|austin tx",
        )
    finally:
        other.close()
    db_session.expire_all()
    row = db_session.get(Client, owned_client.id)
    assert (row.google_listing_status, row.google_place_id, row.google_listing_name) == (
        "confirmed",
        "ChIJ-b",
        "B",
    )


def test_cache_key_changes_when_the_listing_or_its_profile_changes():
    from types import SimpleNamespace

    from backend.routers.research import research_cache_key

    def key(**changes):
        client = SimpleNamespace(
            google_listing_status="confirmed",
            google_place_id="ChIJ-a",
            google_listing_name="QA1227 Northwind Bakery",
            google_listing_address="900 E 6th St, Austin, TX",
            google_listing_subject="qa1227 northwind bakery|austin tx",
            name="QA1227 Northwind Bakery",
            location="Austin, TX",
        )
        for name, value in changes.items():
            setattr(client, name, value)
        return research_cache_key("business_report", "c1", {"location": "Austin, TX"}, client)

    base = key()
    assert key() == base
    assert key(google_place_id="ChIJ-b") != base
    assert key(google_listing_status=None, google_place_id=None) != base
    assert key(google_listing_status="no_listing", google_place_id=None) != base
    assert key(location="Round Rock, TX") != base
    assert key(name="Northwind") != base
    assert key(google_listing_address="901 E 6th St, Austin, TX") != base
    assert key(google_listing_name="Northwind Bakery (corrected)") != base
    assert key(google_listing_subject="qa1227 northwind bakery|round rock tx") != base

    # Other tools keep their old key: the listing is not part of it.
    other = SimpleNamespace(google_listing_status="confirmed", google_place_id="x")
    assert research_cache_key("seo_keyword_research", "c1", {}, other) == research_cache_key(
        "seo_keyword_research", "c1", {}, None
    )


# ── Codex review of eb1a2571 (round 2) ───────────────────────────────────────


@pytest.mark.parametrize(
    "change", [{"location": "Round Rock, TX"}, {"name": "Northwind Bakery Downtown"}]
)
def test_moving_the_profile_to_another_subject_forgets_the_listing(
    api, owned_client, db_session, change
):
    """Confirm Austin, move the profile to Round Rock: the Austin listing must not follow."""
    from backend.services.research_service import research_service

    _put(api, owned_client.id, {"status": "confirmed", "placeId": "ChIJ-austin", "name": "N"})
    r = api.patch(f"/api/clients/{owned_client.id}", json=change, headers=_hdr())
    assert r.status_code == 200, r.text
    assert r.json()["googleListing"] is None

    db_session.expire_all()
    row = db_session.get(Client, owned_client.id)
    assert all(getattr(row, column) is None for column in COLUMNS)
    inputs = research_service._prepare_inputs(
        project=Mock(platforms=["linkedin"]), client=row, tool_name="business_report", params={}
    )
    assert inputs["google_place_id"] is None
    assert inputs["google_listing_status"] is None


@pytest.mark.parametrize(
    "change",
    [
        {"location": "austin tx"},
        {"name": "qa1227 northwind bakery"},
        {"industry": "Bakery"},
    ],
)
def test_profile_edits_that_keep_the_subject_keep_the_listing(api, owned_client, change):
    _put(api, owned_client.id, {"status": "confirmed", "placeId": "ChIJ-austin", "name": "N"})
    r = api.patch(f"/api/clients/{owned_client.id}", json=change, headers=_hdr())
    assert r.status_code == 200, r.text
    assert r.json()["googleListing"]["placeId"] == "ChIJ-austin"


def test_a_save_after_anonymisation_is_refused(api, owned_client, db_session):
    """Load the client, anonymise it elsewhere, then save from the stale row: 404."""
    from fastapi import HTTPException
    from sqlalchemy.orm import Session

    from backend.routers.clients import _write_google_listing
    from backend.services.data_privacy_service import anonymize_client

    other = Session(bind=db_session.get_bind())
    try:
        stale = other.get(Client, owned_client.id)
        anonymize_client(owned_client.id, db_session)
        with pytest.raises(HTTPException) as refused:
            _write_google_listing(
                other,
                stale,
                listing_status="confirmed",
                place_id="ChIJ-n",
                name="QA1227 Northwind Bakery",
                address="900 E 6th St",
                confirmed_at=datetime.now().astimezone(),
                confirmed_by=UID,
                subject="qa1227 northwind bakery|austin tx",
            )
        assert refused.value.status_code == 404
    finally:
        other.close()
    db_session.expire_all()
    row = db_session.get(Client, owned_client.id)
    assert all(getattr(row, column) is None for column in COLUMNS)


def test_anonymising_a_stale_row_still_clears_a_listing_saved_meanwhile(
    api, owned_client, db_session
):
    """Anonymisation loaded the row with no listing; a save lands before it commits."""
    from sqlalchemy.orm import Session

    from backend.services.data_privacy_service import anonymize_client

    other = Session(bind=db_session.get_bind())
    try:
        # Keep a reference: the identity map holds rows weakly, and a collected row
        # would be reloaded fresh, hiding the race.
        stale = other.get(Client, owned_client.id)
        assert stale.google_listing_status is None  # loaded with no listing
        _put(api, owned_client.id, {"status": "confirmed", "placeId": "ChIJ-n", "name": "N"})
        anonymize_client(owned_client.id, other)
    finally:
        other.close()
    db_session.expire_all()
    row = db_session.get(Client, owned_client.id)
    assert row.is_deleted
    assert all(getattr(row, column) is None for column in COLUMNS)


# ── Codex review of c3c6d808 (round 3): the listing is bound to its subject ──


def test_the_saved_listing_records_the_business_it_was_confirmed_for(api, owned_client, db_session):
    _put(api, owned_client.id, {"status": "confirmed", "placeId": "ChIJ-n"})
    db_session.expire_all()
    row = db_session.get(Client, owned_client.id)
    assert row.google_listing_subject == "qa1227 northwind bakery|austin tx"


def test_search_then_profile_move_then_confirm_is_refused(api, owned_client, db_session):
    """The picker searched Austin; the profile moved to Round Rock; the save must fail."""
    found = _candidates(api, owned_client.id, _maps([NORTHWIND])).json()
    moved = api.patch(
        f"/api/clients/{owned_client.id}", json={"location": "Round Rock, TX"}, headers=_hdr()
    )
    assert moved.status_code == 200, moved.text
    r = _put(
        api,
        owned_client.id,
        {"status": "confirmed", "placeId": "ChIJ-northwind"},
        subject={"forName": found["queryName"], "forLocation": found["queryLocation"]},
    )
    assert r.status_code == 409
    assert "Search again" in r.json()["detail"]
    db_session.expire_all()
    assert db_session.get(Client, owned_client.id).google_place_id is None


def test_a_profile_move_between_the_check_and_the_write_is_refused(api, owned_client, db_session):
    """The PUT checked Austin; the move commits before its UPDATE: 409, nothing saved."""
    from fastapi import HTTPException
    from sqlalchemy.orm import Session

    from backend.routers.clients import _write_google_listing

    other = Session(bind=db_session.get_bind())
    try:
        checked = other.get(Client, owned_client.id)
        expected = (checked.name, checked.location)
        r = api.patch(
            f"/api/clients/{owned_client.id}", json={"location": "Round Rock, TX"}, headers=_hdr()
        )
        assert r.status_code == 200, r.text
        with pytest.raises(HTTPException) as refused:
            _write_google_listing(
                other,
                checked,
                expect_profile=expected,
                subject="qa1227 northwind bakery|austin tx",
                listing_status="confirmed",
                place_id="ChIJ-austin",
                name="N",
                address=None,
                confirmed_at=datetime.now().astimezone(),
                confirmed_by=UID,
            )
        assert refused.value.status_code == 409
    finally:
        other.close()
    db_session.expire_all()
    assert db_session.get(Client, owned_client.id).google_place_id is None


def test_a_profile_move_clears_a_listing_confirmed_while_it_was_in_flight(
    api, owned_client, db_session
):
    """PATCH loaded no listing; a confirmation commits; the PATCH's move still clears it."""
    from sqlalchemy.orm import Session

    from backend.schemas.client import ClientUpdate
    from backend.services import crud

    other = Session(bind=db_session.get_bind())
    try:
        # Keep a reference: the identity map holds rows weakly.
        in_flight = other.get(Client, owned_client.id)
        assert in_flight.google_listing_status is None
        _put(api, owned_client.id, {"status": "confirmed", "placeId": "ChIJ-austin"})
        crud.update_client(other, owned_client.id, ClientUpdate(location="Round Rock, TX"))
    finally:
        other.close()
    db_session.expire_all()
    row = db_session.get(Client, owned_client.id)
    assert row.location == "Round Rock, TX"
    assert all(getattr(row, column) is None for column in COLUMNS)


def test_a_listing_left_on_a_moved_profile_is_not_used(api, owned_client, db_session):
    """Whatever order writes land in, reviews need the subject the listing was confirmed for."""
    from backend.services.research_service import research_service

    _put(api, owned_client.id, {"status": "confirmed", "placeId": "ChIJ-austin"})
    db_session.expire_all()
    row = db_session.get(Client, owned_client.id)
    row.location = "Round Rock, TX"  # bypasses update_client: the listing stays
    db_session.commit()

    inputs = research_service._prepare_inputs(
        project=Mock(platforms=["linkedin"]), client=row, tool_name="business_report", params={}
    )
    # The profile moved away from what was confirmed: the listing reads as
    # unconfirmed, as on the dashboard, and the report says to confirm one.
    assert inputs["google_listing_status"] is None
    assert _review_source(inputs) == NO_LISTING_CONFIRMED
    assert inputs["google_place_id"] is None


def test_a_save_for_another_subject_than_the_profile_is_refused(api, owned_client):
    r = _put(
        api,
        owned_client.id,
        {"status": "no_listing"},
        subject={"forName": "QA1227 Northwind Bakery", "forLocation": "Dallas, TX"},
    )
    assert r.status_code == 409


@pytest.mark.parametrize("missing", ["forName", "forLocation"])
def test_the_searched_subject_is_required(api, owned_client, missing):
    subject = {k: v for k, v in SUBJECT.items() if k != missing}
    r = _put(api, owned_client.id, {"status": "no_listing"}, subject=subject)
    assert r.status_code == 422


# ── Codex review of 9325f866 (round 4) ───────────────────────────────────────


def test_a_save_after_a_hard_delete_answers_404_not_500(api, owned_client, db_session):
    from fastapi import HTTPException
    from sqlalchemy import text
    from sqlalchemy.orm import Session

    from backend.routers.clients import _write_google_listing

    other = Session(bind=db_session.get_bind())
    try:
        stale = other.get(Client, owned_client.id)
        db_session.execute(text("DELETE FROM clients WHERE id = :id"), {"id": owned_client.id})
        db_session.commit()
        with pytest.raises(HTTPException) as refused:
            _write_google_listing(
                other,
                stale,
                listing_status="no_listing",
                place_id=None,
                name=None,
                address=None,
                confirmed_at=datetime.now().astimezone(),
                confirmed_by=UID,
                subject="qa1227 northwind bakery|austin tx",
            )
        assert refused.value.status_code == 404
    finally:
        other.close()


@pytest.mark.parametrize(
    "subject",
    [None, "qa1227 northwind bakery|round rock tx"],
    ids=["no recorded subject", "another subject"],
)
def test_the_api_shows_a_listing_only_when_reports_would_use_it(
    api, owned_client, db_session, subject
):
    """A listing not confirmed for the current profile reads as not confirmed."""
    _put(api, owned_client.id, {"status": "confirmed", "placeId": "ChIJ-n"})
    db_session.expire_all()
    row = db_session.get(Client, owned_client.id)
    row.google_listing_subject = subject
    db_session.commit()
    r = api.get(f"/api/clients/{owned_client.id}", headers=_hdr())
    assert r.status_code == 200, r.text
    assert r.json()["googleListing"] is None


# ── Codex review of fefdf202 (round 5) ───────────────────────────────────────


def test_a_report_on_the_former_subject_of_a_moved_profile_uses_no_listing(
    api, owned_client, db_session
):
    """Austin listing left on a profile moved to Round Rock; a report asks for Austin."""
    from backend.services.research_service import research_service

    _put(api, owned_client.id, {"status": "confirmed", "placeId": "ChIJ-austin"})
    db_session.expire_all()
    row = db_session.get(Client, owned_client.id)
    row.location = "Round Rock, TX"  # bypasses update_client: the listing stays
    db_session.commit()

    inputs = research_service._prepare_inputs(
        project=Mock(platforms=["linkedin"]),
        client=row,
        tool_name="business_report",
        params={"company_name": "QA1227 Northwind Bakery", "location": "Austin, TX"},
    )
    # A report on another subject than the profile (round 7): the advice is to run
    # with the profile's name and location, which is the only way reviews can come.
    assert inputs["google_listing_status"] == "other_subject"
    assert _review_source(inputs) == LISTING_FOR_ANOTHER_SUBJECT
    assert inputs["google_place_id"] is None
    assert (
        api.get(f"/api/clients/{owned_client.id}", headers=_hdr()).json()["googleListing"] is None
    )


def test_a_report_on_the_confirmed_current_profile_still_gets_its_listing(
    api, owned_client, db_session
):
    from backend.services.research_service import research_service

    _put(api, owned_client.id, {"status": "confirmed", "placeId": "ChIJ-austin"})
    db_session.expire_all()
    row = db_session.get(Client, owned_client.id)
    inputs = research_service._prepare_inputs(
        project=Mock(platforms=["linkedin"]), client=row, tool_name="business_report", params={}
    )
    assert inputs["google_listing_status"] == "confirmed"
    assert inputs["google_place_id"] == "ChIJ-austin"


def _review_source(inputs: Dict[str, Any]) -> str:
    """What the report would say about reviews for these prepared inputs."""
    from src.research.business_report import BusinessReportTool

    fetched = BusinessReportTool(project_id="t359")._fetch_listing_reviews(
        inputs["google_listing_status"],
        inputs["google_place_id"],
        inputs["google_listing_name"],
        inputs["google_listing_address"],
        5,
    )
    return fetched["review_source"]


# ── Codex review of a058f43e (round 6) ───────────────────────────────────────


def test_a_report_on_another_subject_than_a_current_confirmation_says_so(
    api, owned_client, db_session
):
    from backend.services.research_service import research_service

    _put(api, owned_client.id, {"status": "confirmed", "placeId": "ChIJ-austin"})
    db_session.expire_all()
    row = db_session.get(Client, owned_client.id)
    inputs = research_service._prepare_inputs(
        project=Mock(platforms=["linkedin"]),
        client=row,
        tool_name="business_report",
        params={"location": "Round Rock, TX"},
    )
    assert inputs["google_listing_status"] == "other_subject"
    assert _review_source(inputs) == LISTING_FOR_ANOTHER_SUBJECT


def test_business_report_cache_entries_from_before_the_fix_are_not_reused():
    """Keys built before the cache version existed (round 5 and earlier) never match."""
    import hashlib
    import json as _json
    from types import SimpleNamespace

    from backend.routers.research import research_cache_key

    client = SimpleNamespace(
        google_listing_status="confirmed",
        google_place_id="ChIJ-austin",
        google_listing_name="N",
        google_listing_address="A",
        google_listing_subject="qa1227 northwind bakery|austin tx",
        name="QA1227 Northwind Bakery",
        location="Round Rock, TX",
    )
    params = {"company_name": "QA1227 Northwind Bakery", "location": "Austin, TX"}
    old = {
        "tool": "business_report",
        "client_id": "c1",
        "params": params,
        "prompt_v": "",
        "google_listing": [
            client.google_listing_status,
            client.google_place_id,
            client.google_listing_name,
            client.google_listing_address,
            client.google_listing_subject,
            client.name,
            client.location,
        ],
    }
    old_key = hashlib.sha256(_json.dumps(old, sort_keys=True).encode()).hexdigest()
    assert research_cache_key("business_report", "c1", params, client) != old_key
