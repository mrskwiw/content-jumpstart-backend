"""MEDIA-WIZARD-01 step 2: per-type availability on GET /api/media/pipelines.

Each pipeline reports its own ``available`` flag. Regular users get a generic
reason; superusers also see which environment variable is missing. Key values are
never returned. ``/generate`` refuses a type this instance cannot run.
"""

import pytest

from backend.models import User
from backend.services.media import availability, orchestrator
from backend.utils.auth import create_access_token, get_password_hash

PW = "Zx9!qWmp7Kt#"  # pragma: allowlist secret
SECRET_VALUE = "bfl-test-value-should-never-leak"  # pragma: allowlist secret

ALL_KEYS = sorted({k for keys in availability.PROVIDER_ENV_KEYS.values() for k in keys})


def _user(db, uid, superuser=False):
    u = User(
        id=uid,
        email=f"{uid}@example.com",
        hashed_password=get_password_hash(PW),
        full_name="Op",
        is_active=True,
        is_superuser=superuser,
    )
    db.add(u)
    db.commit()
    return u


def _hdr(user):
    return {"Authorization": f"Bearer {create_access_token(data={'sub': user.id})}"}


@pytest.fixture
def no_keys(monkeypatch):
    monkeypatch.delenv("MEDIA_DRY_RUN", raising=False)
    for k in ALL_KEYS:
        monkeypatch.delenv(k, raising=False)
    return monkeypatch


def _get(client, user):
    r = client.get("/api/media/pipelines", headers=_hdr(user))
    assert r.status_code == 200, r.text
    return r.json()


def test_every_provider_in_every_pipeline_declares_its_keys():
    providers = {p for stages in orchestrator.PIPELINES.values() for _, p in stages}
    sample = orchestrator._build_cinematic({"scenes": ["s"], "script": "vo"})
    providers |= {s.provider for s in sample}
    missing = providers - set(availability.PROVIDER_ENV_KEYS)
    assert not missing, f"declare env keys for: {missing}"


def test_requires_login(client):
    assert client.get("/api/media/pipelines").status_code in (401, 403)


def test_lists_every_type_including_standalone_audio(client, db_session, no_keys):
    body = _get(client, _user(db_session, "u-list"))
    names = set(body["availability"])
    assert {"gen_image", "audio_clean", "audio_master", "dub", "cinematic"} <= names
    assert set(orchestrator.PIPELINES) <= names
    assert body["image_credits"] == 10


def test_reports_dry_run_flag(client, db_session, no_keys):
    """Bug #307: the UI needs to know when no real media/spend happens."""
    assert _get(client, _user(db_session, "u-dry-off"))["dry_run"] is False
    no_keys.setenv("MEDIA_DRY_RUN", "true")
    assert _get(client, _user(db_session, "u-dry-on"))["dry_run"] is True


def test_nothing_available_without_keys(client, db_session, no_keys):
    body = _get(client, _user(db_session, "u-none"))
    assert all(not v["available"] for v in body["availability"].values())


def test_flux_key_turns_on_images_only(client, db_session, no_keys):
    no_keys.setenv("BFL_API_KEY", SECRET_VALUE)
    av = _get(client, _user(db_session, "u-flux"))["availability"]
    assert av["gen_image"]["available"] is True
    assert av["gen_image"]["reason"] is None
    for name in ("talking_head", "cinematic", "audio_clean", "audio_master", "dub"):
        assert av[name]["available"] is False, name


def test_dry_run_turns_everything_on(client, db_session, no_keys):
    no_keys.setenv("MEDIA_DRY_RUN", "true")
    av = _get(client, _user(db_session, "u-dry"))["availability"]
    assert all(v["available"] for v in av.values())


def test_regular_user_gets_generic_reason_only(client, db_session, no_keys):
    body = _get(client, _user(db_session, "u-generic"))
    entry = body["availability"]["gen_image"]
    assert entry["reason"] == availability.GENERIC_REASON
    assert entry.get("missing_env") is None
    assert "BFL_API_KEY" not in str(body)


def test_admin_sees_missing_env_name_but_never_values(client, db_session, no_keys):
    no_keys.setenv("ELEVENLABS_API_KEY", SECRET_VALUE)
    body = _get(client, _user(db_session, "u-admin", superuser=True))
    av = body["availability"]
    assert av["gen_image"]["missing_env"] == ["BFL_API_KEY"]
    assert "BFL_API_KEY" in av["gen_image"]["reason"]
    # talking_head needs ElevenLabs (set) + HeyGen (missing): only the missing one.
    assert av["talking_head"]["missing_env"] == ["HEYGEN_API_KEY"]
    assert SECRET_VALUE not in str(body)


def test_generate_refuses_unavailable_type(client, db_session, no_keys):
    u = _user(db_session, "u-refuse")
    r = client.post(
        "/api/media/generate",
        json={"kind": "gen_image", "spec": {"prompt": "a lighthouse"}, "confirm": True},
        headers=_hdr(u),
    )
    assert r.status_code == 400
    assert "BFL_API_KEY" not in r.text
    from backend.models.media import MediaJob

    assert db_session.query(MediaJob).filter_by(user_id=u.id).count() == 0


# ── Codex review of 11a4dff: cinematic is checked against the real request ──────


def test_cinematic_discovery_needs_only_the_required_stages(client, db_session, no_keys):
    # Clips (Kling) + stitching (ffmpeg) are the required core; voiceover and
    # lip-sync are optional per request, so they don't govern the listing.
    no_keys.setenv("KLING_API_KEY", SECRET_VALUE)
    av = _get(client, _user(db_session, "u-cine-disc"))["availability"]
    assert av["cinematic"]["available"] is True


def test_cinematic_without_voiceover_needs_no_elevenlabs(no_keys):
    no_keys.setenv("KLING_API_KEY", SECRET_VALUE)
    assert availability.is_available("cinematic", {"prompt": "x"}) is True


def test_cinematic_lipsync_request_needs_sync_key(client, db_session, no_keys):
    no_keys.setenv("KLING_API_KEY", SECRET_VALUE)
    no_keys.setenv("ELEVENLABS_API_KEY", SECRET_VALUE)
    spec = {"prompt": "x", "script": "hello", "lipsync": True}
    assert availability.is_available("cinematic", spec) is False
    u = _user(db_session, "u-cine-lip")
    r = client.post(
        "/api/media/generate",
        json={"pipeline": "cinematic", "spec": spec, "confirm": True},
        headers=_hdr(u),
    )
    assert r.status_code == 400
    from backend.models.media import MediaJob

    assert db_session.query(MediaJob).filter_by(user_id=u.id).count() == 0
