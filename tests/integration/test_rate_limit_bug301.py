"""
Bug #301 - rate limits tripped during normal browsing, and the 429 lied about them.

Live evidence (2026-12-19): ``GET /api/clients/?archived=false`` and ``GET /api/projects/``
answered 429 with ``x-ratelimit-limit: 10`` / ``retry-after: 3600`` although both routes
are decorated ``100/hour``, and the reset slid forward on every blocked retry.

Root causes these tests pin:
1. The 429 handler hard-coded ``X-RateLimit-Limit: 10`` and computed the reset as
   ``now + 3600`` on every response, whatever limit actually tripped.
2. Read routes were capped at 100/hour, which one operator's SPA session exhausts.
3. ``request.state.user`` was never set, so every "per-user" limit was really per-IP:
   users behind one NAT/office shared one bucket.
4. The IP key trusted the FIRST ``X-Forwarded-For`` entry, which the client controls.
"""

import time
from unittest.mock import patch

import pytest

from backend.utils.auth import create_access_token, get_password_hash

WRONG_PASSWORD = "wrong-password"  # pragma: allowlist secret
NEW_PASSWORD = "N3w-Passw0rd!xyz"  # pragma: allowlist secret
MFA_PASSWORD = "StrongPassw0rd!"  # pragma: allowlist secret
LOGIN_PER_EMAIL_CAP = 50  # literal: the looser per-email cap across IPs (fix round 1)


@pytest.fixture
def auth_headers(test_user_headers):
    """Alias for the shared JWT header fixture."""
    return test_user_headers


@pytest.fixture
def second_user_headers(db_session):
    """JWT headers for a second user (same client IP as the first in TestClient)."""
    from backend.models import User

    user = User(
        id="user-bug301-b",
        email="bug301b@example.com",
        hashed_password=get_password_hash("testpass123"),
        full_name="Bug 301 B",
        is_active=True,
        is_superuser=False,
    )
    db_session.add(user)
    db_session.commit()
    token = create_access_token(data={"sub": user.id})
    return {"Authorization": f"Bearer {token}"}


def _trip_forgot_password(client, headers=None):
    """Hit the 5/hour forgot-password route until it answers 429; return that response."""
    response = None
    for _ in range(6):
        response = client.post(
            "/api/auth/forgot-password",
            json={"email": "nobody@example.com"},
            headers=headers or {},
        )
    return response


class TestHonest429:
    def test_429_reports_the_limit_that_actually_tripped(self, client, db_session):
        response = _trip_forgot_password(client)
        assert response.status_code == 429
        # forgot-password is 5/hour - the old handler always claimed 10.
        assert response.headers["X-RateLimit-Limit"] == "5"
        assert response.headers["X-RateLimit-Remaining"] == "0"
        retry_after = int(response.headers["Retry-After"])
        assert 0 < retry_after <= 3600
        body = response.json()["error"]
        assert body["retry_after"] == retry_after
        assert body["limit"] == "5 per 1 hour"

    def test_reset_does_not_slide_forward_on_blocked_retries(self, client, db_session):
        first = _trip_forgot_password(client)
        assert first.status_code == 429
        time.sleep(1.1)
        second = client.post("/api/auth/forgot-password", json={"email": "nobody@example.com"})
        assert second.status_code == 429
        # Fixed window: the reset is when the window opened + 1h, not "now + 1h".
        assert int(second.headers["X-RateLimit-Reset"]) <= int(first.headers["X-RateLimit-Reset"])
        assert int(second.headers["Retry-After"]) < int(first.headers["Retry-After"])


class TestReadLimits:
    @pytest.mark.parametrize("path", ["/api/clients/?archived=false", "/api/projects/"])
    def test_150_rapid_authenticated_list_gets_all_succeed(
        self, client, test_user, auth_headers, path
    ):
        for i in range(150):
            response = client.get(path, headers=auth_headers)
            assert response.status_code == 200, f"request {i + 1} -> {response.status_code}"


class TestPerUserKeying:
    def test_users_sharing_an_ip_do_not_share_a_bucket(
        self, client, test_user, auth_headers, second_user_headers
    ):
        # change-password is 20/hour per user; exhaust it for user A with wrong passwords.
        payload = {"current_password": WRONG_PASSWORD, "new_password": NEW_PASSWORD}
        statuses = [
            client.post("/api/auth/change-password", json=payload, headers=auth_headers).status_code
            for _ in range(21)
        ]
        assert statuses[-1] == 429
        assert 429 not in statuses[:-1]

        # User B, same TestClient IP, still has a full bucket.
        response = client.post(
            "/api/auth/change-password", json=payload, headers=second_user_headers
        )
        assert response.status_code != 429


class TestForgedForwardedFor:
    def test_rotating_a_forged_first_xff_entry_cannot_evade_the_login_limit(
        self, client, db_session
    ):
        with patch("backend.config.settings.DEBUG_MODE", False):
            statuses = []
            for i in range(11):
                # The client forges the first entry; the trusted proxy appends the real IP.
                headers = {"X-Forwarded-For": f"1.2.3.{i}, 203.0.113.9"}
                statuses.append(
                    client.post(
                        "/api/auth/login",
                        json={"email": "test@example.com", "password": WRONG_PASSWORD},
                        headers=headers,
                    ).status_code
                )
        assert statuses[-1] == 429
        assert 429 not in statuses[:-1]


class TestListRouteReportsItsOwnLimit:
    def test_exhausted_client_list_reports_the_read_tier_not_10(
        self, client, test_user, auth_headers
    ):
        """The live symptom: a list route answered 429 claiming ``limit: 10``."""
        amount = 600  # the read tier (READ_LIMIT = "600/minute"); literal so HEAD can run it
        response = None
        for _ in range(amount + 1):
            response = client.get("/api/clients/?archived=false", headers=auth_headers)
            if response.status_code == 429:
                break
        assert response is not None and response.status_code == 429
        assert response.headers["X-RateLimit-Limit"] == str(amount)
        assert 0 < int(response.headers["Retry-After"]) <= 60


class TestLoginKeyedByAccount:
    def test_rotating_real_ips_cannot_evade_the_per_email_login_cap(self, client, test_user):
        """Guesses against one email share a looser 50/hour cap across client IPs (fix 1)."""
        with patch("backend.config.settings.DEBUG_MODE", False):
            statuses = [
                client.post(
                    "/api/auth/login",
                    json={"email": test_user.email, "password": WRONG_PASSWORD},
                    # A genuinely different client IP each time.
                    headers={
                        "CF-Connecting-IP": f"198.51.100.{i}",
                        "X-Forwarded-For": f"198.51.100.{i}",
                    },
                ).status_code
                for i in range(LOGIN_PER_EMAIL_CAP + 1)
            ]
        assert 429 not in statuses[:-1]
        assert statuses[-1] == 429

    def test_one_account_locked_does_not_block_another_account(self, client, test_user):
        """The per-account bucket is per account; the IP guard (30/hour) is not hit."""
        for _ in range(11):
            client.post(
                "/api/auth/login", json={"email": test_user.email, "password": WRONG_PASSWORD}
            )
        response = client.post(
            "/api/auth/login",
            json={"email": "someone-else@example.com", "password": WRONG_PASSWORD},
        )
        assert response.status_code == 401

    def test_ip_spray_guard_caps_attempts_across_accounts(self, client, db_session):
        """30/hour per client IP across accounts (unknown emails key per IP at 10)."""
        from backend.models import User

        for n in range(4):
            db_session.add(
                User(
                    id=f"user-spray-{n}",
                    email=f"spray{n}@example.com",
                    hashed_password=get_password_hash("testpass123"),
                    full_name="Spray",
                    is_active=True,
                    is_superuser=False,
                )
            )
        db_session.commit()
        statuses = [
            client.post(
                "/api/auth/login",
                json={"email": f"spray{i % 4}@example.com", "password": WRONG_PASSWORD},
            ).status_code
            for i in range(31)
        ]
        assert 429 not in statuses[:-1]
        assert statuses[-1] == 429


class TestDeleteAccountKeyedByUser:
    def test_delete_account_password_guard_is_per_user(
        self, client, test_user, auth_headers, second_user_headers
    ):
        statuses = [
            client.request(
                "DELETE",
                "/api/privacy/account",
                json={"password": WRONG_PASSWORD},
                headers=auth_headers,
            ).status_code
            for _ in range(21)
        ]
        assert 429 not in statuses[:-1]
        assert statuses[-1] == 429

        response = client.request(
            "DELETE",
            "/api/privacy/account",
            json={"password": WRONG_PASSWORD},
            headers=second_user_headers,
        )
        assert response.status_code == 403


def _login_status(client, email, ip=None):
    """POST a wrong-password login for ``email`` (optionally from client IP ``ip``)."""
    headers = {"CF-Connecting-IP": ip} if ip else {}
    return client.post(
        "/api/auth/login",
        json={"email": email, "password": WRONG_PASSWORD},
        headers=headers,
    ).status_code


class TestLoginNoEnumerationOracle:
    """Fix round 1, finding 1: the limit must not reveal whether an email has an account."""

    def test_after_exhausting_an_unknown_email_known_and_unknown_emails_answer_alike(
        self, client, test_user
    ):
        statuses = [_login_status(client, "ghost-a@example.com") for _ in range(11)]
        assert 429 not in statuses[:-1]
        assert statuses[-1] == 429
        unknown = _login_status(client, "ghost-b@example.com")
        known = _login_status(client, test_user.email)
        assert unknown == known

    def test_known_and_unknown_emails_exhaust_identically(self, client, test_user):
        unknown = [_login_status(client, "ghost-c@example.com") for _ in range(11)]
        known = [_login_status(client, test_user.email) for _ in range(11)]
        assert unknown == known

    def test_email_case_and_whitespace_variants_share_one_bucket(self, client, test_user):
        variants = ["Test@Example.com", "TEST@example.com", "test@EXAMPLE.COM"]
        statuses = [_login_status(client, variants[i % 3]) for i in range(11)]
        assert 429 not in statuses[:-1]
        assert statuses[-1] == 429


class TestLoginLockoutResistance:
    """Fix round 1, finding 1: one attacker IP cannot lock the owner out for an hour."""

    def test_attacker_ip_exhausting_an_account_does_not_lock_out_the_owner_elsewhere(
        self, client, test_user
    ):
        with patch("backend.config.settings.DEBUG_MODE", False):
            attacker = [_login_status(client, test_user.email, "203.0.113.66") for _ in range(11)]
            assert 429 not in attacker[:-1]
            assert attacker[-1] == 429
            # The owner, from their own IP, still gets a real answer (wrong password -> 401).
            assert _login_status(client, test_user.email, "198.51.100.7") == 401


class TestMfaLimitsKeyedByUser:
    """Fix round 1, finding 2: MFA guess budgets are per user, not per client IP."""

    @staticmethod
    def _mfa_user(db_session, uid, enabled):
        from backend.models import User
        from backend.services.mfa_service import MFAService

        _, hashed = MFAService.generate_backup_codes()
        user = User(
            id=uid,
            email=f"{uid}@example.com",
            hashed_password=get_password_hash(MFA_PASSWORD),
            full_name=uid,
            is_active=True,
            is_superuser=False,
            email_verified=True,
            mfa_secret=MFAService.generate_secret(),
            mfa_backup_codes=hashed,
            mfa_enabled=enabled,
        )
        db_session.add(user)
        db_session.commit()
        return {"Authorization": f"Bearer {create_access_token(data={'sub': uid})}"}

    def test_mfa_verify_budget_survives_rotating_client_ips(self, client, db_session):
        headers = self._mfa_user(db_session, "mfa-verify-301", enabled=False)
        statuses = []
        with patch("backend.config.settings.DEBUG_MODE", False):
            for i in range(11):
                ip = f"198.51.100.{i}"
                statuses.append(
                    client.post(
                        "/api/mfa/verify",
                        json={"token": "000000"},
                        headers={**headers, "CF-Connecting-IP": ip, "X-Forwarded-For": ip},
                    ).status_code
                )
        assert 429 not in statuses[:-1]
        assert statuses[-1] == 429

    def test_mfa_enroll_budget_survives_rotating_client_ips(self, client, db_session):
        headers = self._mfa_user(db_session, "mfa-enroll-301", enabled=False)
        statuses = []
        with patch("backend.config.settings.DEBUG_MODE", False):
            for i in range(6):
                ip = f"198.51.100.{i}"
                statuses.append(
                    client.post(
                        "/api/mfa/enroll",
                        headers={**headers, "CF-Connecting-IP": ip},
                    ).status_code
                )
        assert 429 not in statuses[:-1]
        assert statuses[-1] == 429

    def test_mfa_disable_password_guess_budget_is_per_user(self, client, db_session):
        headers = self._mfa_user(db_session, "mfa-disable-301", enabled=True)
        statuses = []
        with patch("backend.config.settings.DEBUG_MODE", False):
            for i in range(6):
                ip = f"198.51.100.{i}"
                statuses.append(
                    client.post(
                        "/api/mfa/disable",
                        json={"password": WRONG_PASSWORD, "code": "000000"},
                        headers={**headers, "CF-Connecting-IP": ip},
                    ).status_code
                )
        assert statuses[:-1] == [401] * 5
        assert statuses[-1] == 429

    def test_backup_code_regeneration_budget_is_per_user(self, client, db_session):
        headers = self._mfa_user(db_session, "mfa-regen-301", enabled=True)
        statuses = []
        with patch("backend.config.settings.DEBUG_MODE", False):
            for i in range(6):
                ip = f"198.51.100.{i}"
                statuses.append(
                    client.post(
                        "/api/mfa/backup-codes/regenerate",
                        json={"token": "000000"},
                        headers={**headers, "CF-Connecting-IP": ip},
                    ).status_code
                )
        assert 429 not in statuses[:-1]
        assert statuses[-1] == 429


class TestHandlerSurvivesStorageErrors:
    """Fix round 1 minor: a storage error while reading the window must not turn 429 into 500."""

    def test_window_stats_failure_falls_back_to_now_plus_expiry(self, client, db_session):
        from limits.strategies import FixedWindowRateLimiter

        for _ in range(5):
            client.post("/api/auth/forgot-password", json={"email": "nobody@example.com"})
        with patch.object(
            FixedWindowRateLimiter, "get_window_stats", side_effect=ConnectionError("redis down")
        ):
            before = int(time.time())
            response = client.post(
                "/api/auth/forgot-password", json={"email": "nobody@example.com"}
            )
        assert response.status_code == 429
        reset = int(response.headers["X-RateLimit-Reset"])
        assert before + 3600 <= reset <= int(time.time()) + 3600


class TestLoginSecondFactorBudget:
    """Codex review of a86a775: the 50/hour per-email cap must not widen TOTP guessing.

    With a stolen password, login also checks the second factor. Second-factor code
    attempts get their own per-account budget (10/hour), shared across client IPs.
    """

    def test_failed_mfa_codes_are_capped_per_account_across_ips(self, client, db_session):
        import pyotp

        from backend.models import User
        from backend.services.mfa_service import MFAService

        secret = MFAService.generate_secret()
        _, hashed = MFAService.generate_backup_codes()
        db_session.add(
            User(
                id="mfa-login-301",
                email="mfa-login-301@example.com",
                hashed_password=get_password_hash(MFA_PASSWORD),
                full_name="MFA login",
                is_active=True,
                is_superuser=False,
                email_verified=True,
                mfa_secret=secret,
                mfa_backup_codes=hashed,
                mfa_enabled=True,
            )
        )
        db_session.commit()
        live = pyotp.TOTP(secret).now()
        wrong = "000000" if live != "000000" else "111111"

        def attempt(code, i):
            return client.post(
                "/api/auth/login",
                json={
                    "email": "mfa-login-301@example.com",
                    "password": MFA_PASSWORD,
                    "totp_code": code,
                },
                headers={"CF-Connecting-IP": f"198.51.100.{i}"},
            )

        with patch("backend.config.settings.DEBUG_MODE", False):
            statuses = [attempt(wrong, i).status_code for i in range(11)]
            assert statuses[:-1] == [401] * 10
            assert statuses[-1] == 429
            # Once exhausted, even the right code is refused: otherwise guessing goes on.
            refused = attempt(pyotp.TOTP(secret).now(), 50)
        assert refused.status_code == 429
        assert int(refused.headers["Retry-After"]) > 0

    def test_attempt_is_reserved_before_the_code_is_verified(self, client, db_session):
        """Codex review of 120313c: test-then-hit let concurrent guesses slip past the cap.

        The attempt must be counted atomically BEFORE verification, so parallel requests
        cannot all pass the check before any failure is recorded.
        """
        from backend.models import User
        from backend.services.mfa_service import MFAService
        from backend.utils.http_rate_limiter import LOGIN_MFA_FAILURE_LIMIT, strict_limiter

        _, hashed = MFAService.generate_backup_codes()
        db_session.add(
            User(
                id="mfa-reserve-301",
                email="mfa-reserve-301@example.com",
                hashed_password=get_password_hash(MFA_PASSWORD),
                full_name="MFA reserve",
                is_active=True,
                is_superuser=False,
                email_verified=True,
                mfa_secret=MFAService.generate_secret(),
                mfa_backup_codes=hashed,
                mfa_enabled=True,
            )
        )
        db_session.commit()
        seen = []

        def spy(user, code):
            stats = strict_limiter.limiter.get_window_stats(
                LOGIN_MFA_FAILURE_LIMIT, "login-mfa", "mfa-reserve-301"
            )
            seen.append(stats.remaining)
            return False

        with patch("backend.routers.auth.mfa_service.verify_credential", side_effect=spy):
            response = client.post(
                "/api/auth/login",
                json={
                    "email": "mfa-reserve-301@example.com",
                    "password": MFA_PASSWORD,
                    "totp_code": "000000",
                },
            )
        assert response.status_code == 401
        assert seen == [LOGIN_MFA_FAILURE_LIMIT.amount - 1]
