"""MEDIA-FOLLOWUPS A: alt text on posts (default on set-visual, PATCH-able)."""

from backend.models.post import Post
from tests.integration.test_media_visuals import (  # noqa: F401  (fixtures + helpers)
    _done_image,
    _hdr,
    _posts,
    _user,
    claude,
    dry,
)


def _set_visual(client, u, job):
    return client.put(
        f"/api/posts/{job.post_id}/visual",
        json={"media_asset_id": job.output_asset_id},
        headers=_hdr(u),
    )


def test_set_visual_defaults_alt_text_when_empty(client, db_session, dry):
    u, job = _done_image(db_session, "at-1", "at1")
    post = db_session.get(Post, job.post_id)
    post.image_prompt = "A barista pouring latte art, photorealistic. Warm tones."
    db_session.commit()
    r = _set_visual(client, u, job)
    assert r.status_code == 200, r.text
    assert r.json()["image_alt_text"] == "A barista pouring latte art"


def test_set_visual_defaults_alt_text_from_job_prompt(client, db_session, dry):
    u, job = _done_image(db_session, "at-1b", "at1b")
    r = _set_visual(client, u, job)
    assert r.status_code == 200, r.text
    assert r.json()["image_alt_text"] == "x"


def test_set_visual_keeps_existing_alt_text(client, db_session, dry):
    u, job = _done_image(db_session, "at-2", "at2")
    post = db_session.get(Post, job.post_id)
    post.image_prompt = "Something else"
    post.image_alt_text = "My own words"
    db_session.commit()
    r = _set_visual(client, u, job)
    assert r.json()["image_alt_text"] == "My own words"


def test_patch_alt_text_only_leaves_content_and_scores(client, db_session, dry):
    u = _user(db_session, "at-3")
    post = _posts(db_session, u.id, "at3", n=1)[0]
    post.word_count = 7
    post.readability_score = 55.5
    post.has_cta = True
    post.flags = ["x"]
    content = post.content
    db_session.commit()
    r = client.patch(
        f"/api/posts/{post.id}", json={"image_alt_text": "A lighthouse"}, headers=_hdr(u)
    )
    assert r.status_code == 200, r.text
    db_session.refresh(post)
    assert post.image_alt_text == "A lighthouse"
    assert post.content == content
    assert (post.word_count, post.readability_score) == (7, 55.5)
    assert post.has_cta is True and post.flags == ["x"]
    assert r.json()["imageAltText"] == "A lighthouse"


def test_patch_alt_text_over_1000_is_422(client, db_session, dry):
    u = _user(db_session, "at-4")
    post = _posts(db_session, u.id, "at4", n=1)[0]
    r = client.patch(f"/api/posts/{post.id}", json={"image_alt_text": "a" * 1001}, headers=_hdr(u))
    assert r.status_code == 422


def test_patch_alt_text_other_users_post_404(client, db_session, dry):
    owner = _user(db_session, "at-5a")
    other = _user(db_session, "at-5b")
    post = _posts(db_session, owner.id, "at5", n=1)[0]
    r = client.patch(f"/api/posts/{post.id}", json={"image_alt_text": "hi"}, headers=_hdr(other))
    # verify_post_ownership answers 403 for a post in someone else's project
    # (404 for a missing one); either way nothing is written.
    assert r.status_code in (403, 404)
    db_session.refresh(post)
    assert post.image_alt_text is None


def test_patch_requires_content_or_alt_text_422(client, db_session, dry):
    u = _user(db_session, "at-6")
    post = _posts(db_session, u.id, "at6", n=1)[0]
    r = client.patch(f"/api/posts/{post.id}", json={}, headers=_hdr(u))
    assert r.status_code == 422
    r = client.patch(f"/api/posts/{post.id}", json={"approve_override": True}, headers=_hdr(u))
    assert r.status_code == 422
