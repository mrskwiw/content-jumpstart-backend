"""QA-1223 task 15: engagement overview flags demo data (issue-016)."""

from backend.models import User
from backend.utils.auth import create_access_token, get_password_hash

PW = "Zx9!qWmp7Kt#"  # pragma: allowlist secret


def _user(db, uid):
    u = User(
        id=uid,
        email=f"{uid}@example.com",
        hashed_password=get_password_hash(PW),
        full_name="Op",
        is_active=True,
    )
    db.add(u)
    db.commit()
    db.refresh(u)
    return u


def _hdr(user):
    return {"Authorization": f"Bearer {create_access_token(data={'sub': user.id})}"}


def test_overview_flags_demo_data_in_dry_run(client, db_session, monkeypatch):
    monkeypatch.setenv("ANALYTICS_DRY_RUN", "true")
    u = _user(db_session, "user-t15-d")
    r = client.get("/api/analytics/overview", headers=_hdr(u))
    assert r.status_code == 200
    assert r.json()["is_demo"] is True


def test_overview_not_demo_when_real_collection(client, db_session, monkeypatch):
    monkeypatch.setenv("ANALYTICS_DRY_RUN", "false")
    u = _user(db_session, "user-t15-e")
    r = client.get("/api/analytics/overview", headers=_hdr(u))
    assert r.json()["is_demo"] is False
