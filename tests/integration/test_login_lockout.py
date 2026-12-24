"""
issue-013: login lockout after repeated failures for one email from one IP.

QA reported the lockout "not triggering"; it spread 13 attempts over two addresses.
This pins the real contract: 10 failures per (email, IP) per hour, then 429 with Retry-After.
Rate-limit state is reset per test by the autouse fixture in tests/integration/conftest.py.
"""

from fastapi.testclient import TestClient

from backend.main import app

WRONG_PASSWORD = "wrong-password"  # pragma: allowlist secret


def _attempt(client: TestClient, email: str):
    return client.post("/api/auth/login", json={"email": email, "password": WRONG_PASSWORD})


def test_eleventh_failed_login_same_email_is_429(db_session):
    client = TestClient(app)
    email = "lockout-issue013@example.com"

    for attempt in range(10):
        assert _attempt(client, email).status_code == 401, f"attempt {attempt + 1}"

    response = _attempt(client, email)
    assert response.status_code == 429
    assert int(response.headers["Retry-After"]) > 0
