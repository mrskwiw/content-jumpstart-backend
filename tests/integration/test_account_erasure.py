"""Final erasure of deleted accounts after 30 days (BUGS #287, user decision 2026-12-17).

Self-deletion deactivates an account and keeps it restorable for 30 days. After
that, ``account_erasure.erase_expired_accounts`` wipes the personal data on the
user row and deletes the rows that are only about that person. Workspace content
and financial/audit records stay, under their (now anonymous) owner id.
"""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from backend.models import (
    AuditLog,
    Client,
    Conversation,
    CreditTransaction,
    Message,
    Notification,
    NotificationEmailOutbox,
    NotificationPreference,
    PlatformCredential,
    Setting,
    Team,
    TeamMember,
    User,
)
from backend.services import account_erasure, data_privacy_service
from backend.utils.auth import get_password_hash, verify_password

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
PASSWORD = "Zx9!qWmp7Kt#"  # pragma: allowlist secret


def _deleted_user(db, uid, *, days_ago, deleted=True):
    user = User(
        id=uid,
        email=f"{uid}@example.com",
        hashed_password=get_password_hash(PASSWORD),
        full_name="Real Person",
        is_active=not deleted,
        is_superuser=False,
        mfa_enabled=True,
        mfa_secret="SECRETSECRET",  # pragma: allowlist secret
        mfa_backup_codes='["h1","h2"]',
        enterprise_notes="Signed by Real Person",
        email_verified=True,
        email_verified_at=NOW - timedelta(days=90),
    )
    db.add(user)
    db.commit()
    if deleted:
        user.is_deleted = True
        user.deleted_at = NOW - timedelta(days=days_ago)
    db.add(Setting(user_id=uid, key="openai", value="enc", category="integrations"))
    db.add(PlatformCredential(id=f"pc-{uid}", user_id=uid, platform="linkedin", access_token="tok"))
    convo = Conversation(id=f"cv-{uid}", user_id=uid, title="About my life")
    db.add(convo)
    db.add(Message(id=f"m-{uid}", conversation_id=f"cv-{uid}", role="user", content="hi"))
    team = Team(id=f"team-{uid}", name="T", owner_user_id=uid)
    db.add(team)
    db.add(TeamMember(team_id=team.id, user_id=uid, role="viewer"))
    db.add(Client(id=f"cl-{uid}", user_id=uid, name="Acme"))
    db.add(
        AuditLog(
            id=f"al-{uid}",
            user_id=uid,
            user_email=f"{uid}@example.com",
            user_name="Real Person",
            ip_address="203.0.113.7",
            action="Signed in",
            action_type="security",
            resource_type="user",
        )
    )
    db.add(CreditTransaction(id=f"ct-{uid}", user_id=uid, amount=100, transaction_type="purchase"))
    db.commit()
    return user


def _count(db, model, **by):
    return db.query(model).filter_by(**by).count()


class TestErasure:
    def test_an_account_deleted_over_30_days_ago_is_erased(self, db_session):
        _deleted_user(db_session, "old-del", days_ago=31)

        summary = account_erasure.erase_expired_accounts(db_session, now=NOW)

        assert summary == {"erased": 1}
        user = db_session.get(User, "old-del")
        db_session.refresh(user)
        assert user.email == "erased-old-del@erased.invalid"
        assert user.full_name is None
        assert not verify_password(PASSWORD, user.hashed_password)
        assert user.mfa_enabled is False
        assert user.mfa_secret is None and user.mfa_backup_codes is None
        assert user.enterprise_notes is None
        assert user.email_verified is False and user.email_verified_at is None
        assert user.is_deleted is True and user.is_active is False
        assert account_erasure.is_erased(user)
        # Rows only about this person are gone.
        for model in (Setting, PlatformCredential, Conversation, TeamMember):
            assert _count(db_session, model, user_id="old-del") == 0, model
        assert _count(db_session, Message, conversation_id="cv-old-del") == 0
        # Workspace content and the financial record stay.
        assert _count(db_session, Client, user_id="old-del") == 1
        assert _count(db_session, CreditTransaction, user_id="old-del") == 1
        # The audit entry stays but no longer identifies the person.
        entry = db_session.get(AuditLog, "al-old-del")
        db_session.refresh(entry)
        assert entry.user_email == "erased-old-del@erased.invalid"
        assert entry.user_name is None and entry.ip_address is None

    def test_erasure_deletes_notifications(self, db_session):
        _deleted_user(db_session, "n-del", days_ago=31)
        _deleted_user(db_session, "n-keep", days_ago=1)
        for uid in ("n-del", "n-keep"):
            db_session.add(
                Notification(
                    id=f"nt-{uid}",
                    user_id=uid,
                    event_type="publish_failed",
                    title="t",
                    body="b",
                    link="/x",
                    dedupe_key="k",
                )
            )
            db_session.add(
                NotificationEmailOutbox(notification_id=f"nt-{uid}", to_email=f"{uid}@example.com")
            )
            db_session.add(
                NotificationPreference(user_id=uid, event_type="credits_low", email_enabled=False)
            )
        db_session.commit()

        assert account_erasure.erase_expired_accounts(db_session, now=NOW) == {"erased": 1}

        for model in (Notification, NotificationPreference):
            assert _count(db_session, model, user_id="n-del") == 0, model
            assert _count(db_session, model, user_id="n-keep") == 1, model
        assert _count(db_session, NotificationEmailOutbox, notification_id="nt-n-del") == 0
        assert _count(db_session, NotificationEmailOutbox, notification_id="nt-n-keep") == 1

    def test_an_account_inside_the_30_day_window_is_left_alone(self, db_session):
        _deleted_user(db_session, "recent-del", days_ago=29)

        assert account_erasure.erase_expired_accounts(db_session, now=NOW) == {"erased": 0}
        user = db_session.get(User, "recent-del")
        assert user.email == "recent-del@example.com"
        assert _count(db_session, Setting, user_id="recent-del") == 1

    def test_an_active_account_is_never_erased(self, db_session):
        _deleted_user(db_session, "alive", days_ago=400, deleted=False)

        assert account_erasure.erase_expired_accounts(db_session, now=NOW) == {"erased": 0}
        assert db_session.get(User, "alive").email == "alive@example.com"

    def test_erasure_runs_once(self, db_session):
        _deleted_user(db_session, "twice", days_ago=45)
        assert account_erasure.erase_expired_accounts(db_session, now=NOW) == {"erased": 1}
        assert account_erasure.erase_expired_accounts(db_session, now=NOW) == {"erased": 0}

    def test_a_naive_deleted_at_is_read_as_utc(self, db_session):
        user = _deleted_user(db_session, "naive", days_ago=0)
        user.deleted_at = (NOW - timedelta(days=31)).replace(tzinfo=None)
        db_session.commit()

        assert account_erasure.erase_expired_accounts(db_session, now=NOW) == {"erased": 1}

    def test_one_bad_account_does_not_block_the_rest(self, db_session, monkeypatch):
        _deleted_user(db_session, "bad-1", days_ago=40)
        _deleted_user(db_session, "good-2", days_ago=40)
        real = account_erasure._erase_one

        def flaky(db, user):
            if user.id == "bad-1":
                raise RuntimeError("boom")
            return real(db, user)

        monkeypatch.setattr(account_erasure, "_erase_one", flaky)
        assert account_erasure.erase_expired_accounts(db_session, now=NOW) == {"erased": 1}
        assert db_session.get(User, "bad-1").email == "bad-1@example.com"
        assert account_erasure.is_erased(db_session.get(User, "good-2"))


class TestRestoreWindow:
    def test_restore_works_inside_the_window(self, db_session):
        user = _deleted_user(db_session, "r-in", days_ago=0)
        user.deleted_at = datetime.now(timezone.utc) - timedelta(days=10)
        db_session.commit()
        assert data_privacy_service.restore_user_account("r-in", db_session)["restored"] is True

    def test_restore_is_refused_after_the_window(self, db_session):
        user = _deleted_user(db_session, "r-out", days_ago=0)
        user.deleted_at = datetime.now(timezone.utc) - timedelta(days=31)
        db_session.commit()
        with pytest.raises(ValueError, match="30-day recovery window"):
            data_privacy_service.restore_user_account("r-out", db_session)

    def test_restore_is_refused_for_an_erased_account(self, db_session):
        _deleted_user(db_session, "r-gone", days_ago=40)
        account_erasure.erase_expired_accounts(db_session, now=NOW)
        with pytest.raises(ValueError):
            data_privacy_service.restore_user_account("r-gone", db_session)

    def test_the_delete_response_states_the_window(self, db_session):
        db_session.add(
            User(id="d-resp", email="d-resp@example.com", hashed_password="x", is_active=True)
        )
        db_session.commit()
        out = data_privacy_service.delete_user_account("d-resp", db_session)
        assert out["recovery_period_days"] == account_erasure.RECOVERY_DAYS == 30


class TestLoop:
    def test_enabled_by_default_and_can_be_turned_off(self, monkeypatch):
        monkeypatch.delenv("RUN_ACCOUNT_ERASURE", raising=False)
        assert account_erasure.enabled() is True
        monkeypatch.setenv("RUN_ACCOUNT_ERASURE", "false")
        assert account_erasure.enabled() is False

    def test_the_loop_runs_a_pass_then_stops(self, monkeypatch):
        calls = []
        monkeypatch.setattr(account_erasure, "_tick", lambda: calls.append(1))

        async def run():
            stop = asyncio.Event()
            task = asyncio.create_task(account_erasure.erasure_loop(stop))
            await asyncio.sleep(0.05)
            stop.set()
            await asyncio.wait_for(task, timeout=2)

        asyncio.run(run())
        assert calls == [1]

    def test_a_failing_pass_does_not_kill_the_loop(self, monkeypatch):
        def boom():
            raise RuntimeError("db down")

        monkeypatch.setattr(account_erasure, "_tick", boom)

        async def run():
            stop = asyncio.Event()
            task = asyncio.create_task(account_erasure.erasure_loop(stop))
            await asyncio.sleep(0.05)
            assert not task.done()
            stop.set()
            await asyncio.wait_for(task, timeout=2)

        asyncio.run(run())


class TestCodexReview6eaee6d:
    def test_admin_made_audit_entries_about_the_user_are_scrubbed(self, db_session):
        _deleted_user(db_session, "aud-t", days_ago=40)
        db_session.add(
            AuditLog(
                id="al-by-admin",
                user_id="some-admin",
                user_email="admin@example.com",
                action="Revoked all user sessions",
                action_type="security",
                resource_type="user",
                resource_id="aud-t",
                resource_name="aud-t@example.com",
                details="sessions of aud-t@example.com (Real Person) revoked",
                extra_metadata={"before": {"email": "aud-t@example.com"}},
            )
        )
        db_session.commit()

        account_erasure.erase_expired_accounts(db_session, now=NOW)

        entry = db_session.get(AuditLog, "al-by-admin")
        db_session.refresh(entry)
        blob = f"{entry.resource_name} {entry.details} {entry.extra_metadata}"
        assert "aud-t@example.com" not in blob
        assert "Real Person" not in blob
        assert entry.resource_name == "erased-aud-t@erased.invalid"
        # The admin's own identity on the entry is untouched.
        assert entry.user_email == "admin@example.com"

    def test_a_team_with_members_is_handed_to_its_admin_on_erasure(self, db_session):
        _deleted_user(db_session, "own-t", days_ago=40)
        for uid, role, age in (("mem-ed", "editor", 50), ("mem-ad", "admin", 10)):
            db_session.add(
                User(id=uid, email=f"{uid}@example.com", hashed_password="x", is_active=True)
            )
            db_session.add(
                TeamMember(
                    team_id="team-own-t",
                    user_id=uid,
                    role=role,
                    created_at=NOW - timedelta(days=age),
                )
            )
        db_session.commit()

        account_erasure.erase_expired_accounts(db_session, now=NOW)

        team = db_session.get(Team, "team-own-t")
        db_session.refresh(team)
        assert team.owner_user_id == "mem-ad"
        heir = db_session.query(TeamMember).filter_by(user_id="mem-ad").one()
        assert heir.role == "owner"

    def test_a_solo_team_keeps_its_anonymous_owner(self, db_session):
        _deleted_user(db_session, "solo-t", days_ago=40)
        account_erasure.erase_expired_accounts(db_session, now=NOW)
        assert db_session.get(Team, "team-solo-t").owner_user_id == "solo-t"

    def test_self_deletion_is_refused_while_owning_a_shared_team(self, db_session):
        owner = _deleted_user(db_session, "share-own", days_ago=0, deleted=False)
        db_session.add(
            User(id="share-mem", email="share-mem@example.com", hashed_password="x", is_active=True)
        )
        db_session.add(TeamMember(team_id="team-share-own", user_id="share-mem", role="editor"))
        db_session.commit()

        with pytest.raises(PermissionError, match="Transfer ownership"):
            data_privacy_service.delete_user_account("share-own", db_session)
        db_session.refresh(owner)
        assert owner.is_deleted is False

    def test_owning_a_solo_team_does_not_block_deletion(self, db_session):
        _deleted_user(db_session, "solo-own", days_ago=0, deleted=False)
        out = data_privacy_service.delete_user_account("solo-own", db_session)
        assert out["status"] == "success"


class TestCodexReview991994c:
    def _member(self, db, uid, role, age, *, active=True, deleted=False):
        db.add(
            User(
                id=uid,
                email=f"{uid}@example.com",
                hashed_password="x",
                is_active=active,
                is_deleted=deleted,
            )
        )
        db.add(
            TeamMember(
                team_id="team-heir-t", user_id=uid, role=role, created_at=NOW - timedelta(days=age)
            )
        )

    def test_only_an_active_member_can_inherit(self, db_session):
        _deleted_user(db_session, "heir-t", days_ago=40)
        self._member(db_session, "gone-admin", "admin", 90, active=False, deleted=True)
        self._member(db_session, "off-admin", "admin", 80, active=False)
        self._member(db_session, "live-editor", "editor", 5)
        db_session.commit()

        account_erasure.erase_expired_accounts(db_session, now=NOW)

        team = db_session.get(Team, "team-heir-t")
        db_session.refresh(team)
        assert team.owner_user_id == "live-editor"

    def test_no_eligible_heir_leaves_the_team_and_logs(self, db_session, caplog):
        _deleted_user(db_session, "heir-t", days_ago=40)
        self._member(db_session, "off-only", "admin", 30, active=False)
        db_session.commit()

        with caplog.at_level("WARNING"):
            assert account_erasure.erase_expired_accounts(db_session, now=NOW) == {"erased": 1}

        assert db_session.get(Team, "team-heir-t").owner_user_id == "heir-t"
        assert "keeps its erased owner" in caplog.text

    def test_the_hand_off_locks_the_team_before_reading_members(self, db_session, monkeypatch):
        from backend.services import team_service

        _deleted_user(db_session, "heir-t", days_ago=40)
        self._member(db_session, "live-1", "editor", 5)
        db_session.commit()
        order = []
        real_lock = team_service.lock_team
        monkeypatch.setattr(
            team_service,
            "lock_team",
            lambda db, tid: (order.append(("lock", tid)), real_lock(db, tid)),
        )
        real_min = min
        monkeypatch.setattr(
            account_erasure,
            "min",
            lambda *a, **k: (order.append(("choose", None)), real_min(*a, **k))[1],
            raising=False,
        )

        account_erasure.erase_expired_accounts(db_session, now=NOW)

        assert order == [("lock", "team-heir-t"), ("choose", None)]

    @pytest.mark.parametrize(
        "call",
        [
            lambda ts, db: ts._add_member(db, "team-lk", db.get(User, "lk-new"), "editor"),
            lambda ts, db: ts.change_role(db, "team-lk", "lk-mem", "admin"),
            lambda ts, db: ts.remove_member(db, "team-lk", "lk-mem"),
            lambda ts, db: ts.transfer_ownership(db, "team-lk", "lk-own", "lk-mem"),
        ],
        ids=["add", "change_role", "remove", "transfer"],
    )
    def test_every_membership_change_takes_the_team_lock(self, db_session, monkeypatch, call):
        from backend.services import team_service

        for uid in ("lk-own", "lk-mem", "lk-new"):
            db_session.add(User(id=uid, email=f"{uid}@example.com", hashed_password="x"))
        db_session.add(Team(id="team-lk", name="L", owner_user_id="lk-own"))
        db_session.add(TeamMember(team_id="team-lk", user_id="lk-own", role="owner"))
        db_session.add(TeamMember(team_id="team-lk", user_id="lk-mem", role="editor"))
        db_session.commit()
        locked = []
        real_lock = team_service.lock_team
        monkeypatch.setattr(
            team_service, "lock_team", lambda db, tid: (locked.append(tid), real_lock(db, tid))
        )

        call(team_service, db_session)

        assert locked == ["team-lk"]


class TestCodexReviewE2465ba:
    def test_a_member_reactivated_later_inherits_on_the_next_pass(self, db_session):
        _deleted_user(db_session, "orph-t", days_ago=40)
        db_session.add(
            User(id="dormant", email="dormant@example.com", hashed_password="x", is_active=False)
        )
        db_session.add(TeamMember(team_id="team-orph-t", user_id="dormant", role="admin"))
        db_session.commit()

        account_erasure.erase_expired_accounts(db_session, now=NOW)
        assert db_session.get(Team, "team-orph-t").owner_user_id == "orph-t"

        db_session.get(User, "dormant").is_active = True
        db_session.commit()
        account_erasure.erase_expired_accounts(db_session, now=NOW)

        team = db_session.get(Team, "team-orph-t")
        db_session.refresh(team)
        assert team.owner_user_id == "dormant"
        heir = db_session.query(TeamMember).filter_by(user_id="dormant").one()
        assert heir.role == "owner"

    def test_repair_returns_how_many_teams_moved(self, db_session):
        _deleted_user(db_session, "orph-2", days_ago=40)
        account_erasure.erase_expired_accounts(db_session, now=NOW)  # solo team: stays
        assert account_erasure.repair_orphaned_teams(db_session) == 0

    def test_a_deactivated_but_not_erased_owner_keeps_the_team(self, db_session):
        owner = _deleted_user(db_session, "paused-own", days_ago=0, deleted=False)
        owner.is_active = False
        db_session.add(User(id="pm", email="pm@example.com", hashed_password="x", is_active=True))
        db_session.add(TeamMember(team_id="team-paused-own", user_id="pm", role="admin"))
        db_session.commit()

        assert account_erasure.repair_orphaned_teams(db_session) == 0
        assert db_session.get(Team, "team-paused-own").owner_user_id == "paused-own"

    def test_one_bad_team_does_not_stop_the_repair(self, db_session, monkeypatch):
        _deleted_user(db_session, "orph-x", days_ago=40)
        account_erasure.erase_expired_accounts(db_session, now=NOW)

        def boom(*a, **k):
            raise RuntimeError("lock timeout")

        monkeypatch.setattr(account_erasure, "_hand_off_owned_teams", boom)
        assert account_erasure.repair_orphaned_teams(db_session) == 0


class TestCodexReviewD10ae95:
    def test_an_active_owner_with_a_lookalike_email_keeps_the_team(self, db_session):
        db_session.add(
            User(
                id="looky",
                email="erased-looky@erased.invalid",
                hashed_password="x",
                is_active=True,
            )
        )
        db_session.add(Team(id="team-looky", name="L", owner_user_id="looky"))
        db_session.add(TeamMember(team_id="team-looky", user_id="looky", role="owner"))
        db_session.add(
            User(id="lk-m", email="lk-m@example.com", hashed_password="x", is_active=True)
        )
        db_session.add(TeamMember(team_id="team-looky", user_id="lk-m", role="admin"))
        db_session.commit()

        assert account_erasure.repair_orphaned_teams(db_session) == 0
        assert db_session.get(Team, "team-looky").owner_user_id == "looky"
        assert not account_erasure.is_erased(db_session.get(User, "looky"))

    def test_a_deleted_account_with_a_lookalike_email_is_still_erased(self, db_session):
        user = _deleted_user(db_session, "look2", days_ago=40)
        user.email = "someone@erased.invalid"
        db_session.commit()

        assert account_erasure.erase_expired_accounts(db_session, now=NOW) == {"erased": 1}
        assert db_session.get(User, "look2").email == "erased-look2@erased.invalid"
