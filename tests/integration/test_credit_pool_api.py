"""Bug #316 (API): /api/credits/balance reports the shared instance pool."""

import pytest
from fastapi.testclient import TestClient

from backend.main import app
from backend.models import User
from backend.services import credit_lots
from backend.utils.auth import create_access_token, get_password_hash


@pytest.fixture
def client(db_session):
    return TestClient(app)


def _user(db, uid, credits=0, purchased=0):
    u = User(
        id=uid,
        email=f"{uid}@example.com",
        hashed_password=get_password_hash("pw-123456"),
        full_name=uid,
        is_active=True,
        total_credits_purchased=purchased,
        credit_balance=0,
    )
    db.add(u)
    db.commit()
    if credits:
        credit_lots.grant(db, uid, credits, source="test")
        db.commit()
    return u


def _hdr(u):
    return {"Authorization": f"Bearer {create_access_token(data={'sub': u.id})}"}


def test_balance_is_the_pool_for_every_user(client, db_session):
    a = _user(db_session, "pool-a", credits=0)
    b = _user(db_session, "pool-b", credits=500, purchased=500)
    ra = client.get("/api/credits/balance", headers=_hdr(a)).json()
    rb = client.get("/api/credits/balance", headers=_hdr(b)).json()
    assert ra["balance"] == rb["balance"] == 500
    assert ra["total_purchased"] == rb["total_purchased"] == 500  # instance-wide
