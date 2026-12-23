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

from backend.models import Client, Project, Team, User
from backend.schemas.client import ClientCreate
from backend.schemas.project import ProjectCreate
from backend.services import crud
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
            db.add(
                User(
                    id=uid,
                    email=f"{uid}@example.com",
                    hashed_password="x",  # pragma: allowlist secret
                    is_active=True,
                    email_verified=True,
                )
            )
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
        accepted = team_invite_service.accept(db, inv.id, invitee, now=now).invite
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


def test_accept_disbands_a_solo_personal_team_on_postgres(pg):
    """I3: a solo personal-team owner with clients and projects accepts on real Postgres.

    The old team is deleted, its clients/projects fall back to ``team_id NULL`` with
    ``user_id`` still the accepter, and the new team can't see them (Decision #213).
    """
    from backend.middleware.authorization import filter_user_clients, filter_user_projects

    tag = uuid.uuid4().hex[:10]
    owner_id, mover_id = f"tinv-pg-o-{tag}", f"tinv-pg-m-{tag}"
    db = pg()
    team_id = old_team_id = None
    client_ids: list = []
    project_ids: list = []
    try:
        for uid in (owner_id, mover_id):
            db.add(
                User(
                    id=uid,
                    email=f"{uid}@example.com",
                    hashed_password="x",  # pragma: allowlist secret
                    is_active=True,
                    email_verified=True,
                )
            )
        db.commit()
        owner = db.get(User, owner_id)
        mover = db.get(User, mover_id)
        team_id = team_service.create_team(db, owner, f"PG new {tag}").id
        old_team_id = team_service.ensure_personal_team(db, mover).id
        for n in range(2):
            c = crud.create_client(
                db,
                ClientCreate(
                    name=f"PG C{n} {tag}",
                    email=f"c{n}-{tag}@example.com",
                    business_description="A sufficiently long business description for the model.",
                    ideal_customer="Customers",
                    main_problem_solved="Problems",
                ),
                user_id=mover_id,
            )
            client_ids.append(c.id)
            p = crud.create_project(
                db,
                ProjectCreate(name=f"PG P{n} {tag}", client_id=c.id, num_posts=30),
                user_id=mover_id,
            )
            project_ids.append(p.id)
        db.expire_all()
        assert {db.get(Client, i).team_id for i in client_ids} == {old_team_id}

        inv = team_invite_service.create_or_refresh(db, team_id, mover.email, "editor", owner)
        result = team_invite_service.accept(
            db, inv.id, mover, expected_team_id=old_team_id, expected_disband=True
        )
        assert result.left_team_id == old_team_id and result.disbanded_team_name

        db.expire_all()
        assert db.get(Team, old_team_id) is None
        assert team_service.user_team_id(db, mover_id) == team_id
        for model, ids in ((Client, client_ids), (Project, project_ids)):
            for row_id in ids:
                row = db.get(model, row_id)
                assert row.team_id is None and row.user_id == mover_id
        mover = db.get(User, mover_id)
        owner = db.get(User, owner_id)
        assert set(client_ids) <= {c.id for c in filter_user_clients(db, mover).all()}
        assert set(project_ids) <= {p.id for p in filter_user_projects(db, mover).all()}
        assert not set(client_ids) & {c.id for c in filter_user_clients(db, owner).all()}
        assert not set(project_ids) & {p.id for p in filter_user_projects(db, owner).all()}
    finally:
        db.rollback()
        if project_ids:
            db.execute(text("DELETE FROM projects WHERE id = ANY(:ids)"), {"ids": project_ids})
        if client_ids:
            db.execute(text("DELETE FROM clients WHERE id = ANY(:ids)"), {"ids": client_ids})
        for t in (team_id, old_team_id):
            if t:
                db.execute(text("DELETE FROM team_invites WHERE team_id = :t"), {"t": t})
                db.execute(text("DELETE FROM team_members WHERE team_id = :t"), {"t": t})
                db.execute(text("DELETE FROM teams WHERE id = :t"), {"t": t})
        db.execute(
            text("DELETE FROM audit_log WHERE user_id IN (:a, :b)"),
            {"a": owner_id, "b": mover_id},
        )
        db.execute(text("DELETE FROM users WHERE id IN (:a, :b)"), {"a": owner_id, "b": mover_id})
        db.commit()
        db.close()
