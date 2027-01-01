"""QA-1223 task 15: payments-off honesty (issue-021)."""

from backend.config import settings
from backend.models import User
from backend.models.credit import CreditPackage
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


def _package(db):
    pkg = CreditPackage(id="pkg-t15", name="Starter", credits=100, price_usd=200.0, is_active=True)
    db.add(pkg)
    db.commit()
    return pkg


def test_checkout_without_stripe_config_is_503_with_reason(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "STRIPE_SECRET_KEY", "")
    u = _user(db_session, "user-t15-a")
    _package(db_session)
    r = client.post(
        "/api/stripe/checkout",
        json={
            "package_id": "pkg-t15",
            "success_url": "https://x.test/ok",
            "cancel_url": "https://x.test/no",
            "accepted_terms": True,
        },
        headers=_hdr(u),
    )
    assert r.status_code == 503, r.text
    assert r.json()["detail"] == "Payments are not configured on this server"


def test_stripe_config_reports_disabled_and_leaks_no_secrets(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "STRIPE_SECRET_KEY", "")
    u = _user(db_session, "user-t15-b")
    r = client.get("/api/stripe/config", headers=_hdr(u))
    assert r.status_code == 200, r.text
    assert r.json() == {"enabled": False}


def test_stripe_config_reports_enabled_without_secret(client, db_session, monkeypatch):
    monkeypatch.setattr(
        settings, "STRIPE_SECRET_KEY", "sk_test_dummy_value"
    )  # pragma: allowlist secret
    # Payments count as on only with the webhook secret too (BUGS #370).
    monkeypatch.setattr(
        settings, "STRIPE_WEBHOOK_SECRET", "whsec_dummy_value"
    )  # pragma: allowlist secret
    u = _user(db_session, "user-t15-c")
    r = client.get("/api/stripe/config", headers=_hdr(u))
    assert r.status_code == 200
    assert r.json() == {"enabled": True}
    assert "sk_test" not in r.text
    assert "whsec" not in r.text
