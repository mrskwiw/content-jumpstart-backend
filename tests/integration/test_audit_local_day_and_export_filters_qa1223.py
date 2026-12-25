"""QA-1223 (#342): audit "Today" counts the caller's local day, and the export honours the
search box and the User filter the page shows."""

import csv
import io
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from backend.main import app
from backend.models import User
from backend.models.audit_log import AuditLog
from backend.routers.audit import local_day_start_utc
from backend.utils.auth import get_password_hash
from tests.helpers.auth_tokens import access_token_from_login

_TEST_PW = "Passw0rd-test-1"  # pragma: allowlist secret


@pytest.fixture
def client(db_session):
    return TestClient(app)


@pytest.fixture
def admin_headers(db_session: Session, client):
    db_session.add(
        User(
            id="aud22-admin",
            email="aud22admin@example.com",
            hashed_password=get_password_hash(_TEST_PW),
            full_name="Admin",
            is_active=True,
            is_superuser=True,
        )
    )
    db_session.commit()
    r = client.post(
        "/api/auth/login",
        json={
            "email": "aud22admin@example.com",
            "password": _TEST_PW,
        },
    )
    return {"Authorization": f"Bearer {access_token_from_login(r)}"}


def _row(rid: str, user_id: str, name: str, action: str, created_at=None, **kw) -> AuditLog:
    return AuditLog(
        id=rid,
        user_id=user_id,
        user_email=f"{name.lower()}@example.com",
        user_name=name,
        action=action,
        action_type=kw.get("action_type", "update"),
        resource_type=kw.get("resource_type", "client"),
        resource_name=kw.get("resource_name", "Acme"),
        details=kw.get("details", ""),
        status="success",
        created_at=created_at or datetime.now(timezone.utc),
    )


class TestLocalDayStart:
    def test_utc_when_no_offset(self):
        now = datetime(2026, 12, 24, 1, 30, tzinfo=timezone.utc)
        assert local_day_start_utc(now, 0) == datetime(2026, 12, 24, tzinfo=timezone.utc)

    def test_central_evening_is_still_the_same_local_day(self):
        # 6:35 pm CST on Dec 23 is 00:35 UTC on Dec 24; the local day began 06:00 UTC Dec 23.
        now = datetime(2026, 12, 24, 0, 35, tzinfo=timezone.utc)
        assert local_day_start_utc(now, -360) == datetime(2026, 12, 23, 6, 0, tzinfo=timezone.utc)

    def test_east_of_utc(self):
        now = datetime(2026, 12, 23, 23, 0, tzinfo=timezone.utc)  # 08:00 Dec 24 in UTC+9
        assert local_day_start_utc(now, 540) == datetime(2026, 12, 23, 15, 0, tzinfo=timezone.utc)


class TestStatsLocalDay:
    def test_today_uses_the_callers_local_day(self, client, db_session, admin_headers):
        now = datetime.now(timezone.utc)
        minutes = now.hour * 60 + now.minute
        if minutes < 20:
            pytest.skip("too close to UTC midnight for a distinguishing fixture")
        offset = -(minutes // 2)  # local midnight fell half way between UTC midnight and now
        local_midnight = local_day_start_utc(now, offset)
        db_session.add(
            _row(
                "aud22-old",
                "u1",
                "Ann",
                "Before local midnight",
                local_midnight - timedelta(minutes=5),
            )
        )
        db_session.add(_row("aud22-new", "u1", "Ann", "After local midnight", now))
        db_session.commit()

        utc = client.get("/api/audit/stats", headers=admin_headers).json()["todayEvents"]
        local = client.get(
            f"/api/audit/stats?tz_offset_minutes={offset}", headers=admin_headers
        ).json()["todayEvents"]
        assert utc - local == 1  # the pre-local-midnight row is counted only by the UTC day

    def test_out_of_range_offset_is_rejected(self, client, admin_headers):
        assert (
            client.get("/api/audit/stats?tz_offset_minutes=5000", headers=admin_headers).status_code
            == 422
        )


class TestExportFilters:
    @pytest.fixture
    def seeded(self, db_session):
        db_session.add_all(
            [
                _row("aud22-a", "u-ann", "Ann", "Created client", resource_name="Zebra Co"),
                _row(
                    "aud22-b",
                    "u-bob",
                    "Bob",
                    "Updated project",
                    resource_name="Acme",
                    details="renamed",
                ),
                _row("aud22-c", "u-bob", "Bob", "Created client", resource_name="Zebra Co"),
            ]
        )
        db_session.commit()

    @staticmethod
    def _csv_ids(resp) -> set[str]:
        return {
            r["id"] for r in csv.DictReader(io.StringIO(resp.text)) if r["id"].startswith("aud22-")
        }

    def test_csv_search_matches_action_resource_details_and_user(
        self, client, seeded, admin_headers
    ):
        for term, expected in [
            ("zebra", {"aud22-a", "aud22-c"}),
            ("renamed", {"aud22-b"}),
            ("ann", {"aud22-a"}),
            ("bob@example.com", {"aud22-b", "aud22-c"}),
        ]:
            r = client.get(f"/api/audit/export.csv?search={term}", headers=admin_headers)
            assert r.status_code == 200
            assert self._csv_ids(r) == expected, term

    def test_csv_user_filter(self, client, seeded, admin_headers):
        r = client.get("/api/audit/export.csv?user_id=u-bob", headers=admin_headers)
        assert self._csv_ids(r) == {"aud22-b", "aud22-c"}

    def test_json_applies_search_and_user_together(self, client, seeded, admin_headers):
        r = client.get("/api/audit/export.json?user_id=u-bob&search=zebra", headers=admin_headers)
        assert {e["id"] for e in json.loads(r.text) if e["id"].startswith("aud22-")} == {"aud22-c"}

    def test_user_filter_cannot_widen_a_regular_users_scope(self, client, db_session, seeded):
        db_session.add(
            User(
                id="u-ann",
                email="ann@example.com",
                hashed_password=get_password_hash(_TEST_PW),
                full_name="Ann",
                is_active=True,
                is_superuser=False,
            )
        )
        db_session.commit()
        token = access_token_from_login(
            client.post(
                "/api/auth/login",
                json={
                    "email": "ann@example.com",
                    "password": _TEST_PW,
                },
            )
        )
        r = client.get(
            "/api/audit/export.csv?user_id=u-bob", headers={"Authorization": f"Bearer {token}"}
        )
        assert self._csv_ids(r) == set()
