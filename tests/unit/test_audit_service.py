"""Unit tests for backend.services.audit_service."""

import pytest
from unittest.mock import MagicMock, patch
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base
from backend.models.audit_log import AuditLog
from backend.services.audit_service import get_client_ip, log_action


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    yield session
    session.close()
    Base.metadata.drop_all(engine)


class TestGetClientIp:
    def _req(self, forwarded_for=None, host="1.2.3.4"):
        req = MagicMock()
        req.headers = {}
        if forwarded_for:
            req.headers["X-Forwarded-For"] = forwarded_for
        req.client = MagicMock()
        req.client.host = host
        return req

    def test_uses_the_right_most_forwarded_hop(self):
        """A3: the left-most X-Forwarded-For entry is client-forged; the right-most is the
        one our proxy appended (same rule as the rate limiter's get_real_ip)."""
        req = self._req(forwarded_for="10.0.0.1, 10.0.0.2")
        assert get_client_ip(req) == "10.0.0.2"

    def test_strips_whitespace_from_forwarded_for(self):
        req = self._req(forwarded_for="  10.0.0.5 , 10.0.0.6 ")
        assert get_client_ip(req) == "10.0.0.6"

    def test_prefers_cf_connecting_ip(self):
        req = self._req(forwarded_for="10.0.0.1, 10.0.0.2")
        req.headers["CF-Connecting-IP"] = "203.0.113.7"
        assert get_client_ip(req) == "203.0.113.7"

    def test_debug_mode_still_ignores_the_forged_hop(self):
        req = self._req(forwarded_for="6.6.6.6, 10.0.0.2", host="6.6.6.6")
        with patch("backend.config.settings.DEBUG_MODE", True):
            assert get_client_ip(req) == "10.0.0.2"

    def test_falls_back_to_request_client(self):
        req = self._req(host="5.6.7.8")
        assert get_client_ip(req) == "5.6.7.8"

    def test_returns_empty_when_no_client(self):
        req = MagicMock()
        req.headers = {}
        req.client = None
        assert get_client_ip(req) == ""


class TestLogAction:
    def test_creates_audit_entry(self, db):
        log_action(
            db,
            user_id="user-1",
            user_email="user@example.com",
            action="Created client",
            action_type="create",
            resource_type="client",
        )
        entry = db.query(AuditLog).first()
        assert entry is not None
        assert entry.action == "Created client"
        assert entry.user_id == "user-1"

    def test_audit_id_has_al_prefix(self, db):
        log_action(db, action="Test", action_type="create", resource_type="project")
        entry = db.query(AuditLog).first()
        assert entry.id.startswith("al-")

    def test_stores_all_fields(self, db):
        log_action(
            db,
            user_id="u1",
            user_email="u@test.com",
            user_name="Test User",
            action="Updated client",
            action_type="update",
            resource_type="client",
            resource_id="client-123",
            resource_name="Test Client",
            details="Changed name field",
            ip_address="192.168.1.1",
            status="success",
            metadata={"old": "A", "new": "B"},
        )
        entry = db.query(AuditLog).first()
        assert entry.resource_id == "client-123"
        assert entry.ip_address == "192.168.1.1"
        assert entry.status == "success"

    def test_does_not_raise_on_db_failure(self):
        bad_db = MagicMock()
        bad_db.add.side_effect = Exception("DB is down")
        # Should NOT raise — audit failures are suppressed
        log_action(bad_db, action="Test", action_type="create", resource_type="client")

    def test_rolls_back_on_db_failure(self):
        bad_db = MagicMock()
        bad_db.commit.side_effect = Exception("commit failed")
        # A MagicMock query result is truthy, so without this the dedupe check would
        # report a duplicate and return before ever reaching commit.
        with patch("backend.services.audit_service._is_duplicate", return_value=False):
            log_action(bad_db, action="Test", action_type="create", resource_type="client")
        bad_db.commit.assert_called_once()
        bad_db.rollback.assert_called()

    def test_failing_dedupe_lookup_is_suppressed_for_non_required_entries(self):
        bad_db = MagicMock()
        bad_db.query.side_effect = Exception("lookup failed")
        # Fire-and-forget: must not raise.
        log_action(bad_db, action="Test", action_type="create", resource_type="client")
        bad_db.rollback.assert_called()

    def test_failing_dedupe_lookup_is_skipped_for_required_entries(self):
        """A required (fail-closed) entry never runs the dedupe lookup at all."""
        db_mock = MagicMock()
        db_mock.query.side_effect = Exception("lookup failed")
        log_action(
            db_mock,
            action="Test",
            action_type="create",
            resource_type="client",
            raise_on_error=True,
        )
        db_mock.add.assert_called_once()
        db_mock.commit.assert_called_once()

    def test_empty_details_dedupes_against_empty_details_only(self, db):
        log_action(db, action="T", action_type="create", resource_type="client", details="")
        log_action(db, action="T", action_type="create", resource_type="client", details="")
        log_action(db, action="T", action_type="create", resource_type="client")
        rows = db.query(AuditLog).all()
        assert sorted(repr(r.details) for r in rows) == ["''", "None"]

    def test_default_status_is_success(self, db):
        log_action(db, action="Test", action_type="create", resource_type="client")
        entry = db.query(AuditLog).first()
        assert entry.status == "success"
