"""The last-active-administrator invariant (Codex review of 73fc697, BUGS #287).

Self-deletion, deactivation and demotion can each remove an active administrator.
Each checked "is another admin left?" with an unlocked count before committing,
so two of them racing could both pass and leave the workspace with none. All
three now go through ``admin_guard.guard_admin_removal``, which locks the admin set
and re-reads the target first; promotion, activation and restore take the same lock
(Codex review of a8d42e5: a removal must not be overtaken by a promotion).
"""

import asyncio
import threading

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.database import Base
from backend.models import User
from backend.routers import admin_users
from backend.services import admin_guard, data_privacy_service


def _admin(db, uid, *, superuser=True):
    user = User(
        id=uid,
        email=f"{uid}@example.com",
        hashed_password="x",  # pragma: allowlist secret
        full_name=uid,
        is_active=True,
        is_superuser=superuser,
    )
    db.add(user)
    db.commit()
    return user


@pytest.fixture
def file_db(tmp_path, monkeypatch):
    """A file-backed SQLite DB (real cross-connection locking), with the guard's
    count held at a barrier so two racers both read before either commits."""
    engine = create_engine(
        f"sqlite:///{tmp_path / 'admins.db'}",
        connect_args={"check_same_thread": False, "timeout": 15},
    )
    Base.metadata.create_all(engine)
    make_session = sessionmaker(bind=engine)
    with make_session() as setup:
        _admin(setup, "adm-a")
        _admin(setup, "adm-b")

    barrier = threading.Barrier(2)
    real_count = admin_guard._count_other_active_admins

    def count_then_wait(*a, **k):
        found = real_count(*a, **k)
        try:
            barrier.wait(timeout=2)
        except threading.BrokenBarrierError:
            pass
        return found

    monkeypatch.setattr(admin_guard, "_count_other_active_admins", count_then_wait)
    yield make_session
    engine.dispose()


def _race(make_session, actions):
    results = []

    def run(action):
        with make_session() as db:
            try:
                action(db)
                results.append("ok")
            except Exception as err:  # a refusal or a busy database, not a removal
                results.append(err)

    threads = [threading.Thread(target=run, args=(a,)) for a in actions]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert len(results) == len(actions)
    return results


def _active_admins(make_session):
    with make_session() as db:
        return (
            db.query(User)
            .filter(
                User.is_superuser.is_(True),
                User.is_active.is_(True),
                User.is_deleted.is_(False),
            )
            .count()
        )


def test_the_last_two_admins_deleting_themselves_at_once_leave_one(file_db):
    results = _race(
        file_db,
        [
            lambda db: data_privacy_service.delete_user_account("adm-a", db),
            lambda db: data_privacy_service.delete_user_account("adm-b", db),
        ],
    )
    assert results.count("ok") == 1, results
    assert _active_admins(file_db) == 1


def test_two_admins_deactivating_each_other_at_once_leave_one(file_db):
    def deactivate(target, actor_id):
        def action(db):
            actor = db.get(User, actor_id)
            asyncio.run(admin_users.deactivate_user(target, db=db, admin=actor))

        return action

    results = _race(file_db, [deactivate("adm-b", "adm-a"), deactivate("adm-a", "adm-b")])
    assert results.count("ok") == 1, results
    assert _active_admins(file_db) == 1


def test_two_admins_demoting_each_other_at_once_leave_one(file_db):
    def demote(target, actor_id):
        def action(db):
            actor = db.get(User, actor_id)
            asyncio.run(admin_users.demote_from_admin(target, db=db, admin=actor))

        return action

    results = _race(file_db, [demote("adm-b", "adm-a"), demote("adm-a", "adm-b")])
    assert results.count("ok") == 1, results
    assert _active_admins(file_db) == 1


class TestSequentialRules:
    def test_deactivating_another_admin_works_while_one_remains(self, db_session):
        actor = _admin(db_session, "seq-a")
        _admin(db_session, "seq-b")
        out = asyncio.run(admin_users.deactivate_user("seq-b", db=db_session, admin=actor))
        assert out.is_active is False

    def test_deactivating_a_non_admin_needs_no_spare_admin(self, db_session):
        actor = _admin(db_session, "seq-solo")
        _admin(db_session, "seq-op", superuser=False)
        out = asyncio.run(admin_users.deactivate_user("seq-op", db=db_session, admin=actor))
        assert out.is_active is False

    def test_the_guard_refuses_when_no_other_admin_is_active(self, db_session):
        _admin(db_session, "only-admin")
        with pytest.raises(admin_guard.LastAdministratorError):
            admin_guard.guard_admin_removal(
                db_session, db_session.get(User, "only-admin"), "delete"
            )

    def test_the_refusal_is_a_permission_error_naming_the_action(self, db_session):
        _admin(db_session, "only-admin-2")
        with pytest.raises(PermissionError, match="Cannot demote the last active administrator"):
            admin_guard.guard_admin_removal(
                db_session, db_session.get(User, "only-admin-2"), "demote"
            )

    def test_a_router_refusal_is_a_400(self, db_session, monkeypatch):
        actor = _admin(db_session, "r-a")
        _admin(db_session, "r-b")

        def refuse(*a, **k):
            raise admin_guard.LastAdministratorError("deactivate")

        monkeypatch.setattr(admin_guard, "guard_admin_removal", refuse)
        with pytest.raises(HTTPException) as exc:
            asyncio.run(admin_users.deactivate_user("r-b", db=db_session, admin=actor))
        assert exc.value.status_code == 400
        assert "last active administrator" in exc.value.detail

    def test_the_guard_takes_the_write_lock_before_counting(self, db_session, monkeypatch):
        _admin(db_session, "lock-a")
        _admin(db_session, "lock-b")
        order = []
        real_execute = db_session.execute
        real_count = admin_guard._count_other_active_admins

        def spy_execute(stmt, *a, **k):
            if "UPDATE users" in str(stmt):
                order.append("lock")
            return real_execute(stmt, *a, **k)

        def spy_count(*a, **k):
            order.append("count")
            return real_count(*a, **k)

        monkeypatch.setattr(db_session, "execute", spy_execute)
        monkeypatch.setattr(admin_guard, "_count_other_active_admins", spy_count)
        admin_guard.guard_admin_removal(db_session, db_session.get(User, "lock-a"), "delete")
        assert order == ["lock", "count"]

    def test_a_non_admin_is_never_refused(self, db_session):
        _admin(db_session, "plain", superuser=False)
        admin_guard.guard_admin_removal(db_session, db_session.get(User, "plain"), "delete")

    def test_promote_and_activate_take_the_lock(self, db_session, monkeypatch):
        actor = _admin(db_session, "pa-a")
        _admin(db_session, "pa-b", superuser=False)
        calls = []
        real = admin_guard.lock_admin_set
        monkeypatch.setattr(admin_guard, "lock_admin_set", lambda db: (calls.append(1), real(db)))
        asyncio.run(admin_users.promote_to_admin("pa-b", db=db_session, admin=actor))
        asyncio.run(admin_users.activate_user("pa-b", db=db_session, admin=actor))
        assert len(calls) == 2


def test_a_promotion_cannot_overtake_a_pending_removal(tmp_path, monkeypatch):
    """Codex review of a8d42e5. Sole admin A; plain user B. A deactivates B
    (held after its decision), meanwhile B is promoted and A deletes their own
    account. Without one shared lock, A's delete sees B as the spare admin, then
    B's deactivation lands and no active admin is left."""
    engine = create_engine(
        f"sqlite:///{tmp_path / 'promo.db'}",
        connect_args={"check_same_thread": False, "timeout": 15},
    )
    Base.metadata.create_all(engine)
    make_session = sessionmaker(bind=engine)
    with make_session() as setup:
        _admin(setup, "A")
        _admin(setup, "B", superuser=False)

    decided = threading.Event()
    deactivator = {}
    real_check = admin_guard.is_active_admin

    def check_then_hold(user):
        # Hold the deactivation right after it judges B, wherever that judgement
        # happens (before the lock in the old code, under it in the new).
        result = real_check(user)
        if threading.get_ident() == deactivator.get("id") and not decided.is_set():
            decided.set()
            threading.Event().wait(1.0)
        return result

    monkeypatch.setattr(admin_guard, "is_active_admin", check_then_hold)
    errors = []

    def deactivate_b():
        deactivator["id"] = threading.get_ident()
        with make_session() as db:
            try:
                asyncio.run(admin_users.deactivate_user("B", db=db, admin=db.get(User, "A")))
            except Exception as err:
                errors.append(err)

    def promote_b_then_delete_a():
        decided.wait(timeout=5)
        with make_session() as db:
            try:
                asyncio.run(admin_users.promote_to_admin("B", db=db, admin=db.get(User, "A")))
            except Exception as err:
                errors.append(err)
        with make_session() as db:
            try:
                data_privacy_service.delete_user_account("A", db)
            except Exception as err:
                errors.append(err)

    threads = [
        threading.Thread(target=deactivate_b),
        threading.Thread(target=promote_b_then_delete_a),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=40)
    assert _active_admins(make_session) >= 1, errors
    engine.dispose()
