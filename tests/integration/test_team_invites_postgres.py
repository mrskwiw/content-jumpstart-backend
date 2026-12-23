"""BUGS #320 on real Postgres: invite expiry compares aware TIMESTAMPTZ values.

``team_invites.expires_at`` is ``TIMESTAMP WITH TIME ZONE``, so psycopg2 returns aware
datetimes (SQLite returns naive ones). Skips unless ``TEST_POSTGRES_URL`` points at a
scratch database with ``backend/schema/schema.sql`` applied (same switch as #321).
"""

import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from backend.models import User
from backend.services import team_invite_service, team_service

PG_URL = os.getenv("TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(
    not PG_URL,
    reason=(
        "Needs Postgres TIMESTAMPTZ columns: set TEST_POSTGRES_URL to a scratch database "
        "with backend/schema/schema.sql applied."
    ),
)


@pytest.fixture
def pg():
    engine = create_engine(PG_URL)
    yield sessionmaker(bind=engine, autocommit=False, autoflush=False)
    engine.dispose()


def test_invite_expiry_on_postgres(pg):
    tag = uuid.uuid4().hex[:10]
    owner_id, invitee_id = f"tinv-pg-o-{tag}", f"tinv-pg-i-{tag}"
    db = pg()
    team_id = None
    try:
        for uid in (owner_id, invitee_id):
            db.add(User(id=uid, email=f"{uid}@example.com", hashed_password="x", is_active=True))
        db.commit()
        owner = db.get(User, owner_id)
        invitee = db.get(User, invitee_id)
        team_id = team_service.create_team(db, owner, f"PG {tag}").id
        inv = team_invite_service.create_or_refresh(db, team_id, invitee.email, "viewer", owner)
        db.refresh(inv)
        assert inv.expires_at.tzinfo is not None  # aware from Postgres
        now = datetime.now(timezone.utc)
        assert [i.id for i in team_invite_service.list_mine(db, invitee, now=now)] == [inv.id]
        later = now + timedelta(days=7, minutes=1)
        assert team_invite_service.list_mine(db, invitee, now=later) == []
        assert team_invite_service.list_pending(db, team_id, now=later) == []
        with pytest.raises(team_invite_service.InviteNotFound):
            team_invite_service.accept(db, inv.id, invitee, now=later)
        accepted, _ = team_invite_service.accept(db, inv.id, invitee, now=now)
        assert accepted.status == "accepted"
        assert team_service.user_team_id(db, invitee_id) == team_id
    finally:
        db.rollback()
        if team_id:
            db.execute(text("DELETE FROM team_invites WHERE team_id = :t"), {"t": team_id})
            db.execute(text("DELETE FROM team_members WHERE team_id = :t"), {"t": team_id})
            db.execute(text("DELETE FROM teams WHERE id = :t"), {"t": team_id})
        db.execute(
            text("DELETE FROM audit_log WHERE user_id IN (:a, :b)"),
            {"a": owner_id, "b": invitee_id},
        )
        db.execute(text("DELETE FROM users WHERE id IN (:a, :b)"), {"a": owner_id, "b": invitee_id})
        db.commit()
        db.close()
