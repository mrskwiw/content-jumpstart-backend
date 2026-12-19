"""MEDIA-FOLLOWUPS B: PUT /api/distribution/scheduled/{id}/media (Calendar attach/remove).

One test per rule, in the brief's order, plus the happy paths, the scheduled-post output
fields, and the race against the scheduler's claim.
"""

from datetime import datetime, timedelta, timezone

from sqlalchemy import text

from backend.models import Client, Project, Run, User
from backend.models.distribution import ScheduledPost
from backend.models.media import MediaAsset, MediaJob
from backend.models.post import Post
from backend.services.distribution import orchestrator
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
    return u


def _hdr(user):
    return {"Authorization": f"Bearer {create_access_token(data={'sub': user.id})}"}


def _asset(db, uid, aid, mime="image/png", job_kind="gen_image", kind="final"):
    """Production shape: outputs are kind final/clip; the job kind says what produced them."""
    db.add(MediaJob(id=f"job-{aid}", user_id=uid, kind=job_kind, provider="stub", status="done"))
    db.add(
        MediaAsset(
            id=aid, user_id=uid, job_id=f"job-{aid}", kind=kind, url="https://x/a.png", mime=mime
        )
    )
    db.commit()
    return aid


def _linked_post(db, uid, tag, post_format="image"):
    db.add(Client(id=f"cl-{tag}", user_id=uid, name="Acme"))
    db.add(
        Project(
            id=f"pr-{tag}", user_id=uid, client_id=f"cl-{tag}", name="P", templates=[], status="qa"
        )
    )
    db.add(Run(id=f"run-{tag}", project_id=f"pr-{tag}", status="completed"))
    db.add(
        Post(
            id=f"post-{tag}",
            project_id=f"pr-{tag}",
            run_id=f"run-{tag}",
            content="caption",
            post_format=post_format,
        )
    )
    db.commit()
    return f"post-{tag}"


def _sp(db, uid, sid, *, platform="stub", status="pending", minutes=120, post_id=None, media=None):
    sp = ScheduledPost(
        id=sid,
        user_id=uid,
        platform=platform,
        content="caption",
        scheduled_for=datetime.now(timezone.utc) + timedelta(minutes=minutes),
        status=status,
        retry_count=0,
        post_id=post_id,
        media_url=media,
    )
    db.add(sp)
    db.commit()
    return sid


def _put(client, user, sid, asset_id):
    return client.put(
        f"/api/distribution/scheduled/{sid}/media",
        json={"media_asset_id": asset_id},
        headers=_hdr(user),
    )


def test_someone_elses_post_is_404(client, db_session):
    owner, other = _user(db_session, "am-o1"), _user(db_session, "am-x1")
    _sp(db_session, owner.id, "sp-am1")
    r = _put(client, other, "sp-am1", None)
    assert r.status_code == 404
    assert r.json()["detail"] == "Scheduled post not found"


def test_post_that_is_not_pending_is_409(client, db_session):
    u = _user(db_session, "am-u2")
    _sp(db_session, u.id, "sp-am2", status="posted")
    r = _put(client, u, "sp-am2", None)
    assert r.status_code == 409
    assert r.json()["detail"] == "This post is no longer waiting to publish"


def test_too_close_to_publish_time_is_409(client, db_session):
    u = _user(db_session, "am-u3")
    _sp(db_session, u.id, "sp-am3", minutes=30)  # exactly at the cutoff is already too close
    r = _put(client, u, "sp-am3", None)
    assert r.status_code == 409
    assert r.json()["detail"] == "Too close to publish time to change the image"


def test_status_rule_runs_before_the_cutoff_rule(client, db_session):
    u = _user(db_session, "am-u3b")
    _sp(db_session, u.id, "sp-am3b", status="posting", minutes=1)
    r = _put(client, u, "sp-am3b", None)
    assert r.json()["detail"] == "This post is no longer waiting to publish"


def test_platform_without_image_support_is_400(client, db_session):
    u = _user(db_session, "am-u4")
    _sp(db_session, u.id, "sp-am4", platform="tiktok")
    aid = _asset(db_session, u.id, "as-am4")
    r = _put(client, u, "sp-am4", aid)
    assert r.status_code == 400
    assert "can't publish an image" in r.json()["detail"]


def test_asset_not_owned_is_404(client, db_session):
    u, other = _user(db_session, "am-u5"), _user(db_session, "am-x5")
    _sp(db_session, u.id, "sp-am5")
    aid = _asset(db_session, other.id, "as-am5")
    r = _put(client, u, "sp-am5", aid)
    assert r.status_code == 404
    assert r.json()["detail"] == "Image not found"
    assert db_session.get(ScheduledPost, "sp-am5").media_url is None


def test_removing_the_image_of_an_image_post_is_400(client, db_session):
    u = _user(db_session, "am-u6")
    aid = _asset(db_session, u.id, "as-am6")
    pid = _linked_post(db_session, u.id, "am6")
    _sp(db_session, u.id, "sp-am6", post_id=pid, media=f"media-asset://{aid}")
    r = _put(client, u, "sp-am6", None)
    assert r.status_code == 400
    assert r.json()["detail"] == "An image post needs its image"
    assert db_session.get(ScheduledPost, "sp-am6").media_url == f"media-asset://{aid}"


def test_attach_sets_media_ref(client, db_session):
    u = _user(db_session, "am-u7")
    aid = _asset(db_session, u.id, "as-am7")
    _sp(db_session, u.id, "sp-am7")
    r = _put(client, u, "sp-am7", aid)
    assert r.status_code == 200, r.text
    assert r.json()["has_media"] is True
    assert "media_url" not in r.json()
    db_session.expire_all()
    assert db_session.get(ScheduledPost, "sp-am7").media_url == f"media-asset://{aid}"


def test_remove_media_on_text_post(client, db_session):
    u = _user(db_session, "am-u8")
    aid = _asset(db_session, u.id, "as-am8")
    pid = _linked_post(db_session, u.id, "am8", post_format="text")
    _sp(db_session, u.id, "sp-am8", post_id=pid, media=f"media-asset://{aid}")
    r = _put(client, u, "sp-am8", None)
    assert r.status_code == 200, r.text
    assert r.json()["has_media"] is False
    db_session.expire_all()
    assert db_session.get(ScheduledPost, "sp-am8").media_url is None


def test_out_includes_post_id_and_has_media(client, db_session):
    u = _user(db_session, "am-u9")
    aid = _asset(db_session, u.id, "as-am9")
    pid = _linked_post(db_session, u.id, "am9", post_format="text")
    _sp(db_session, u.id, "sp-am9a", post_id=pid, media=f"media-asset://{aid}")
    _sp(db_session, u.id, "sp-am9b")
    rows = {r["id"]: r for r in client.get("/api/distribution/queue", headers=_hdr(u)).json()}
    assert rows["sp-am9a"]["post_id"] == pid and rows["sp-am9a"]["has_media"] is True
    assert rows["sp-am9b"]["post_id"] is None and rows["sp-am9b"]["has_media"] is False


def test_attach_loses_race_to_scheduler_claim(client, db_session, monkeypatch):
    """The scheduler claims the post ('posting') after attach_media's read but before its
    conditional UPDATE: exactly one wins, and media_url stays as it was."""
    u = _user(db_session, "am-u10")
    aid = _asset(db_session, u.id, "as-am10")
    _sp(db_session, u.id, "sp-am10")
    real = orchestrator._owned_media_asset

    def claim_then_check(db, user_id, media_url):
        result = real(db, user_id, media_url)
        db.execute(text("UPDATE scheduled_posts SET status='posting' WHERE id='sp-am10'"))
        return result

    monkeypatch.setattr(orchestrator, "_owned_media_asset", claim_then_check)
    r = _put(client, u, "sp-am10", aid)
    assert r.status_code == 409
    assert r.json()["detail"] == "This post is no longer waiting to publish"
    db_session.expire_all()
    assert db_session.get(ScheduledPost, "sp-am10").media_url is None


def test_non_image_asset_is_400(client, db_session):
    u = _user(db_session, "am-u11")
    aid = _asset(db_session, u.id, "as-am11", mime="video/mp4")
    _sp(db_session, u.id, "sp-am11")
    r = _put(client, u, "sp-am11", aid)
    assert r.status_code == 400
    assert r.json()["detail"] == "That file is not an image"
    assert db_session.get(ScheduledPost, "sp-am11").media_url is None


def test_removing_media_where_the_platform_requires_it_is_400(client, db_session):
    u = _user(db_session, "am-u12")
    aid = _asset(db_session, u.id, "as-am12")
    for i, platform in enumerate(["instagram", "pinterest", "tiktok", "youtube"]):
        _sp(db_session, u.id, f"sp-am12-{i}", platform=platform, media=f"media-asset://{aid}")
        r = _put(client, u, f"sp-am12-{i}", None)
        assert r.status_code == 400, platform
        assert r.json()["detail"].endswith("posts need their media")


def test_image_asset_with_no_mime_still_attaches(client, db_session):
    u = _user(db_session, "am-u13")
    aid = _asset(db_session, u.id, "as-am13", mime=None)
    _sp(db_session, u.id, "sp-am13")
    assert _put(client, u, "sp-am13", aid).status_code == 200


def test_mimeless_audio_and_video_jobs_are_refused(client, db_session):
    u = _user(db_session, "am-u14")
    for i, (job_kind, kind) in enumerate([("tts", "final"), ("avatar_video", "clip")]):
        aid = _asset(db_session, u.id, f"as-am14-{i}", mime=None, job_kind=job_kind, kind=kind)
        _sp(db_session, u.id, f"sp-am14-{i}")
        r = _put(client, u, f"sp-am14-{i}", aid)
        assert r.status_code == 400, job_kind
        assert r.json()["detail"] == "That file is not an image"
        assert db_session.get(ScheduledPost, f"sp-am14-{i}").media_url is None
